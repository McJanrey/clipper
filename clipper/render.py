"""Cut + reframe (face-tracked / centre / split screen) + multi-aspect + captions + logo.

One ffmpeg pass per aspect. The crop path is a piecewise-linear x(t) expression, so
there is no per-frame Python loop; face detection runs once per clip on 3 fps samples."""
import json
import os
import re
import shutil
import subprocess
import tempfile

from . import cuts as C
from . import edits as E
from . import frames as F
from . import layout as L
from . import sfx as SFX
from . import voiceover as VO
from .brand import logo_file
from .captions import build_ass
from .subtitles import to_srt

PRIMARY_ORDER = ("9:16", "1:1", "16:9")


def _slug(s: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9 ]", "", s).strip().lower()
    return re.sub(r"\s+", "-", s)[:40] or "clip"


def probe(video):
    """(width, height, has_audio) of the source."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height",
         "-of", "json", video], capture_output=True, text=True, check=True).stdout
    streams = json.loads(out)["streams"]
    v = next(s for s in streams if s["codec_type"] == "video")
    return int(v["width"]), int(v["height"]), any(s["codec_type"] == "audio" for s in streams)


def source_len(video):
    """Seconds of footage in the source file, 0.0 when unknown."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                            video], capture_output=True, text=True)
        return float(r.stdout.strip())
    except (OSError, ValueError, TypeError, AttributeError):
        return 0.0


def file_name(base, aspect, primary):
    return f"{base}.mp4" if aspect == primary else f"{base}_{L.ASPECT_TAG[aspect]}.mp4"


def video_chain(aspect, sw, sh, reframe, path_keys, cam, game, crop_path=None, comp=None, region=None):
    """Filter statements ending in label [v0] for one aspect. Pure string building.
    `region` (x0, x1) source px keeps the crop off a chat strip."""
    ow, oh = L.ASPECTS[aspect]
    if reframe == "split" and cam and aspect != "16:9":
        top_h, bot_h = L.split_heights(oh, 0.4)
        cx, cy, cw, ch = L.cover_crop(*L.box_px(cam, sw, sh), ow, top_h)
        gb = game or {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}
        gx, gy, gw, gh = L.cover_crop(*L.box_px(gb, sw, sh), ow, bot_h)
        return [
            "[0:v]split=2[sa][sb]",
            f"[sa]crop={cw}:{ch}:{cx}:{cy},scale={ow}:{top_h}:flags=lanczos[st]",
            f"[sb]crop={gw}:{gh}:{gx}:{gy},scale={ow}:{bot_h}:flags=lanczos[sbt]",
            "[st][sbt]vstack=inputs=2[v0]",
        ]
    if reframe == L.MANUAL and crop_path:
        return [f"[0:v]{L.manual_crop(sw, sh, aspect, crop_path)}[v0]"]
    cw, ch = L.crop_size(sw, sh, aspect)
    if cw >= sw and ch >= sh:
        return [f"[0:v]scale={ow}:{oh}:flags=lanczos[v0]"]
    cy = None
    if comp:  # composite source: smaller crop that fits one panel, y on the faces
        cw, ch, cy = comp["cw"], comp["ch"], comp["y"]
    if path_keys and cw < sw and reframe in ("auto", "split"):
        x = f"'{L.lerp_expr(path_keys)}'"
    elif region:
        x = str(max(0, min(sw - cw, region[0] + max(0, region[1] - region[0] - cw) // 2)))
    else:
        x = str((sw - cw) // 2)
    y = str((sh - ch) // 2 if cy is None else cy)
    return [f"[0:v]crop={cw}:{ch}:{x}:{y},scale={ow}:{oh}:flags=lanczos[v0]"]


def cut_chain(keep, dur, has_audio, src="[v1]"):
    """Trim/concat statements applying `keep` (clip-relative ranges). Returns (stmts, vlabel, alabel)."""
    full = len(keep) == 1 and keep[0][0] <= 0.001 and keep[0][1] >= dur - 0.001
    if full:
        return [], src, ("0:a" if has_audio else None)
    n = len(keep)
    st = [f"{src}split={n}" + "".join(f"[cv{i}]" for i in range(n))]
    if has_audio:
        st.append(f"[0:a]asplit={n}" + "".join(f"[ca{i}]" for i in range(n)))
    pairs = ""
    for i, (a, b) in enumerate(keep):
        st.append(f"[cv{i}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[tv{i}]")
        if has_audio:
            st.append(f"[ca{i}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[ta{i}]")
            pairs += f"[tv{i}][ta{i}]"
        else:
            pairs += f"[tv{i}]"
    st.append(f"{pairs}concat=n={n}:v=1:a={1 if has_audio else 0}[cvo]" + ("[cao]" if has_audio else ""))
    return st, "[cvo]", ("[cao]" if has_audio else None)


def logo_chain(brand, aspect, vin, vout):
    ow, oh = L.ASPECTS[aspect]
    lw = int(ow * float(brand.get("logo_scale", 0.14))) // 2 * 2
    mx, my = int(ow * 0.04), int(oh * (0.05 if aspect == "9:16" else 0.04))
    pos = brand.get("logo_pos", "top-right")
    x = f"{mx}" if pos.endswith("left") else f"W-w-{mx}"
    y = f"{my}" if pos.startswith("top") else f"H-h-{my}"
    op = float(brand.get("logo_opacity", 0.8))
    return [f"[1:v]format=rgba,colorchannelmixer=aa={op:.2f},scale={lw}:-1[lg]",
            f"{vin}[lg]overlay={x}:{y}{vout}"]


def render_all(video, words, clip, out_dir, index, nvenc=False, title=True,
               caption_style="karaoke", aspects=("9:16",), reframe="auto",
               cam_box=None, game_box=None, style=None, brand=None, brand_dir=None,
               silence_ms=0, remove_fillers=False, cuts=(), suffix="", spec_extra=None, crop_path=None, edits=None):
    """Render one clip in every requested aspect. Returns
    {files:{aspect:name}, file, srt, duration, reframe_used, base}."""
    os.makedirs(out_dir, exist_ok=True)
    start, end = float(clip["start"]), float(clip["end"])
    aspects = [a for a in PRIMARY_ORDER if a in (aspects or ["9:16"])] or ["9:16"]
    reframe = reframe if reframe in L.REFRAMES + (L.MANUAL,) else "auto"
    crop_path = L.clean_crop_path(crop_path, float(clip["end"]) - float(clip["start"]))
    if reframe == L.MANUAL and not crop_path:
        reframe = "center"
    sw, sh, has_audio = probe(os.path.abspath(video))

    # frame checks (never fatal): weak opening frame, burned-in subtitles, chat strip
    extras, penalty, region = {}, 0, None
    try:
        start, weak = F.fix_open(os.path.abspath(video), words, start, end, sw, sh,
                                 shift_ok=reframe != L.MANUAL and not str(clip.get("reason", "")).startswith("edited"))
        if weak:
            extras["weak_open"] = True
            penalty = 0 if clip.get("weak_open") else F.OPEN_PENALTY
        frs = F.sample(os.path.abspath(video), start, end, sw, sh)
        if F.burned_subs(frs):  # theirs are at the bottom: ours go to the top third
            extras["burned_subs"] = True
            style = {**(style or {}), "position": "top"}
        chat = F.chat_strip(frs)
        if chat:
            extras["chat_box"] = chat
            region = F.chat_region(chat, sw)
    except Exception as e:  # noqa: BLE001
        print(f"[frames] skipped ({e})", flush=True)

    inr = [w for w in words if w["end"] > start and w["start"] < end]
    cut_list = C.build_cuts(inr, start, end, silence_ms, remove_fillers, extra=cuts)
    keep_abs = C.keep_ranges(start, end, cut_list)
    if not keep_abs:
        raise ValueError("nothing left after cuts")
    keep = [(a - start, b - start) for a, b in keep_abs]
    out_dur = C.total(keep)
    rw = C.remap_words(inr, keep_abs)

    def on_out(items):  # source-time cards -> output timeline; cards inside a cut are dropped
        res = []
        for it in items or []:
            m = C.remap_words([{"start": it["start"], "end": it.get("end", it["start"] + 0.1), "word": ""}], keep_abs)
            if m:
                res.append({**it, "start": m[0]["start"], "end": m[0]["end"]})
        return res
    stats_out = on_out(clip.get("stats")) if clip.get("show_stats", True) else []
    bridges_out = on_out(clip.get("bridges"))
    verdict = clip.get("verdict") if clip.get("show_verdict", True) else None
    voice, vtmp, tail, foot = [], None, 0.0, 0.0  # tail: seconds added after the clip for the spoken verdict
    # our spoken lines (opt-in per clip, only when TTS is available)
    if clip.get("show_voice") and VO.available():
        vtmp = tempfile.mkdtemp(prefix="clipper_voice_")
        try:
            voice = VO.prepare(clip, verdict, out_dur, vtmp)
        except Exception as e:  # noqa: BLE001 - the voice must never kill a render
            print(f"[voice] skipped ({e})", flush=True)
        tail = VO.tail_len(voice, out_dur)
        if tail:  # live source past the clip end keeps playing under the verdict, else the last frame freezes
            foot = max(0.0, min(tail, source_len(os.path.abspath(video)) - end))
        card = VO.intro_card(voice)
        if card:
            bridges_out = bridges_out + [card]
        print(f"[voice] {len(voice)} line(s)", flush=True)
    edits = E.clean_edits(edits)
    mapped = E.map_edits(edits, keep_abs, out_dur)
    zexpr = E.zoom_expr(mapped)
    uses = [u for u in E.sfx_uses(mapped) if SFX.path_for(u[1])]
    sounds = list(dict.fromkeys(u[1] for u in uses))
    dur = end - start
    verdict_at = out_dur if tail else None
    out_dur += tail
    keep_in, dur_in = list(keep), dur
    if foot > 0.05:  # tail footage joins the last kept range (or becomes one)
        dur_in = dur + foot
        if keep_in[-1][1] >= dur - 0.001:
            keep_in[-1] = (keep_in[-1][0], dur_in)
        else:
            keep_in.append((dur, dur_in))

    # face track once (CPU), reused for every aspect
    track, divs, cam, reframe_used = None, [], cam_box and L.clamp_box(cam_box), "center"
    shot_info = {"cam_box": cam} if (cam and reframe == "auto") else {}  # cuts, top stat bar, facecam on?
    game = game_box and L.clamp_box(game_box)
    if reframe in ("auto", "split"):
        try:
            from . import reframe as RF
            times, subj, divs = RF.detect_track(os.path.abspath(video), start, dur, with_dividers=True,
                                               extras=shot_info)
            ratio = RF.face_found_ratio(subj)
            if ratio >= 0.25:
                track = (times, subj)
                reframe_used = reframe
                print(f"[reframe] face found in {ratio:.0%} of samples", flush=True)
                if divs:
                    print(f"[reframe] composite source, dividers at x={divs}", flush=True)
                mf = RF.median_face(subj)
                if reframe_used == "split" and not cam:
                    if mf:
                        top_h, _ = L.split_heights(1920, 0.4)
                        cam = L.cam_box_around(mf, sw, sh, 1080, top_h)
            else:
                print("[reframe] no stable face, centre crop", flush=True)
        except Exception as e:  # noqa: BLE001 - tracking must never kill a render
            print(f"[reframe] tracking failed ({e}), centre crop", flush=True)
    if reframe == "auto" and cam:  # channel facecam box: split only while the overlay is on screen
        if shot_info.get("cam_on", 0) >= 0.5:
            reframe_used = "split"
            print(f"[reframe] facecam overlay on in {shot_info['cam_on']:.0%} of frames, split layout", flush=True)
        else:
            cam = None
    if reframe_used == "split" and not cam:
        reframe_used = "center"
    if reframe == L.MANUAL:
        reframe_used = L.MANUAL

    base = f"{index:02d}_score{max(0, int(clip.get('score', 0)) - penalty)}_{_slug(clip.get('title', 'clip'))}{suffix}"
    primary = aspects[0]
    files = {}
    logo = logo_file(brand_dir, brand) if brand_dir and brand else None
    if nvenc:
        venc = ["-c:v", "h264_nvenc", "-cq", "20", "-preset", "p5"]
    else:
        venc = ["-c:v", "libx264", "-crf", "19", "-preset", "veryfast"]

    for aspect in aspects:
        ow, oh = L.ASPECTS[aspect]
        keys, comp = None, None
        if track:
            from . import reframe as RF
            cw, ch = L.crop_size(sw, sh, aspect)
            if divs and cw < sw:
                comp = RF.composite_crop(track[1], divs, sw, sh, L.ASPECTS[aspect], cw, ch)
                cw = comp["cw"]
            keys = RF.build_path(track[0], track[1], sw, cw, comp["panels"] if comp else None,
                                 shot_info.get("cuts", ()), region)
        ass_name = f"subs_{L.ASPECT_TAG[aspect]}.ass"
        with open(os.path.join(out_dir, ass_name), "w", encoding="utf-8") as f:
            f.write(build_ass(rw, 0.0, out_dur, title=clip.get("title") if title else None,
                              preset=caption_style, aspect=aspect, style=style, brand=brand,
                              band=bool(title and shot_info.get("overlay")),
                              stats=stats_out, verdict=verdict, bridges=bridges_out, verdict_at=verdict_at))
        st = video_chain(aspect, sw, sh, reframe_used, keys, cam, game, crop_path, comp, region)
        st[-1] = st[-1].replace("[v0]", "[v1]")
        cst, vl, al = cut_chain(keep_in, dur_in, has_audio)
        st += cst
        if tail - foot > 0.05:  # no footage past the clip end: hold the last frame through the tail
            st.append(f"{vl}tpad=stop_mode=clone:stop_duration={tail - foot:.3f}[vt]")
            vl = "[vt]"
        if zexpr:  # after crop+cuts, before captions/logo so they stay unzoomed
            st += E.zoom_chain(vl, "[vz]", ow, oh, zexpr, *E.zoom_anchor(mapped))
            vl = "[vz]"
        st.append(f"{vl}subtitles={ass_name}[vs]")
        vlabel = "[vs]"
        if logo:
            st += logo_chain(brand, aspect, "[vs]", "[vo]")
            vlabel = "[vo]"
        name = file_name(base, aspect, primary)
        cmd = ["ffmpeg", "-y", "-ss", f"{start:.3f}", "-t", f"{dur_in:.3f}", "-i", os.path.abspath(video)]
        if logo:
            cmd += ["-i", logo]
        for sid in sounds:  # sfx inputs come after the logo, so the logo stays [1:v]
            cmd += ["-i", SFX.path_for(sid)]
        for p in voice:  # voice wavs come last
            cmd += ["-i", p["path"]]
        if uses:
            sp = al if al is None or al.startswith("[") else "[0:a]"
            sst, al = E.sfx_chain(uses, sounds, 1 + bool(logo), sp)
            st += sst
        if voice:
            sp = al if al is None or al.startswith("[") else "[0:a]"
            vst, al = VO.mix_chain(voice, 1 + bool(logo) + len(sounds), sp)
            st += vst
        graph = ";".join(st)
        if len(graph) > 6000:  # long keyframe expressions: keep under the Windows command-line limit
            with open(os.path.join(out_dir, "graph.txt"), "w", encoding="utf-8") as gf:
                gf.write(graph)
            cmd += ["-/filter_complex", "graph.txt", "-map", vlabel]
        else:
            cmd += ["-filter_complex", graph, "-map", vlabel]
        if al:
            cmd += ["-map", al]
        cmd += venc + ["-c:a", "aac", "-b:a", "160k", "-pix_fmt", "yuv420p", "-r", "30",
                       "-movflags", "+faststart", "-t", f"{out_dur:.3f}", name]
        print(f"[render] {name}  ({out_dur:.1f}s, {aspect}, {reframe_used})", flush=True)
        # cwd=out_dir so the subtitles filter sees the .ass without a Windows colon path
        r = subprocess.run(cmd, cwd=out_dir, capture_output=True, text=True)
        os.remove(os.path.join(out_dir, ass_name))
        if os.path.exists(os.path.join(out_dir, "graph.txt")):
            os.remove(os.path.join(out_dir, "graph.txt"))
        if r.returncode != 0:
            if vtmp:
                shutil.rmtree(vtmp, ignore_errors=True)
            raise RuntimeError(r.stderr[-600:])
        files[aspect] = name
        try:  # poster for the gallery, one per file
            subprocess.run(
                ["ffmpeg", "-y", "-ss", "1", "-i", os.path.join(out_dir, name), "-frames:v", "1",
                 "-vf", "scale=-2:720", os.path.splitext(os.path.join(out_dir, name))[0] + ".jpg"],
                check=True, capture_output=True)
        except Exception:  # noqa: BLE001
            pass

    if vtmp:
        shutil.rmtree(vtmp, ignore_errors=True)
    with open(os.path.join(out_dir, base + ".srt"), "w", encoding="utf-8") as f:
        f.write(to_srt(rw))
    spec = {"start": start, "end": end, "title": clip.get("title", ""), "words": inr,
            "cuts": [list(c) for c in cuts], "silence_ms": silence_ms,
            "remove_fillers": bool(remove_fillers), "caption_style": caption_style,
            "aspects": aspects, "reframe": reframe, "cam_box": cam_box, "game_box": game_box,
            "crop_path": crop_path, "edits": edits,
            "style": style or {}, "show_title": bool(title),
            **{k: clip[k] for k in ("stats", "verdict", "bridges", "show_stats", "show_verdict", "voice_intro", "show_voice") if k in clip},
            **(spec_extra or {})}
    with open(os.path.join(out_dir, base + ".edit.json"), "w", encoding="utf-8") as f:
        json.dump(spec, f)
    return {"files": files, "file": files[primary], "srt": base + ".srt", "duration": out_dur,
            "reframe_used": reframe_used, "base": base, "extras": extras, "score_penalty": penalty, "start": start}


def apply_extras(entry, res):
    """Fold render_all's frame-check results into a clip entry (flags, weak-opening score cut, shifted start)."""
    for k in ("weak_open", "burned_subs", "chat_box"):
        entry.pop(k, None)
    entry.update(res.get("extras") or {})
    if res.get("score_penalty") and "score" in entry:
        entry["score"] = max(0, int(entry["score"]) - res["score_penalty"])
    if "start" in res and "start" in entry and res["start"] > entry["start"]:
        entry["start"] = res["start"]
    return entry


def render_clip(video, words, clip, out_dir, index, nvenc=False, title=True,
                caption_style="karaoke", **kw):
    """Back-compat wrapper: renders and returns the primary output path."""
    res = render_all(video, words, clip, out_dir, index, nvenc=nvenc, title=title,
                     caption_style=caption_style, **kw)
    return os.path.join(out_dir, res["file"])

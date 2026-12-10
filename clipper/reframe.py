"""Face tracking for auto-reframe. CPU only (OpenCV Haar cascades, no model download).

Samples frames of the clip range via ffmpeg, finds faces (frontal + profile), follows each
face over time and frames the one whose MOUTH is moving (the speaker). Switching needs a
clear, sustained lead so the frame doesn't ping-pong; a switch is a cut, moves within one
speaker are smoothed. One face in shot = that face."""
import subprocess

import numpy as np

from . import layout

SAMPLE_FPS = 8      # mouth motion needs more than a few frames a second
SAMPLE_W = 640


def track_to_targets(subjects, src_w, crop_w):
    """Per-sample face centre x (source px) -> crop left edge targets (None kept)."""
    return [None if s is None else s[0] - crop_w / 2 for s in subjects]


def _segments(subjects):
    """Index ranges with one speaker each (subject[3] = track id; gaps join the running segment)."""
    segs, cur, a = [], None, 0
    for i, sb in enumerate(subjects):
        sid = sb[3] if sb is not None and len(sb) > 3 else cur
        if cur is not None and sid != cur:
            segs.append((a, i))
            a = i
        cur = sid if sid is not None else cur
    segs.append((a, len(subjects)))
    return segs


def build_path(times, subjects, src_w, crop_w, panels=None, cuts=(), region=None):
    """Crop-left-edge keyframes [(t, x)]: smoothed while one speaker holds the frame, a hard cut
    (keys one frame apart) when the speaker changes. `panels` ([(left, right)] source px, composite
    sources) keeps each speaker's crop inside the panel their face is in. `cuts` (camera-cut times)
    put a speaker change that follows a camera cut exactly on the cut frame. `region` (x0, x1) source
    px bounds the crop (keeps a stream chat strip out of frame)."""
    rl, rr = region or (0, src_w)
    lo, hi = max(0, rl), max(rl, min(rr, src_w) - crop_w, 0)
    keys = []
    for a, b in _segments(subjects):
        if b <= a:
            continue
        ts = times[a:b]
        if panels:
            fx = [s[0] for s in subjects[a:b] if s is not None]
            if fx:
                pl, pr = panel_of(panels, float(np.median(fx)))
                lo, hi = max(pl, rl), max(pl, rl, min(pr, rr) - crop_w)
        xs = layout.smooth_path(ts, track_to_targets(subjects[a:b], src_w, crop_w), lo, hi,
                                dead=crop_w * 0.08, vmax=src_w * 0.25, tau=0.45)
        seg = layout.simplify(ts, xs, tol=3.0)
        cut = next((c for c in cuts if a and times[a - 1] < c <= times[a]), None)
        if cut is not None:  # the source cut camera here: move with it, on its exact frame
            seg = [(cut, seg[0][1])] + [k for k in seg[1:] if k[0] > cut]
        if keys:
            # hold, then cut; across panels or a camera cut it must be a true cut (no mid-pan frame)
            keys.append((max(keys[-1][0], seg[0][0] - (0.001 if panels or cut is not None else 0.04)), keys[-1][1]))
        keys += seg
    return keys


DIV_MAX_W = 16      # divider line width, source px (soft-edged lines measure ~12)
DIV_EDGE = 0.05     # ignore columns this close to the frame edges (pillarbox bars)
DIV_MARGIN = 8      # keep the crop this far (source px) from a divider
DIV_CONTRAST = 45
DIV_PERSIST = 0.8


def find_dividers(frames, scale=1.0):
    """x positions (source px) of persistent full-height vertical divider lines in a composite
    source (two panels side by side). frames: gray ndarrays; scale: source px per sample px.
    A divider column is uniformly very bright or very dark top to bottom, contrasts strongly with
    columns on both sides, and does so in >=80% of the frames. Normal footage gives []."""
    frames = [f for f in frames if f is not None]
    if not frames:
        return []
    a = np.stack(frames).astype(np.float32)             # N, H, W
    w = a.shape[2]
    m, sd = a.mean(axis=1), a.std(axis=1)                # N, W
    k = int(np.ceil(DIV_MAX_W / scale)) + 1             # neighbour offset, sample px
    if w < 4 * k + 2:
        return []
    ml, mr = np.full_like(m, np.nan), np.full_like(m, np.nan)
    ml[:, k:], mr[:, :-k] = m[:, :-k], m[:, k:]
    d_l, d_r = m - ml, m - mr
    contrast = ((d_l > DIV_CONTRAST) & (d_r > DIV_CONTRAST)) | ((d_l < -DIV_CONTRAST) & (d_r < -DIV_CONTRAST))
    ok = contrast & (sd < 30) & ((m > 190) | (m < 45))
    frac = ok.mean(axis=0)
    xs = np.arange(w)
    ok_cols = (frac >= DIV_PERSIST) & (xs >= w * DIV_EDGE) & (xs <= w * (1 - DIV_EDGE))
    out, run = [], []
    for x in list(xs[ok_cols]) + [None]:
        if run and (x is None or x != run[-1] + 1):
            if len(run) * scale <= DIV_MAX_W + scale:    # wider = a bar/panel, not a line
                out.append(float((run[0] + run[-1] + 1) / 2 * scale))
            run = []
        if x is not None:
            run.append(int(x))
    return out


def panels_of(dividers, src_w, margin=DIV_MARGIN):
    """[(left, right)] source-px intervals between dividers/frame edges, inset from each divider."""
    e = [0.0] + sorted(dividers) + [float(src_w)]
    return [(a + (margin if i else 0), b - (margin if i < len(e) - 2 else 0))
            for i, (a, b) in enumerate(zip(e, e[1:]))]


def panel_of(panels, cx):
    return min(panels, key=lambda p: 0 if p[0] <= cx <= p[1] else min(abs(cx - p[0]), abs(cx - p[1])))


def composite_crop(subjects, dividers, src_w, src_h, aspect_wh, cw0, ch0):
    """For a composite source: {'panels', 'cw', 'ch', 'y'}; None without dividers. The crop shrinks
    (same aspect) to fit the narrowest panel that holds a tracked speaker; y follows the faces."""
    if not dividers:
        return None
    panels = panels_of(dividers, src_w)
    pts = [s for s in subjects if s is not None]
    used = {panel_of(panels, s[0]) for s in pts} or set(panels)
    narrow = min(r - l for l, r in used)
    cw, ch = cw0, ch0
    if narrow < cw0:
        cw = max(2, int(narrow - 2) // 2 * 2)
        ch = min(src_h, max(2, int(cw * aspect_wh[1] / aspect_wh[0]) // 2 * 2))
    cy = float(np.median([s[1] for s in pts])) if pts else src_h / 2
    y = int(min(max(0, cy - ch / 2), src_h - ch)) // 2 * 2
    return {"panels": panels, "cw": cw, "ch": ch, "y": y}


def sample_frames(video, start, dur, fps=SAMPLE_FPS, width=SAMPLE_W):
    """Yield (t_rel, gray ndarray) for frames of [start, start+dur] via ffmpeg pipe."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "csv=p=0:s=x", video],
        capture_output=True, text=True, check=True).stdout.split()[0]  # mpegts prints the stream twice
    sw, sh = (int(x) for x in probe.split("x")[:2])
    w = min(width, sw)
    h = int(round(sh * w / sw)) // 2 * 2
    p = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", video,
         "-vf", f"fps={fps},scale={w}:{h}", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    size = w * h
    i = 0
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            yield i / fps, np.frombuffer(buf, np.uint8).reshape(h, w), sw / w
            i += 1
    finally:
        p.stdout.close()
        p.kill()
        p.wait()


def _cascades():
    import cv2
    d = cv2.data.haarcascades
    return (cv2.CascadeClassifier(d + "haarcascade_frontalface_default.xml"),
            cv2.CascadeClassifier(d + "haarcascade_profileface.xml"))


def _find_faces(gray, front, side):
    """[(x, y, w, h)] frontal + profile (both directions), overlaps merged. Sample px."""
    import cv2
    mn = max(24, gray.shape[0] // 14)
    boxes = [tuple(b) for b in front.detectMultiScale(gray, 1.1, 6, minSize=(mn, mn))]
    W = gray.shape[1]
    for img, flip in ((gray, False), (cv2.flip(gray, 1), True)):
        for x, y, w, h in side.detectMultiScale(img, 1.1, 6, minSize=(mn, mn)):
            boxes.append((W - x - w if flip else x, y, w, h))
    out = []
    for b in sorted(boxes, key=lambda b: -b[2]):
        if all(abs((b[0] + b[2] / 2) - (o[0] + o[2] / 2)) > o[2] * 0.5 for o in out):
            out.append(b)
    # Haar false positives (plants, shelves, logos) are small next to real faces in a podcast shot
    return [b for b in out if b[2] >= out[0][2] * 0.5] if out else out


SPEAK_EMA = 0.35     # smoothing of per-face mouth activity
SPEAK_LEAD = 1.4     # a new speaker's activity must be this many times the current one's...
SPEAK_HOLD = 1.0     # ...for this many seconds before the frame cuts to them
LOST_HOLD = 1.5      # speaker's face not detected (turned away, half out of shot): keep their spot this long


SHOT_LOOK = 1.0      # at a camera cut, frame whoever talks most in this many seconds of the new shot


def _opening_speaker(times, frames, shots, i):
    """Face in frames[i] that talks most early in its shot (lookahead: render is offline);
    nobody talking = the biggest face, the shot's main subject."""
    score = dict.fromkeys(frames[i], 0.0)
    j = i
    while j < len(times) and shots[j] == shots[i] and times[j] - times[i] <= SHOT_LOOK:
        for tid, f in frames[j].items():
            if tid in score:
                score[tid] += f[3]
        j += 1
    return max(score, key=lambda k: (score[k] > 1e-6, score[k], frames[i][k][2]))


def choose_speakers(times, frames, shots=None):
    """frames[i] = {track_id: (cx, cy, size, mouth_activity)}; shots[i] = camera-shot index of
    sample i (None: one shot). Returns subjects[i] = (cx, cy, size, track_id) of the active
    speaker, or None. A camera cut drops the held speaker (its spot means nothing in the new
    shot); a switch is backdated to when the new speaker took the lead, so the frame lands on
    them as they start talking. Pure, so it is unit-tested."""
    shots = shots or [0] * len(times)
    act, cur, lead_i, out, seen = {}, None, None, [], {}  # seen: tid -> (t, face)
    for i, (t, fr) in enumerate(zip(times, frames)):
        if i and shots[i] != shots[i - 1]:
            act, cur, lead_i, seen = {}, None, None, {}
        for tid, f in fr.items():
            act[tid] = act.get(tid, f[3]) * (1 - SPEAK_EMA) + f[3] * SPEAK_EMA
            seen[tid] = (t, f)
        if cur is not None and cur not in fr and t - seen[cur][0] <= LOST_HOLD:
            cx, cy, sz, _ = seen[cur][1]  # a missed detection is not a speaker change
            out.append((cx, cy, sz, cur))
            continue
        if not fr:
            out.append(None)
            continue
        best = max(fr, key=lambda k: act.get(k, 0))
        if cur is None:  # first face of the shot
            cur, lead_i = _opening_speaker(times, frames, shots, i), None
        elif cur not in fr:  # the speaker left the shot
            cur, lead_i = best, None
        elif best != cur and act[best] > max(act.get(cur, 0), 1e-6) * SPEAK_LEAD:
            lead_i = i if lead_i is None else lead_i
            if t - times[lead_i] >= SPEAK_HOLD:
                for j in range(lead_i, i):  # backdate the cut to when they took the lead
                    if best in frames[j]:
                        out[j] = (*frames[j][best][:3], best)
                cur, lead_i = best, None
        else:
            lead_i = None
        cx, cy, sz, _ = fr[cur]
        out.append((cx, cy, sz, cur))
    return out


SCENE_THR = 0.3     # ffmpeg scene score that counts as a camera cut


def scene_cuts(video, start, dur, thr=SCENE_THR):
    """Camera-cut times (seconds from `start`, frame exact) via ffmpeg's scene score. [] on failure."""
    import re
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", video, "-an",
             "-vf", f"scale=320:-2,select='gt(scene,{thr})',showinfo", "-f", "null", "-"],
            capture_output=True, text=True, timeout=max(60, dur * 4))
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted(float(x) for x in re.findall(r"pts_time:([0-9.]+)", r.stderr))


BAND_TOP, BAND_BOT = 0.02, 0.095   # source rows where shows put a title/stat bar ("Current Debt: $1,200")


def overlay_across_cut(a, b):
    """True when the top band holds graphics that stay put across a camera cut (a = last frame
    before, b = first after): many pixels with real edges and the same value in both shots."""
    h = a.shape[0]
    ra, rb = a[int(h * BAND_TOP):int(h * BAND_BOT)].astype(np.int16), b[int(h * BAND_TOP):int(h * BAND_BOT)].astype(np.int16)
    if not ra.size or np.abs(a.astype(np.int16) - b).mean() < 20:  # not a real cut
        return False
    edge = (np.abs(np.diff(ra, axis=1)) > 40) & (np.abs(np.diff(rb, axis=1)) > 40)
    same = np.abs(ra - rb)[:, 1:] < 8
    return float((edge & same).mean()) > 0.01


def fill_shots(subjects, shots, centre):
    """Samples with no face take the nearest face of the SAME shot (never a spot from another
    camera); a shot with no face at all is centred. Fillers have size 0 so face_found_ratio
    ignores them."""
    out = list(subjects)
    for k in sorted(set(shots)):
        idx = [i for i, s in enumerate(shots) if s == k]
        have = [i for i in idx if out[i] is not None]
        for i in idx:
            if out[i] is None:
                if have:
                    n = min(have, key=lambda j: abs(j - i))
                    out[i] = (out[n][0], out[n][1], 0, out[n][3])
                else:
                    out[i] = (centre[0], centre[1], 0, ("shot", k))
    return out


CAM_EDGE_MIN = 4.0     # facecam inner edge must beat this and 1.5x the nearby background


def cam_edge_on(gray, box):
    """True when the facecam box's inner vertical edge (the side facing the screen centre) is a sharp
    line in this frame: the overlay is showing. Full-screen camera shots have no edge there."""
    h, w = gray.shape
    g = gray.astype(np.float32)
    y0, y1 = int(box["y"] * h), int((box["y"] + box["h"]) * h)
    left_side = box["x"] + box["w"] / 2 < 0.5
    x = int((box["x"] + box["w"]) * w) if left_side else int(box["x"] * w)
    step = 1 if left_side else -1
    if not (4 <= x < w - 64) and left_side or not (64 <= x < w - 4) and not left_side or y1 - y0 < 8:
        return False
    edge = float(np.abs(g[y0:y1, x - 2] - g[y0:y1, x + 2]).mean())
    base = float(np.mean([np.abs(g[y0:y1, x + step * d - 2] - g[y0:y1, x + step * d + 2]).mean() for d in range(15, 60, 9)]))
    return edge > CAM_EDGE_MIN and edge > 1.5 * base + 4


def detect_track(video, start, dur, with_dividers=False, extras=None):
    """Return (times, subjects) (plus the divider x list when with_dividers) where subjects[i] = (cx, cy, size, track_id) in SOURCE px or None.
    Faces are linked across samples by position; mouth activity = change in the lower third of
    the face between samples minus the face's overall change (head turns / camera moves).
    Camera cuts in the source reset the tracks; `extras` (dict) gets 'cuts' (seconds) and
    'overlay' (a top title/stat bar that survives cuts)."""
    import cv2
    front, side = _cascades()
    cuts = scene_cuts(video, start, dur)
    times, frames, shots = [], [], []
    tracks, nxt, prev_gray = {}, 0, None  # tid -> (cx, cy, last sample index, hits), sample px
    keep, kscale, shot, overlay, raw_prev, size = [], 1.0, 0, False, None, None
    for i, (t, gray, scale) in enumerate(sample_frames(video, start, dur)):
        if with_dividers and i % 4 == 0 and len(keep) < 60:
            keep.append(gray.copy())
            kscale = scale
        size = (gray.shape[1] * scale, gray.shape[0] * scale)
        if times and any(times[-1] < c <= t for c in cuts):  # new camera shot: old tracks mean nothing
            shot, tracks, prev_gray = shot + 1, {}, None
            overlay = overlay or overlay_across_cut(raw_prev, gray)
        raw_prev = gray
        g = cv2.equalizeHist(gray)
        fr = {}
        for x, y, w, h in _find_faces(g, front, side):
            cx, cy = x + w / 2, y + h / 2
            free = [k for k in tracks if k not in fr]
            tid = min(free, key=lambda k: abs(tracks[k][0] - cx) + abs(tracks[k][1] - cy), default=None)
            if tid is None or abs(tracks[tid][0] - cx) + abs(tracks[tid][1] - cy) > w * 0.8:
                tid, nxt = nxt, nxt + 1
            hits = tracks[tid][3] + 1 if tid in tracks and tracks[tid][2] == i - 1 else 1
            tracks[tid] = (cx, cy, i, hits)
            if hits < 2:  # one-sample flickers are not faces
                continue
            m = 0.0
            if prev_gray is not None:
                mouth = (slice(int(y + h * 0.62), int(y + h * 0.95)), slice(int(x + w * 0.2), int(x + w * 0.8)))
                upper = (slice(int(y), int(y + h * 0.55)), slice(int(x), int(x + w)))
                dm = float(cv2.absdiff(g[mouth], prev_gray[mouth]).mean()) if g[mouth].size else 0.0
                du = float(cv2.absdiff(g[upper], prev_gray[upper]).mean()) if g[upper].size else 0.0
                m = max(0.0, dm - 0.6 * du)
            fr[tid] = (cx * scale, cy * scale, w * scale, m)
        prev_gray = g
        times.append(t)
        frames.append(fr)
        shots.append(shot)
    subj = choose_speakers(times, frames, shots)
    if size and any(s is not None for s in subj):
        subj = fill_shots(subj, shots, (size[0] / 2, size[1] / 2))
    if extras is not None:
        extras.update(cuts=cuts, overlay=overlay)
        if extras.get("cam_box") and keep:
            extras["cam_on"] = sum(cam_edge_on(f, extras["cam_box"]) for f in keep) / len(keep)
    return (times, subj, find_dividers(keep, kscale)) if with_dividers else (times, subj)


def face_found_ratio(subjects):
    return sum(s is not None and s[2] > 0 for s in subjects) / max(1, len(subjects))


def median_face(subjects):
    pts = [s for s in subjects if s is not None and s[2] > 0]
    if not pts:
        return None
    return tuple(float(np.median([p[i] for p in pts])) for i in range(3))  # (cx, cy, size); id dropped

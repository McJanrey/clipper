#!/usr/bin/env python
"""Local hosted Opus Clip.

Usage:
    python clip.py input.mp4
    python clip.py input.mp4 --clips 8 --model small --llm-model qwen3.6 --nvenc

Pipeline: faster-whisper (word timestamps) -> Ollama Qwen (pick viral moments)
-> ffmpeg (center-crop 9:16 + burned karaoke captions).
"""
import argparse
import json
import os
import sys
import time

from clipper.transcribe import transcribe
from clipper.pick import ensure_ollama
from clipper.detect import detect_clips, interval_clips
from clipper.render import render_all, apply_extras
from clipper import brand as BRAND
from clipper.layout import ASPECTS
from clipper.fetch import is_url, download, title_of
from clipper.sources import cap_clips


def main():
    ap = argparse.ArgumentParser(description="Local Opus Clip")
    ap.add_argument("input", help="video file path OR a URL (YouTube/Twitch/...)")
    ap.add_argument("--out", default=None, help="output dir (default: clips/<name>)")
    ap.add_argument("--section", default=None, help="trim URL download to mm:ss-mm:ss")
    ap.add_argument("--cookies-browser", default=None, help="browser for cookies (chrome/firefox/edge) for private content")
    ap.add_argument("--no-title", action="store_true", help="don't burn the hook title overlay")
    ap.add_argument("--prompt", default=None, help="steer picking, e.g. 'funniest moments'")
    ap.add_argument("--caption-style", default="karaoke",
                    help="karaoke|beasty|pod|bounce|fire|pop|box|twoline|emoji|minimal|hype")
    ap.add_argument("--model", default="base", help="whisper size: tiny|base|small|medium")
    ap.add_argument("--llm-model", default="llama3.1:8b",
                    help="ollama model for picking (must fit your VRAM; big models like qwen3.6 time out on 8GB)")
    ap.add_argument("--clips", type=int, default=0,
                    help="max clips (0 = auto: every moment above --min-score)")
    ap.add_argument("--min-score", type=int, default=72,
                    help="viral-score threshold when --clips is 0 (auto mode)")
    ap.add_argument("--interval", type=int, default=0,
                    help="chop into fixed N-second clips instead of AI picking (e.g. 60)")
    ap.add_argument("--min", type=int, default=18, help="min clip seconds")
    ap.add_argument("--max", type=int, default=60, help="max clip seconds")
    ap.add_argument("--hard-cap", type=int, default=0,
                    help="never let a clip exceed N seconds (Shorts mode; max 179)")
    ap.add_argument("--aspects", default="9:16", help="comma list of 9:16,1:1,16:9")
    ap.add_argument("--reframe", default="auto", choices=["auto", "center", "split"],
                    help="auto = face-tracked crop, center = static crop, split = cam top / game bottom")
    ap.add_argument("--cam-box", default=None, help='JSON {"x":..,"y":..,"w":..,"h":..} (0-1) cam region for split')
    ap.add_argument("--game-box", default=None, help="JSON box for the gameplay region in split mode")
    ap.add_argument("--style", default=None,
                    help='JSON caption overrides: {"position":"top|middle|bottom","size":1.0,"primary":"#RRGGBB",'
                         '"secondary":"#RRGGBB","uppercase":true,"max_words":4,"font":"..."}')
    ap.add_argument("--silence-ms", type=int, default=0, help="cut pauses longer than N ms (0 = off)")
    ap.add_argument("--remove-fillers", action="store_true", help="cut um/uh filler words")
    ap.add_argument("--settings-dir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "clips"),
                    help="folder holding settings.json (brand kit) and the logo")
    ap.add_argument("--chat-peaks", default=None,
                    help="JSON file of chat-burst moments [{time,strength,win_start,win_end}] (live clipping)")
    ap.add_argument("--context", default="",
                    help="who we are clipping (creator, game, title) for the LLM prompts")
    ap.add_argument("--avoid-titles", default=None,
                    help="JSON list of titles already in the project; new titles must differ")
    ap.add_argument("--nvenc", action="store_true", help="GPU encode (h264_nvenc)")
    ap.add_argument("--no-voice", action="store_true", help="no spoken intro/verdict (Kokoro TTS)")
    ap.add_argument("--no-cuda", action="store_true", help="force CPU whisper")
    args = ap.parse_args()

    def _json(v, label):
        if not v:
            return None
        try:
            d = json.loads(v)
        except ValueError:
            sys.exit(f"{label}: invalid JSON")
        return d if isinstance(d, dict) else None

    aspects = [a for a in args.aspects.split(",") if a in ASPECTS] or ["9:16"]
    style = _json(args.style, "--style")
    cam_box, game_box = _json(args.cam_box, "--cam-box"), _json(args.game_box, "--game-box")
    brand = BRAND.load(args.settings_dir)["brand"]

    # fail fast if the LLM brain isn't reachable, before the slow whisper pass
    if not ensure_ollama():
        sys.exit(
            "Ollama not reachable on :11434 and couldn't be started.\n"
            "Install it from https://ollama.com/download, then: ollama pull qwen3.6"
        )

    source = args.input
    if is_url(source):
        dl_dir = os.path.join(os.path.expanduser("~"), "Videos", "Clipper", "_src")
        try:
            source = download(source, dl_dir, section=args.section,
                              cookies_browser=args.cookies_browser)
        except Exception as e:  # noqa: BLE001
            sys.exit(f"download failed: {e}")
    elif not os.path.isfile(source):
        sys.exit(f"no such file: {source}")

    base = os.path.splitext(os.path.basename(source))[0]
    out_dir = args.out or os.path.join("clips", base)
    os.makedirs(out_dir, exist_ok=True)
    if is_url(args.input) and title_of(source):  # the web app names the project after the video
        with open(os.path.join(out_dir, "source_title.txt"), "w", encoding="utf-8") as f:
            f.write(title_of(source))
        if title_of(source, "channel"):  # creator name: weights, series and exclude match on it
            with open(os.path.join(out_dir, "source_uploader.txt"), "w", encoding="utf-8") as f:
                f.write(title_of(source, "channel"))

    t0 = time.time()
    words, duration, wav = transcribe(source, args.model, prefer_cuda=not args.no_cuda)

    # persist transcript + source path so the Editor can re-cut clips later
    try:
        with open(os.path.join(out_dir, "transcript.json"), "w", encoding="utf-8") as f:
            json.dump({"duration": duration, "words": words}, f)
        with open(os.path.join(out_dir, "source.txt"), "w", encoding="utf-8") as f:
            f.write(os.path.abspath(source))
    except OSError:
        pass

    chat_moments = None
    if args.chat_peaks:
        try:
            with open(args.chat_peaks, encoding="utf-8") as f:
                chat_moments = json.load(f)
        except (OSError, ValueError):
            chat_moments = None
    try:
        if args.interval > 0:
            clips = interval_clips(duration, args.interval)
            print(f"[interval] {len(clips)} x {args.interval}s clips")
        else:
            cap = args.clips if args.clips > 0 else 40
            threshold = 0 if args.clips > 0 else args.min_score
            try:
                avoid = [str(t) for t in json.loads(args.avoid_titles)] if args.avoid_titles else None
            except (ValueError, TypeError):
                avoid = None
            clips = detect_clips(
                source, wav, words, duration, model=args.llm_model, n=cap,
                min_s=args.min, max_s=args.max, extra_prompt=args.prompt,
                min_score=threshold, chat_moments=chat_moments,
                context=args.context, avoid_titles=avoid,
            )
    finally:
        if wav and os.path.isfile(wav):
            os.remove(wav)
    if args.hard_cap > 0:
        cap_clips(clips, args.hard_cap)
    if not clips:
        sys.exit("no clips found — try a different --llm-model or a longer video")

    print(f"\n[pick] {len(clips)} clips selected:")
    for c in clips:
        print(f"  score {c['score']:>3}  {c['start']:>6.1f}-{c['end']:>6.1f}s  {c['title']}")

    # our commentary cards (stat pop-ups + verdict); LLM-written, skipped quietly if Ollama fails
    from clipper import overlays as OV
    from clipper import voiceover as VO
    voice = not args.no_voice and VO.available()
    print(f"[voice] {'on' if voice else 'off'}")
    for c in clips:
        c["show_voice"] = voice
        try:
            OV.enrich(c, words, args.llm_model, voice=voice)
        except Exception as e:  # noqa: BLE001
            print(f"[overlays] skipped: {e}")

    results = []
    for i, c in enumerate(clips, 1):
        try:
            r = render_all(source, words, c, out_dir, i,
                           nvenc=args.nvenc, title=not args.no_title,
                           caption_style=args.caption_style, aspects=aspects,
                           reframe=args.reframe, cam_box=cam_box, game_box=game_box,
                           style=style, brand=brand, brand_dir=args.settings_dir,
                           silence_ms=args.silence_ms, remove_fillers=args.remove_fillers)
            results.append(apply_extras({**c, "file": r["file"], "files": r["files"], "srt": r["srt"],
                                         "base": r["base"], "duration": round(r["duration"], 2),
                                         "reframe_used": r["reframe_used"], "caption_style": args.caption_style,
                                         "version": 1}, r))
        except Exception as e:  # noqa: BLE001
            print(f"[render] clip {i} failed: {e}")

    with open(os.path.join(out_dir, "clips.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    print(f"\nDone. {len(results)} clips -> {out_dir}  ({time.time() - t0:.0f}s)")
    print(f"OUTDIR={os.path.abspath(out_dir)}")


if __name__ == "__main__":
    main()

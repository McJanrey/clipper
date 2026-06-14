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
from clipper.pick import pick_clips
from clipper.render import render_clip


def main():
    ap = argparse.ArgumentParser(description="Local Opus Clip")
    ap.add_argument("input", help="path to source video (mp4/mkv/mov...)")
    ap.add_argument("--out", default=None, help="output dir (default: clips/<name>)")
    ap.add_argument("--model", default="base", help="whisper size: tiny|base|small|medium")
    ap.add_argument("--llm-model", default="qwen3.6", help="ollama model for picking")
    ap.add_argument("--clips", type=int, default=6, help="max clips to produce")
    ap.add_argument("--min", type=int, default=18, help="min clip seconds")
    ap.add_argument("--max", type=int, default=60, help="max clip seconds")
    ap.add_argument("--nvenc", action="store_true", help="GPU encode (h264_nvenc)")
    ap.add_argument("--no-cuda", action="store_true", help="force CPU whisper")
    args = ap.parse_args()

    if not os.path.isfile(args.input):
        sys.exit(f"no such file: {args.input}")

    base = os.path.splitext(os.path.basename(args.input))[0]
    out_dir = args.out or os.path.join("clips", base)
    os.makedirs(out_dir, exist_ok=True)

    t0 = time.time()
    words, duration = transcribe(args.input, args.model, prefer_cuda=not args.no_cuda)
    if not words:
        sys.exit("no speech found")

    clips = pick_clips(
        words, duration, model=args.llm_model, n=args.clips,
        min_s=args.min, max_s=args.max,
    )
    if not clips:
        sys.exit("LLM found no clips — try a different --llm-model or longer video")

    print(f"\n[pick] {len(clips)} clips selected:")
    for c in clips:
        print(f"  score {c['score']:>3}  {c['start']:>6.1f}-{c['end']:>6.1f}s  {c['title']}")

    results = []
    for i, c in enumerate(clips, 1):
        try:
            p = render_clip(args.input, words, c, out_dir, i, nvenc=args.nvenc)
            results.append({**c, "file": os.path.basename(p)})
        except Exception as e:  # noqa: BLE001
            print(f"[render] clip {i} failed: {e}")

    with open(os.path.join(out_dir, "clips.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    print(f"\nDone. {len(results)} clips -> {out_dir}  ({time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()

"""Download a video from a URL (YouTube, Twitch VOD, Kick, TikTok, ...) via yt-dlp."""
import glob
import json
import os
import subprocess
import sys
import time


def is_url(s: str) -> bool:
    return s.lower().startswith(("http://", "https://", "www."))


def title_of(video_path: str, key: str = "title") -> str:
    """A field of yt-dlp's <id>.info.json next to the download (title, channel...), '' when unknown."""
    try:
        with open(os.path.splitext(video_path)[0] + ".info.json", encoding="utf-8") as f:
            return " ".join(str(json.load(f).get(key) or "").split())
    except (OSError, ValueError, AttributeError):
        return ""


def download(url: str, dest_dir: str, section: str | None = None, cookies_browser: str | None = None):
    """Fetch the video to dest_dir, return the local file path.

    section: optional "mm:ss-mm:ss" (or "hh:mm:ss-hh:mm:ss") to grab only a slice.
    cookies_browser: e.g. "chrome" for private / age-gated / sub-only content.
    """
    os.makedirs(dest_dir, exist_ok=True)
    out_tmpl = os.path.join(dest_dir, "%(id)s.%(ext)s")
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
        "--merge-output-format", "mp4",
        "--restrict-filenames",
        "--no-playlist",
        "--write-info-json",  # the real video title lives here (see title_of)
        "-o", out_tmpl,
    ]
    if section:
        # *START-END forces a keyframe-accurate cut of just that range
        cmd += ["--download-sections", f"*{section}", "--force-keyframes-at-cuts"]
    if cookies_browser:
        cmd += ["--cookies-from-browser", cookies_browser]
    cmd.append(url)

    print(f"[fetch] downloading {url}")
    before = set(glob.glob(os.path.join(dest_dir, "*.mp4")))
    subprocess.run(cmd, check=True)

    after = set(glob.glob(os.path.join(dest_dir, "*.mp4")))
    new = after - before
    if not new:
        # re-download of an existing id: take newest mp4 in dir
        files = sorted(after, key=os.path.getmtime, reverse=True)
        if not files:
            raise RuntimeError("yt-dlp produced no mp4")
        new = {files[0]}
    path = max(new, key=os.path.getmtime)
    print(f"[fetch] saved {path}")
    return path

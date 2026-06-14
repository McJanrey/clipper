"""Cut + center-crop to 9:16 + burn captions with ffmpeg."""
import os
import re
import subprocess

from .captions import build_ass


def _slug(s: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9 ]", "", s).strip().lower()
    return re.sub(r"\s+", "-", s)[:40] or "clip"


def render_clip(video, words, clip, out_dir, index, nvenc=False, title=True,
                caption_style="karaoke"):
    """Render one clip. Returns output path."""
    os.makedirs(out_dir, exist_ok=True)
    start, end = clip["start"], clip["end"]
    dur = end - start

    ass_path = os.path.join(out_dir, "subs.ass")
    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(build_ass(words, start, end,
                          title=clip.get("title") if title else None,
                          preset=caption_style))

    name = f"{index:02d}_score{clip['score']}_{_slug(clip['title'])}.mp4"
    out_path = os.path.join(out_dir, name)

    vf = "crop=ih*9/16:ih,scale=1080:1920,subtitles=subs.ass"
    if nvenc:
        venc = ["-c:v", "h264_nvenc", "-cq", "20", "-preset", "p5"]
    else:
        venc = ["-c:v", "libx264", "-crf", "19", "-preset", "veryfast"]

    cmd = (
        ["ffmpeg", "-y", "-ss", f"{start:.3f}", "-i", os.path.abspath(video),
         "-t", f"{dur:.3f}", "-vf", vf]
        + venc
        + ["-c:a", "aac", "-b:a", "160k", "-pix_fmt", "yuv420p",
           "-r", "30", "-movflags", "+faststart", name]
    )
    print(f"[render] {name}  ({dur:.1f}s)")
    # cwd=out_dir so the subtitles filter sees subs.ass without a Windows colon path
    subprocess.run(cmd, cwd=out_dir, check=True, capture_output=True)
    os.remove(ass_path)

    # poster thumbnail (~1s in) for the web gallery
    poster = os.path.splitext(out_path)[0] + ".jpg"
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-ss", "1", "-i", out_path, "-frames:v", "1",
             "-vf", "scale=405:720", poster],
            check=True, capture_output=True,
        )
    except Exception:  # noqa: BLE001
        pass
    return out_path

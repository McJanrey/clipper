"""Face tracking for auto-reframe. CPU only (OpenCV Haar cascades, no model download).

Samples frames of the clip range via ffmpeg, finds faces, picks the active subject
(largest face, sticky so it doesn't flip-flop), and returns a smoothed crop x-path."""
import subprocess

import numpy as np

from . import layout

SAMPLE_FPS = 3
SAMPLE_W = 640
SWITCH_RATIO = 1.35  # a new face must be this much bigger to steal focus
SWITCH_AFTER = 3     # ...or the current one must be missing this many samples


def pick_subject(faces, prev, missing):
    """Choose the tracked face. faces = [(cx, cy, size)], prev = last chosen or None.
    Sticky: stay with the previous subject (nearest face) unless a clearly larger one
    appears or the subject has been gone for SWITCH_AFTER samples."""
    if not faces:
        return None
    biggest = max(faces, key=lambda f: f[2])
    if prev is None:
        return biggest
    near = min(faces, key=lambda f: abs(f[0] - prev[0]))
    if abs(near[0] - prev[0]) < prev[2] * 1.5 and biggest[2] < near[2] * SWITCH_RATIO:
        return near
    if biggest[2] >= prev[2] * SWITCH_RATIO or missing >= SWITCH_AFTER:
        return biggest
    return near if abs(near[0] - prev[0]) < prev[2] * 3 else biggest


def track_to_targets(subjects, src_w, crop_w):
    """Per-sample face centre x (source px) -> crop left edge targets (None kept)."""
    return [None if s is None else s[0] - crop_w / 2 for s in subjects]


def build_path(times, subjects, src_w, crop_w):
    """Smoothed crop-left-edge path for the sampled times -> [(t, x)] keyframes."""
    hi = max(0, src_w - crop_w)
    xs = layout.smooth_path(times, track_to_targets(subjects, src_w, crop_w), 0, hi,
                            dead=crop_w * 0.08, vmax=src_w * 0.25, tau=0.45)
    return layout.simplify(times, xs, tol=3.0)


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


def _cascade():
    import cv2
    return cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")


def detect_track(video, start, dur):
    """Return (times, subjects) where subjects[i] = (cx, cy, size) in SOURCE px or None."""
    import cv2
    casc = _cascade()
    times, subjects = [], []
    prev, missing = None, 0
    for t, gray, scale in sample_frames(video, start, dur):
        gray = cv2.equalizeHist(gray)
        mn = max(24, gray.shape[0] // 14)
        found = casc.detectMultiScale(gray, 1.1, 6, minSize=(mn, mn))
        faces = [((x + w / 2) * scale, (y + h / 2) * scale, w * scale) for x, y, w, h in found]
        cur = pick_subject(faces, prev, missing)
        missing = 0 if cur else missing + 1
        if cur:
            prev = cur
        times.append(t)
        subjects.append(cur)
    return times, subjects


def face_found_ratio(subjects):
    return sum(s is not None for s in subjects) / max(1, len(subjects))


def median_face(subjects):
    pts = [s for s in subjects if s is not None]
    if not pts:
        return None
    return tuple(float(np.median([p[i] for p in pts])) for i in range(3))

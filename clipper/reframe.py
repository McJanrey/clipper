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


def build_path(times, subjects, src_w, crop_w):
    """Crop-left-edge keyframes [(t, x)]: smoothed while one speaker holds the frame, a hard cut
    (keys one frame apart) when the speaker changes."""
    hi = max(0, src_w - crop_w)
    keys = []
    for a, b in _segments(subjects):
        if b <= a:
            continue
        ts = times[a:b]
        xs = layout.smooth_path(ts, track_to_targets(subjects[a:b], src_w, crop_w), 0, hi,
                                dead=crop_w * 0.08, vmax=src_w * 0.25, tau=0.45)
        seg = layout.simplify(ts, xs, tol=3.0)
        if keys:
            keys.append((max(keys[-1][0], seg[0][0] - 0.04), keys[-1][1]))  # hold, then cut
        keys += seg
    return keys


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


def choose_speakers(times, frames):
    """frames[i] = {track_id: (cx, cy, size, mouth_activity)}. Returns subjects[i] =
    (cx, cy, size, track_id) of the active speaker, or None. Pure, so it is unit-tested."""
    act, cur, lead_since, out = {}, None, None, []
    for t, fr in zip(times, frames):
        for tid, f in fr.items():
            act[tid] = act.get(tid, f[3]) * (1 - SPEAK_EMA) + f[3] * SPEAK_EMA
        if not fr:
            out.append(None)
            continue
        best = max(fr, key=lambda k: act.get(k, 0))
        if cur not in fr:  # first face, or the speaker left the shot
            cur, lead_since = best, None
        elif best != cur and act[best] > max(act.get(cur, 0), 1e-6) * SPEAK_LEAD:
            lead_since = t if lead_since is None else lead_since
            if t - lead_since >= SPEAK_HOLD:
                cur, lead_since = best, None
        else:
            lead_since = None
        cx, cy, sz, _ = fr[cur]
        out.append((cx, cy, sz, cur))
    return out


def detect_track(video, start, dur):
    """Return (times, subjects) where subjects[i] = (cx, cy, size, track_id) in SOURCE px or None.
    Faces are linked across samples by position; mouth activity = change in the lower third of
    the face between samples minus the face's overall change (head turns / camera moves)."""
    import cv2
    front, side = _cascades()
    times, frames = [], []
    tracks, nxt, prev_gray = {}, 0, None  # tid -> (cx, cy, last sample index, hits), sample px
    for i, (t, gray, scale) in enumerate(sample_frames(video, start, dur)):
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
    return times, choose_speakers(times, frames)


def face_found_ratio(subjects):
    return sum(s is not None for s in subjects) / max(1, len(subjects))


def median_face(subjects):
    pts = [s for s in subjects if s is not None]
    if not pts:
        return None
    return tuple(float(np.median([p[i] for p in pts])) for i in range(3))  # (cx, cy, size); id dropped

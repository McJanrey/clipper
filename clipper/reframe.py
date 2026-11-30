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


def build_path(times, subjects, src_w, crop_w, panels=None):
    """Crop-left-edge keyframes [(t, x)]: smoothed while one speaker holds the frame, a hard cut
    (keys one frame apart) when the speaker changes. `panels` ([(left, right)] source px, composite
    sources) keeps each speaker's crop inside the panel their face is in."""
    lo, hi = 0, max(0, src_w - crop_w)
    keys = []
    for a, b in _segments(subjects):
        if b <= a:
            continue
        ts = times[a:b]
        if panels:
            fx = [s[0] for s in subjects[a:b] if s is not None]
            if fx:
                pl, pr = panel_of(panels, float(np.median(fx)))
                lo, hi = pl, max(pl, pr - crop_w)
        xs = layout.smooth_path(ts, track_to_targets(subjects[a:b], src_w, crop_w), lo, hi,
                                dead=crop_w * 0.08, vmax=src_w * 0.25, tau=0.45)
        seg = layout.simplify(ts, xs, tol=3.0)
        if keys:
            # hold, then cut; across panels it must be a true cut (no frame mid-pan over the divider)
            keys.append((max(keys[-1][0], seg[0][0] - (0.001 if panels else 0.04)), keys[-1][1]))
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


def choose_speakers(times, frames):
    """frames[i] = {track_id: (cx, cy, size, mouth_activity)}. Returns subjects[i] =
    (cx, cy, size, track_id) of the active speaker, or None. Pure, so it is unit-tested."""
    act, cur, lead_since, out, seen = {}, None, None, [], {}  # seen: tid -> (t, face)
    for t, fr in zip(times, frames):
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


def detect_track(video, start, dur, with_dividers=False):
    """Return (times, subjects) (plus the divider x list when with_dividers) where subjects[i] = (cx, cy, size, track_id) in SOURCE px or None.
    Faces are linked across samples by position; mouth activity = change in the lower third of
    the face between samples minus the face's overall change (head turns / camera moves)."""
    import cv2
    front, side = _cascades()
    times, frames = [], []
    tracks, nxt, prev_gray = {}, 0, None  # tid -> (cx, cy, last sample index, hits), sample px
    keep, kscale = [], 1.0
    for i, (t, gray, scale) in enumerate(sample_frames(video, start, dur)):
        if with_dividers and i % 4 == 0 and len(keep) < 60:
            keep.append(gray.copy())
            kscale = scale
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
    subj = choose_speakers(times, frames)
    return (times, subj, find_dividers(keep, kscale)) if with_dividers else (times, subj)


def face_found_ratio(subjects):
    return sum(s is not None for s in subjects) / max(1, len(subjects))


def median_face(subjects):
    pts = [s for s in subjects if s is not None]
    if not pts:
        return None
    return tuple(float(np.median([p[i] for p in pts])) for i in range(3))  # (cx, cy, size); id dropped

"""Cheap per-clip frame checks (numpy only, no models): burned-in subtitles, a stream chat strip,
and a weak opening frame. Frames are grayscale ndarrays grabbed with one ffmpeg seek each."""
import os
import subprocess

import numpy as np

GRAB_W = 640
N_SAMPLES = 8
OPEN_DARK = 35        # mean gray under this = dark first frame
OPEN_EMPTY = 0.01     # share of pixels with any edge under this = nearly empty first frame
OPEN_PENALTY = 10


def grab(video, t, sw, sh, width=GRAB_W):
    """Gray frame of the source at `t` seconds, or None. Popen, not run: one frame per call."""
    w = min(width, sw)
    h = int(round(sh * w / sw)) // 2 * 2
    try:
        p = subprocess.Popen(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", video, "-frames:v", "1",
                              "-vf", f"scale={w}:{h}", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        out = p.communicate(timeout=30)[0]
    except (OSError, subprocess.SubprocessError):
        return None
    return np.frombuffer(out[:w * h], np.uint8).reshape(h, w) if len(out) >= w * h else None


def sample(video, start, end, sw, sh, n=N_SAMPLES):
    """n frames spread over the clip (trimmed 0.5 s each end)."""
    if not os.path.isfile(video):
        return []
    a, b = start + 0.5, max(start + 0.5, end - 0.5)
    return [g for g in (grab(video, a + (b - a) * i / max(1, n - 1), sw, sh) for i in range(n)) if g is not None]


def _edges(g, thr=50):
    return np.abs(np.diff(g.astype(np.int16), axis=1)) > thr   # H x (W-1) horizontal-gradient mask


def _iou(a, b):
    return float((a & b).sum()) / max(1, int((a | b).sum()))


def burned_subs(frames):
    """True when the lower 35% holds a thin, text-dense band that is there in most samples and
    whose content changes between them (the source already has captions; ours would stack on top).
    A static HUD or logo repeats identically, busy gameplay has no band standing out from its rows."""
    fr = [f for f in frames if f is not None]
    if len(fr) < 4:
        return False
    h = fr[0].shape[0]
    bh, y0 = max(3, int(h * 0.06)), int(h * 0.65)
    ys, maps = [], []
    for g in fr:
        e = _edges(g)
        row = e.mean(axis=1)
        c = np.concatenate([[0.0], np.cumsum(row)])
        band = (c[bh:] - c[:-bh]) / bh                       # mean density of the band starting at each row
        y = y0 + int(np.argmax(band[y0:h - bh + 1]))
        m = float(band[y])
        cols = e[y:y + bh].any(axis=0)
        cx = float(np.nonzero(cols)[0].mean()) / e.shape[1] if cols.any() else 0.0
        if m >= 0.04 and m >= 3 * float(np.median(row[y0:])) and cols.mean() >= 0.2 and 0.3 <= cx <= 0.7:
            ys.append(y)
            maps.append((e, y))
    if len(ys) < max(4, 0.6 * len(fr)):
        return False
    y = int(np.median(ys))
    bands = [e[y:y + bh] for e, _ in maps]
    return float(np.mean([_iou(a, b) for a, b in zip(bands, bands[1:])])) < 0.5


def chat_strip(frames):
    """{'side','x','w'} (fractions of frame width: inner edge and width of the strip) for a stream chat
    panel on the left/right edge, else None. Needs a full-height vertical boundary that holds still in
    most samples AND, beyond it, text-like content (rows of edges with gaps) that changes between samples.
    Conservative on purpose: a miss costs nothing, a false hit would squeeze the crop."""
    fr = [f for f in frames if f is not None]
    if len(fr) < 4:
        return None
    E = [_edges(g) for g in fr]
    w = E[0].shape[1]
    cols = np.stack([e.mean(axis=0) for e in E])             # N x W column edge density
    for side, (lo, hi) in (("right", (0.6, 0.88)), ("left", (0.12, 0.4))):
        best, hold = None, 0.0
        for x in range(max(3, int(w * lo)), int(w * hi)):
            ok = (cols[:, x - 2:x + 3].max(axis=1) >= 0.6)
            if ok.mean() >= 0.75 and ok.mean() > hold:
                best, hold = x, float(ok.mean())
        if best is None:
            continue
        strips = [e[:, best + 4:] if side == "right" else e[:, :best - 3] for e in E]
        dens = [float(s.mean()) for s in strips]
        rows = [s.mean(axis=1) for s in strips]
        cv = float(np.mean([r.std() / max(r.mean(), 1e-6) for r in rows]))
        moves = float(np.mean([_iou(a, b) for a, b in zip(strips, strips[1:])]))
        if np.mean([d >= 0.04 for d in dens]) >= 0.75 and cv >= 0.7 and moves < 0.7:
            x = best / w
            return {"side": side, "x": round(x, 3), "w": round(1 - x if side == "right" else x, 3)}
    return None


def chat_region(chat, sw):
    """Source-px (x0, x1) the crop must stay inside to leave the chat strip out, or None."""
    if not chat:
        return None
    m = int(chat["x"] * sw)
    return (0, m - 8) if chat["side"] == "right" else (m + 8, sw)


def weak_frame(g):
    """Dark (mean gray < 35) or nearly empty (almost no edges) frame."""
    return float(g.mean()) < OPEN_DARK or float(_edges(g, 25).mean()) < OPEN_EMPTY


def fix_open(video, words, start, end, sw, sh, shift_ok=True):
    """(start, weak). A weak first frame moves the start to the next word start within 2 s whose
    frame is fine; weak stays True when none is (or shift_ok is False). Never raises."""
    if not os.path.isfile(video):
        return start, False
    g = grab(video, start, sw, sh)
    if g is None or not weak_frame(g):
        return start, False
    if shift_ok:
        for t in [w["start"] for w in words if start + 0.2 < w["start"] <= start + 2.0 and end - w["start"] >= 5][:6]:
            g = grab(video, t, sw, sh)
            if g is not None and not weak_frame(g):
                return t, False
    return start, True

"""Aspect / crop / caption-layout math. Pure functions, no ffmpeg or cv2 here."""
import math

ASPECTS = {"9:16": (1080, 1920), "1:1": (1080, 1080), "16:9": (1920, 1080)}
ASPECT_TAG = {"9:16": "9x16", "1:1": "1x1", "16:9": "16x9"}
REFRAMES = ("auto", "center", "split")
POSITIONS = ("top", "middle", "bottom")
MANUAL = "manual"  # not in REFRAMES: the Home/Settings pickers only offer auto-picked modes
MAX_PATH_POINTS = 50


def _even(n):
    return max(2, int(n) // 2 * 2)


def crop_size(src_w, src_h, aspect):
    """Largest even-sized window of the source that has the target aspect ratio."""
    ow, oh = ASPECTS[aspect]
    r = ow / oh
    if src_w / src_h > r:
        return _even(src_h * r), _even(src_h)
    return _even(src_w), _even(src_w / r)


# ---------- crop path smoothing ----------

def _median3(v):
    return [sorted(v[max(0, i - 1): i + 2])[len(v[max(0, i - 1): i + 2]) // 2] for i in range(len(v))]


def fill_missing(vals, default):
    """Hold last known value; back-fill leading gaps; all-missing -> default (centre)."""
    known = [v for v in vals if v is not None]
    if not known:
        return [default] * len(vals)
    out, last = [], known[0]
    for v in vals:
        last = v if v is not None else last
        out.append(last)
    return out


def smooth_path(times, targets, lo, hi, centre=None, dead=0.0, vmax=400.0, tau=0.35):
    """Turn raw per-sample crop targets (None = no face) into a jitter-free path.

    - gaps hold the last position (centre if nothing was ever seen)
    - 3-tap median kills single-sample outliers
    - dead zone: small drifts are ignored so a still speaker gives a still camera;
      once a real move starts it eases to the target
    - move speed capped at vmax px/s with exponential easing (tau seconds), so a
      subject switch pans smoothly instead of cutting.
    """
    n = len(times)
    if n == 0:
        return []
    centre = (lo + hi) / 2 if centre is None else centre
    tg = [min(hi, max(lo, v)) for v in _median3(fill_missing(targets, centre))]
    cur = tg[0]
    out, moving = [cur], False
    for i in range(1, n):
        dt = max(1e-3, times[i] - times[i - 1])
        err = tg[i] - cur
        if not moving and abs(err) > dead:
            moving = True
        elif moving and abs(err) < dead * 0.25:
            moving = False
        if moving:
            step = err * (1 - math.exp(-dt / tau))
            cap = vmax * dt
            cur += max(-cap, min(cap, step))
        out.append(min(hi, max(lo, cur)))
    return out


def simplify(times, vals, tol=3.0):
    """Douglas-Peucker keyframe reduction: fewest (t, v) points within tol px."""
    pts = list(zip(times, vals))
    if len(pts) <= 2:
        return pts
    keep = {0, len(pts) - 1}
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (ta, va), (tb, vb) = pts[a], pts[b]
        worst, wi = 0.0, None
        for i in range(a + 1, b):
            t, v = pts[i]
            frac = (t - ta) / (tb - ta) if tb > ta else 0
            d = abs(v - (va + (vb - va) * frac))
            if d > worst:
                worst, wi = d, i
        if wi is not None and worst > tol:
            keep.add(wi)
            stack += [(a, wi), (wi, b)]
    return [pts[i] for i in sorted(keep)]


def lerp_expr(keys, var="t"):
    """ffmpeg expression: piecewise-linear interpolation through (t, v) keyframes."""
    if not keys:
        return "0"
    if len(keys) == 1:
        return f"{keys[0][1]:.1f}"
    pieces = []  # (upper time bound or None, expression) in time order; last piece holds the end value
    for (t0, v0), (t1, v1) in zip(keys, keys[1:]):
        dt = max(t1 - t0, 1e-3)
        pieces.append((t1, f"{v0:.1f}+({v1 - v0:.1f})*({var}-{t0:.3f})/{dt:.3f}"))
    pieces.append((None, f"{keys[-1][1]:.1f}"))

    def tree(lo, hi):  # balanced if() tree: nesting depth ~log2(keys); a flat chain broke ffmpeg past ~300 keys
        if lo == hi:
            return pieces[lo][1]
        mid = (lo + hi) // 2
        return f"if(lt({var},{pieces[mid][0]:.3f}),{tree(lo, mid)},{tree(mid + 1, hi)})"
    return tree(0, len(pieces) - 1)


# ---------- manual reframe (user keyframes) ----------

def clean_crop_path(points, dur=None):
    """Validate user keyframes [{t,x,y,zoom}] -> sorted clean list, or None if nothing usable.
    x,y = crop-window centre as 0-1 fractions of the source; zoom 1-2 (2 = half-size window);
    t = seconds from clip start (clamped to [0, dur] when dur is known). At most 50 points."""
    if not isinstance(points, (list, tuple)):
        return None
    out = []
    for p in points[:MAX_PATH_POINTS]:
        try:
            t, x, y, z = (float(p[k]) for k in ("t", "x", "y", "zoom"))
        except (TypeError, KeyError, ValueError):
            continue
        if any(v != v or v in (math.inf, -math.inf) for v in (t, x, y, z)):
            continue
        t = max(0.0, t if dur is None else min(t, float(dur)))
        out.append({"t": round(t, 3), "x": min(1.0, max(0.0, x)), "y": min(1.0, max(0.0, y)),
                    "zoom": min(2.0, max(1.0, z))})
    out.sort(key=lambda q: q["t"])
    return out or None


def eased_expr(keys, var="t"):
    """ffmpeg expression through (t, v) keys: ease-in-out between neighbours, held before the
    first and after the last. One key -> a constant."""
    if len(keys) == 1:
        return f"{keys[0][1]:.5f}"
    expr = f"{keys[-1][1]:.5f}"
    for (t0, v0), (t1, v1) in reversed(list(zip(keys, keys[1:]))):
        dt = max(t1 - t0, 1e-3)
        u = f"max(0,{var}-{t0:.3f})/{dt:.3f}"
        expr = f"if(lt({var},{t1:.3f}),{v0:.5f}+({v1 - v0:.5f})*(1-cos(PI*{u}))/2,{expr})"
    return expr


def manual_crop(sw, sh, aspect, path):
    """(filter, ow, oh) for a manual path: crop window of the aspect, shrunk by zoom, centred on
    (x,y) and kept inside the frame, then scaled to the output size. Returns the statement
    body (no labels). Static zooms use a plain crop; changing zooms scale the frame per
    frame (crop w/h cannot change over time) then crop a fixed window."""
    ow, oh = ASPECTS[aspect]
    cw0, ch0 = crop_size(sw, sh, aspect)
    col = lambda k: [(p["t"], p[k]) for p in path]  # noqa: E731
    cx, cy, zs = eased_expr(col("x")), eased_expr(col("y")), {p["zoom"] for p in path}
    if len(zs) == 1:
        z = zs.pop()
        w, h = min(sw, _even(cw0 / z)), min(sh, _even(ch0 / z))
        if len(path) == 1:
            x = int(min(max(0, path[0]["x"] * sw - w / 2), sw - w)) // 2 * 2
            y = int(min(max(0, path[0]["y"] * sh - h / 2), sh - h)) // 2 * 2
            return f"crop={w}:{h}:{x}:{y},scale={ow}:{oh}:flags=lanczos"
        x = f"max(0,min({sw - w},({cx})*{sw}-{w / 2}))"
        y = f"max(0,min({sh - h},({cy})*{sh}-{h / 2}))"
        return f"crop={w}:{h}:'{x}':'{y}',scale={ow}:{oh}:flags=lanczos"
    z = eased_expr(col("zoom"))
    x = f"st(0,2*trunc({sw}*({z})/2));max(0,min(ld(0)-{cw0},({cx})*ld(0)-{cw0 / 2}))"
    y = f"st(0,2*trunc({sh}*({z})/2));max(0,min(ld(0)-{ch0},({cy})*ld(0)-{ch0 / 2}))"
    return (f"scale=w='2*trunc({sw}*({z})/2)':h='2*trunc({sh}*({z})/2)':eval=frame:flags=bilinear,"
            f"crop={cw0}:{ch0}:'{x}':'{y}',scale={ow}:{oh}:flags=lanczos")


# ---------- split screen ----------

def split_heights(out_h, top_frac=0.4):
    top = _even(out_h * top_frac)
    return top, _even(out_h) - top


def clamp_box(box, min_size=0.05):
    """Validate a normalised {x,y,w,h} box (fractions of the source frame).
    Returns a clean box inside [0,1] or None if unusable."""
    try:
        x, y, w, h = (float(box[k]) for k in ("x", "y", "w", "h"))
    except (TypeError, KeyError, ValueError):
        return None
    if any(v != v for v in (x, y, w, h)):
        return None
    w, h = min(1.0, w), min(1.0, h)
    if w < min_size or h < min_size:
        return None
    x, y = min(max(0.0, x), 1 - w), min(max(0.0, y), 1 - h)
    return {"x": x, "y": y, "w": w, "h": h}


def cover_crop(bx, by, bw, bh, tw, th):
    """Crop (x, y, w, h) in pixels from box so it has the aspect tw:th (centred)."""
    r = tw / th
    if bw / bh > r:
        w, h = bh * r, bh
    else:
        w, h = bw, bw / r
    return int(bx + (bw - w) / 2) // 2 * 2, int(by + (bh - h) / 2) // 2 * 2, _even(w), _even(h)


def box_px(box, sw, sh):
    return box["x"] * sw, box["y"] * sh, box["w"] * sw, box["h"] * sh


def cam_box_around(face, sw, sh, tw, th, spread=3.0):
    """Cam region for split mode from a face (cx, cy, size px): a window `spread` face
    widths wide at the top-region aspect, kept inside the frame. Returns normalised box."""
    cx, cy, fs = face
    w = min(sw, fs * spread)
    h = min(sh, w * th / tw)
    w = h * tw / th if h == sh else w
    x = min(max(0, cx - w / 2), sw - w)
    y = min(max(0, cy - h / 2), sh - h)
    return {"x": x / sw, "y": y / sh, "w": w / sw, "h": h / sh}


# ---------- caption layout ----------

_FONT_SCALE = {"9:16": 1.0, "1:1": 0.9, "16:9": 0.62}
# (bottom, top) unsafe fractions of height reserved for platform UI / hook title
_MARGINS = {"9:16": (0.27, 0.17), "1:1": (0.12, 0.17), "16:9": (0.09, 0.16)}
_SIDE = {"9:16": 0.075, "1:1": 0.075, "16:9": 0.16}


def caption_layout(aspect, position="bottom", size_mult=1.0, base_size=90):
    """ASS layout numbers for one aspect: alignment, vertical margin, side margins, font size.
    Everything is a fraction of the output canvas so it stays in the safe area."""
    ow, oh = ASPECTS[aspect]
    pos = position if position in POSITIONS else "bottom"
    bottom, top = _MARGINS[aspect]
    size = int(base_size * _FONT_SCALE[aspect] * max(0.4, min(2.0, size_mult)))
    align, mv = {"bottom": (2, int(oh * bottom)), "top": (8, int(oh * top)), "middle": (5, 0)}[pos]
    side = int(ow * _SIDE[aspect])
    hook_size = int(58 * _FONT_SCALE[aspect])
    return {"w": ow, "h": oh, "alignment": align, "marginv": mv, "marginl": side,
            "marginr": side, "fontsize": size, "hook_size": hook_size,
            "hook_marginv": int(oh * (0.06 if aspect == "9:16" else 0.04))}


def hex_to_ass(c, default="&H00FFFFFF"):
    """'#RRGGBB' -> ASS '&H00BBGGRR'; anything invalid -> default."""
    if isinstance(c, str):
        c = c.strip().lstrip("#")
        if len(c) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in c):
            return f"&H00{c[4:6]}{c[2:4]}{c[0:2]}".upper().replace("&H", "&H")
    return default

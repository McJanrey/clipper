"""Clip edits (zoom punch-ins, sound effects): validation, time mapping, ffmpeg graph pieces.

`t` is in SOURCE seconds (same base as words and cuts). Everything that builds ffmpeg text is pure."""
import math
import uuid

from . import cuts as C
from . import sfx as S

MAX_EDITS = 60
ZOOM_DUR = (0.2, 4.0)
PUNCH_IN, PUNCH_OUT = 0.08, 0.25


def _num(v, lo, hi, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return default if not math.isfinite(v) else min(hi, max(lo, v))


def clean_edits(raw):
    """Validated, clamped, time-sorted edits (max 60). Unknown types/sounds are dropped."""
    out = []
    for e in (raw if isinstance(raw, (list, tuple)) else [])[:MAX_EDITS * 2]:
        if not isinstance(e, dict) or e.get("type") not in ("zoom", "sfx"):
            continue
        t = _num(e.get("t"), 0.0, 1e7, None)
        if t is None:
            continue
        p = e.get("params") if isinstance(e.get("params"), dict) else {}
        eid = str(e.get("id") or uuid.uuid4().hex[:8])[:40]
        if e["type"] == "zoom":
            params = {"scale": round(_num(p.get("scale"), 1.0, 1.6, 1.25), 3),
                      "ease": p.get("ease") if p.get("ease") in ("punch", "smooth") else "punch",
                      "cx": round(_num(p.get("cx"), 0.0, 1.0, 0.5), 3),
                      "cy": round(_num(p.get("cy"), 0.0, 1.0, 0.38), 3)}  # faces sit high in 9:16
            dur = _num(e.get("dur"), *ZOOM_DUR, 1.0)
        else:
            if p.get("sound") not in S.SOUNDS:
                continue
            params = {"sound": p["sound"], "gain_db": round(_num(p.get("gain_db"), -24.0, 6.0, -6.0), 1)}
            dur = S.SOUNDS[p["sound"]][2]
        out.append({"id": eid, "type": e["type"], "t": round(t, 3), "dur": round(dur, 3), "params": params})
    out.sort(key=lambda e: e["t"])
    return out[:MAX_EDITS]


def map_edits(edits, keep_abs, out_dur):
    """Edits with `ot` (output seconds) added. Drops edits outside the kept ranges; a zoom is
    shortened so it stops where its kept range ends and at the clip end."""
    res = []
    for e in edits:
        for a, b in keep_abs:
            if a <= e["t"] < b:
                ot = C.remap_time(e["t"], keep_abs)
                d = min(e["dur"], b - e["t"], out_dur - ot) if e["type"] == "zoom" else e["dur"]
                if e["type"] == "sfx" or d >= 0.1:
                    res.append({**e, "ot": round(ot, 3), "dur": round(d, 3)})
                break
    return res


def _zoom_term(e):
    """ffmpeg expression for one zoom: 1 outside its window, 1..scale inside."""
    t0, d = e["ot"], e["dur"]
    t1 = t0 + d
    if e["params"]["ease"] == "punch":
        a, b = PUNCH_IN, min(PUNCH_OUT, max(d - PUNCH_IN, 0.02))
    else:
        a = b = d * 0.3
    ramp = f"min(1,min((t-{t0:.3f})/{a:.3f},({t1:.3f}-t)/{b:.3f}))"
    if e["params"]["ease"] == "smooth":
        ramp = f"(1-cos(PI*{ramp}))/2"
    return f"(1+{e['params']['scale'] - 1:.4f}*between(t,{t0:.3f},{t1:.3f})*{ramp})"


def zoom_expr(mapped):
    """One expression Z(t) on the output timeline for all zoom edits (overlaps take the max), or None."""
    terms = [_zoom_term(e) for e in mapped if e["type"] == "zoom"]
    if not terms:
        return None
    expr = terms[-1]
    for term in reversed(terms[:-1]):
        expr = f"max({term},{expr})"
    return expr


def zoom_anchor(mapped):
    """(cx, cy) for the whole chain: the first zoom's anchor (one crop expression serves all zooms)."""
    z = next((e["params"] for e in mapped if e["type"] == "zoom"), {})
    return z.get("cx", 0.5), z.get("cy", 0.38)


def zoom_chain(vin, vout, ow, oh, expr, cx=0.5, cy=0.38):
    """Scale up by Z(t), then crop back to the exact output size, keeping (cx, cy) of the frame fixed."""
    return [f"{vin}scale=w='2*trunc(iw*({expr})/2)':h='2*trunc(ih*({expr})/2)':eval=frame:flags=bilinear,"
            f"crop={ow}:{oh}:'{cx:.3f}*(iw-{ow})':'{cy:.3f}*(ih-{oh})'{vout}"]


def sfx_uses(mapped):
    """[(output_ms, sound, gain_db)] for sfx edits."""
    return [(round(e["ot"] * 1000), e["params"]["sound"], e["params"]["gain_db"])
            for e in mapped if e["type"] == "sfx"]


def sfx_chain(uses, sounds, first_idx, speech, vout="[ao]"):
    """Statements mixing each use into the speech. `sounds` = distinct sound ids, input index
    first_idx + position. `speech` = filter label of the speech track or None. Returns (stmts, label)."""
    st, labels = [], []
    for i, s in enumerate(sounds):
        n = sum(1 for u in uses if u[1] == s)
        names = "".join(f"[sp{i}_{j}]" for j in range(n))
        st.append(f"[{first_idx + i}:a]asplit={n}{names}" if n > 1 else f"[{first_idx + i}:a]anull[sp{i}_0]")
    seen = {s: 0 for s in sounds}
    for k, (ms, s, g) in enumerate(uses):
        i = sounds.index(s)
        st.append(f"[sp{i}_{seen[s]}]adelay={ms}|{ms},volume={g:.1f}dB[sx{k}]")
        seen[s] += 1
        labels.append(f"[sx{k}]")
    ins = ([speech] if speech else []) + labels
    st.append(f"{''.join(ins)}amix=inputs={len(ins)}:normalize=0:duration={'first' if speech else 'longest'},"
              f"alimiter=limit=0.95{vout}")
    return st, vout

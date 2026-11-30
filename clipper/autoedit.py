"""AI edit: propose zoom punch-ins and sound effects for one clip.

Candidate moments come from data (word timings, audio loudness). The LLM only picks candidates by
index; code decides every timestamp and enforces the density caps. All times are SOURCE seconds
(the clip's own time base for live clips), like clipper.edits."""
import os
import re
import subprocess
import uuid

import numpy as np

from . import edits as E
from . import pick as P
from . import sfx as S

MODEL = "llama3.1:8b"
MAX_CAND = 30
FIRST_S, ZOOM_GAP, SFX_GAP = 0.4, 2.5, 3.0
PER_10S = {"light": (1, 1), "normal": (2, 1.5), "heavy": (3, 2.5)}  # (zooms, sfx) per 10 s of clip
LAUGH = re.compile(r"^\W*(?:ha(?:ha)+h?|he(?:he)+|lol|lmao|\[?laugh\w*\]?)\W*$", re.I)
NO_WINDOW = 0x08000000


def _ends_sentence(w):
    return str(w.get("word", "")).rstrip("\"')]").endswith((".", "!", "?"))


def _text_near(words, k):
    return " ".join(w["word"] for w in words[max(0, k - 4):k + 5])


def word_candidates(words, start, end):
    """Punch + hook candidates: [{t (word start), te (word end), kind, text, s}], unsorted."""
    ws = [w for w in words if w["end"] > start and w["start"] < end]
    out = []
    for k, w in enumerate(ws):
        nxt = ws[k + 1] if k + 1 < len(ws) else None
        gap = (nxt["start"] - w["end"]) if nxt else 0.0
        if not _ends_sentence(w):
            continue
        punch = str(w["word"]).rstrip("\"')]").endswith(("?", "!")) or gap >= 0.35 or bool(nxt and LAUGH.match(nxt["word"]))
        if punch:
            out.append({"t": w["start"], "te": w["end"], "kind": "punch", "text": _text_near(ws, k), "s": gap})
    hook = next((k for k, w in enumerate(ws) if _ends_sentence(w) and start + 0.5 <= w["end"] <= start + 2.5), None)
    if hook is not None:
        out.append({"t": ws[hook]["end"], "te": ws[hook]["end"], "kind": "hook", "text": _text_near(ws, hook), "s": 9.0})
    return out


def rms_peaks(samples, sr, t0, win=0.1):
    """[(time, z)] loud windows: >= mean + 1.5*std, local maxima, >= 0.5 s apart."""
    n = int(sr * win)
    m = len(samples) // n if n else 0
    if m < 8:
        return []
    r = np.sqrt((samples[:m * n].astype(np.float64).reshape(m, n) ** 2).mean(axis=1))
    mu, sd = float(r.mean()), float(r.std())
    if sd <= 0:
        return []
    out = []
    for i in range(m):
        if r[i] >= mu + 1.5 * sd and r[i] == r[max(0, i - 2):i + 3].max() and (not out or (i - out[-1][0]) * win >= 0.5):
            out.append((i, (r[i] - mu) / sd))
    return [(round(t0 + i * win + win / 2, 3), z) for i, z in out]


def load_audio(source, t0, dur, sr=16000):
    """Mono 16 kHz samples of [t0, t0+dur] of `source`, or None if ffmpeg/audio fails."""
    try:
        p = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t0):.3f}", "-t", f"{dur:.3f}", "-i", source,
                            "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
                           capture_output=True, creationflags=NO_WINDOW if os.name == "nt" else 0)
    except OSError:
        return None
    return np.frombuffer(p.stdout, dtype=np.int16) if p.returncode == 0 and len(p.stdout) > 3200 else None


def build_candidates(words, start, end, peaks=()):
    """<= 30 numbered candidates [{i, t, te, kind, text, s}] spread through the clip, time-sorted."""
    ws = [w for w in words if w["end"] > start and w["start"] < end]
    cands = word_candidates(words, start, end)
    for t, z in peaks:
        k = min(range(len(ws)), key=lambda j: abs(ws[j]["start"] - t), default=None)
        cands.append({"t": t, "te": t, "kind": "loud", "text": _text_near(ws, k) if k is not None else "", "s": z})
    cands = [c for c in cands if start + FIRST_S <= c["t"] < end]
    cands.sort(key=lambda c: (c["t"], c["kind"] != "hook"))
    kept = []
    for c in cands:  # a loud peak right on top of another candidate adds nothing
        if kept and c["t"] - kept[-1]["t"] < 0.3 and c["kind"] == "loud":
            continue
        kept.append(c)
    if len(kept) > MAX_CAND:
        kept = [kept[round(j * (len(kept) - 1) / (MAX_CAND - 1))] for j in range(MAX_CAND)]
    return [{**c, "i": i} for i, c in enumerate(kept)]


def _prompt(words, start, end, cands, density, context):
    text = " ".join(w["word"] for w in words if start <= w["start"] < end)[:1400]
    lines = "\n".join(f'{c["i"]}. [{c["t"] - start:.1f}s {c["kind"]}] "{c["text"]}"' for c in cands)
    return (
        "You are a short-form video editor adding zoom punch-ins and sound effects to a vertical clip." + P._ctx_block(context) +
        f"\n\nCLIP TRANSCRIPT:\n{text}\n\nCANDIDATE MOMENTS (pick only from these numbers):\n{lines}\n\n"
        "Style: zoom with ease \"punch\" on punchlines, reveals and numbers; ease \"smooth\" on emotional build-ups; "
        "whoosh on topic shifts or the hook; boom on big reveals; ding on a number or fact; pop on quick reactions; "
        "record_scratch on \"wait, what?\" moments. Be selective: " +
        {"light": "very few edits", "normal": "a moderate number of edits", "heavy": "plenty of edits"}[density] + ".\n"
        "Return STRICT JSON only, no prose: "
        '{"edits":[{"i":<candidate number>,"type":"zoom"|"sfx","sound":"whoosh|boom|pop|ding|riser|record_scratch",'
        '"scale":<1.1-1.5>,"ease":"punch"|"smooth","why":"<short reason>"}]}')


def llm_picks(raw, cands):
    """Validated picks [{c, type, sound, scale, ease, why}] from LLM JSON. Bad index/type/sound dropped."""
    out, seen = [], set()
    for e in (raw.get("edits") if isinstance(raw, dict) else None) or []:
        if not isinstance(e, dict) or e.get("type") not in ("zoom", "sfx"):
            continue
        try:
            i = int(e["i"])
        except (KeyError, TypeError, ValueError):
            continue
        if not 0 <= i < len(cands) or (i, e["type"]) in seen or (e["type"] == "sfx" and e.get("sound") not in S.SOUNDS):
            continue
        seen.add((i, e["type"]))
        out.append({"c": cands[i], "type": e["type"], "sound": e.get("sound"),
                    "scale": E._num(e.get("scale"), 1.1, 1.5, 1.25),
                    "ease": e.get("ease") if e.get("ease") in ("punch", "smooth") else "punch",
                    "why": str(e.get("why") or "")[:120]})
    return out


def fallback_picks(cands):
    """No LLM: zoom punch on punch candidates, then loud peaks; whoosh on the hook; boom on the loudest peak."""
    out = []
    hook = next((c for c in cands if c["kind"] == "hook"), None)
    loud = sorted((c for c in cands if c["kind"] == "loud"), key=lambda c: -c["s"])
    if hook:
        out.append({"c": hook, "type": "sfx", "sound": "whoosh", "scale": 1.25, "ease": "punch", "why": "hook"})
    if loud:
        out.append({"c": loud[0], "type": "sfx", "sound": "boom", "scale": 1.25, "ease": "punch", "why": "loudest moment"})
    for c in sorted((c for c in cands if c["kind"] == "punch"), key=lambda c: -c["s"]) + loud:
        out.append({"c": c, "type": "zoom", "sound": None, "scale": 1.25, "ease": "punch", "why": c["kind"]})
    return out


def caps(density, dur):
    z, s = PER_10S.get(density, PER_10S["normal"])
    lo = 1 if dur >= 8 else 0
    return max(lo, int(z * dur / 10)), max(lo, int(s * dur / 10))


def _in_cut(t, cuts):
    return any(a <= t < b for a, b in cuts)


def place(picks, words, start, end, cuts, density):
    """Apply caps, spacing, cut/edge rules and durations. Returns edits (clean_edits input) + `why`."""
    nz, ns = caps(density, end - start)
    ws = sorted((w for w in words if w["end"] > start and w["start"] < end), key=lambda w: w["start"])
    starts = [w["start"] for w in ws]
    ends = [w["end"] for w in ws]
    out, zt, st = [], [], []
    for p in picks:
        c = p["c"]
        if p["type"] == "zoom":
            t = c["t"]
            if len(zt) >= nz or t < start + FIRST_S or _in_cut(t, cuts) or any(abs(t - x) < ZOOM_GAP for x in zt):
                continue
            lo, hi = (0.8, 1.6) if p["ease"] == "punch" else (1.5, 3.0)
            nxt = next((starts[k + 1] for k, w in enumerate(ws) if starts[k] >= t - 1e-6 and _ends_sentence(w)
                        and k + 1 < len(ws)), None)  # next sentence start after this one
            d = min(hi, max(lo, nxt - t) if nxt else hi, end - t)
            d = min(d, min((a - t for a, _ in cuts if a > t), default=d))
            if d < 0.3:
                continue
            zt.append(t)
            out.append({"id": uuid.uuid4().hex[:8], "type": "zoom", "t": round(t, 3), "dur": round(d, 3),
                        "params": {"scale": p["scale"], "ease": p["ease"]}, "why": p["why"]})
        else:
            t = c["te"] if c["kind"] != "loud" else c["t"]
            k = next((k for k in range(len(ws)) if starts[k] <= t < ends[k]), None)
            if k is not None and ends[k] - t <= 0.3:  # landing on a word: slide to just after it
                t = ends[k] + 0.02
            if len(st) >= ns or t < start + FIRST_S or t >= end or _in_cut(t, cuts) or any(abs(t - x) < SFX_GAP for x in st):
                continue
            st.append(t)
            out.append({"id": uuid.uuid4().hex[:8], "type": "sfx", "t": round(t, 3), "dur": 0,
                        "params": {"sound": p["sound"]}, "why": p["why"]})
    return out


def propose(words, start, end, cuts, density="normal", peaks=(), context="", llm=None):
    """{"edits":[...], "source":"llm"|"fallback", "candidates": n}. `llm` defaults to pick._llm_json."""
    density = density if density in PER_10S else "normal"
    cands = build_candidates(words, start, end, peaks)
    source, picks = "fallback", []
    if cands:
        try:
            picks = llm_picks((llm or P._llm_json)(_prompt(words, start, end, cands, density, context), MODEL, 0.3,
                                                   num_ctx=4096, timeout=90), cands)
            source = "llm"
        except Exception:  # noqa: BLE001  Ollama down / junk: deterministic fallback
            picks = []
        if not picks:
            source, picks = "fallback", fallback_picks(cands)
    placed = place(picks, words, start, end, [tuple(c) for c in cuts or []], density)
    why = {e["id"]: e["why"] for e in placed}
    edits = [{**e, "why": why.get(e["id"], "")} for e in E.clean_edits(placed)]
    return {"edits": edits, "source": source, "candidates": len(cands)}

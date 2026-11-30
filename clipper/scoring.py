"""Virality score breakdown: Hook / Flow / Value / Trend (0-100) + one-line reason."""

SUBS = ("hook", "flow", "value", "trend")
# weights used only when the LLM omits the overall score
WEIGHTS = {"hook": 0.35, "flow": 0.2, "value": 0.25, "trend": 0.2}


def _num(v):
    """Coerce an LLM value to int 0-100, or None if unusable."""
    if isinstance(v, bool):
        return None
    try:
        f = float(str(v).strip().rstrip("%"))
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return max(0, min(100, int(round(f))))


def parse_scores(raw: dict) -> dict:
    """Normalise an LLM clip dict into {score, hook, flow, value, trend, score_reason,
    scores_estimated}. Missing sub-scores fall back to the overall score (flagged
    estimated); a missing overall is the weighted mean of the sub-scores; 50 if nothing."""
    subs = {k: _num(raw.get(k)) for k in SUBS}
    overall = _num(raw.get("score"))
    known = {k: v for k, v in subs.items() if v is not None}
    if overall is None:
        if known:
            w = sum(WEIGHTS[k] for k in known)
            overall = int(round(sum(WEIGHTS[k] * v for k, v in known.items()) / w))
        else:
            overall = 50
    est = len(known) < len(SUBS)
    out = {k: (subs[k] if subs[k] is not None else overall) for k in SUBS}
    reason = str(raw.get("why") or raw.get("score_reason") or raw.get("reason") or "")
    out["score"] = overall
    out["score_reason"] = " ".join(reason.split())[:160]
    out["scores_estimated"] = est
    return out


def flat_scores(score: int, reason: str = "") -> dict:
    """Breakdown for non-LLM clips (action / interval / edited): all equal, flagged estimated."""
    s = max(0, min(100, int(score)))
    return {"score": s, **{k: s for k in SUBS}, "score_reason": reason[:160], "scores_estimated": True}


# Per-video spread, mirroring the rubric: ~10% of candidates 90+, ~25% 75-89, ~35% 60-74, rest below.
# (percentile of rank, score) anchors; linear in between.
CURVE = ((0.0, 96), (0.1, 90), (0.35, 75), (0.7, 60), (1.0, 40))
CAL_MIN = 8


def _curve(p):
    for (p0, s0), (p1, s1) in zip(CURVE, CURVE[1:]):
        if p <= p1:
            return s0 + (s1 - s0) * (p - p0) / (p1 - p0)
    return CURVE[-1][1]


def calibrate(clips):
    """The LLM picks its favourite moments and then grades them, so every pick scores 88-96. Keep
    its ORDER (overall, then sub-score sum) but spread the scores along the rubric by rank, never
    above what the model gave. Raw score kept as raw_score. In place; returns clips.
    shortcut: relative to this video only (a dull video still gets a few 90s); upgrade to an
    absolute prior once real Shorts stats (sources.calibration) cover enough clips."""
    if len(clips) < CAL_MIN:  # live chunks yield a handful each: too few to rank meaningfully
        return clips
    order = sorted(clips, key=lambda c: (c["score"], sum(c.get(k, 0) for k in SUBS)), reverse=True)
    for i, c in enumerate(order):
        raw = c["score"]
        new = min(raw, int(round(_curve(i / (len(order) - 1)))))
        c["raw_score"] = raw
        if new != raw and raw:
            for k in SUBS:
                c[k] = max(0, min(100, int(round(c.get(k, raw) * new / raw))))
        c["score"] = new
    return clips

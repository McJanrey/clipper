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

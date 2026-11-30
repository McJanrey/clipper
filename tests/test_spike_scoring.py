"""Action/chat spikes: the LLM judges them; spikes alone stay capped and only nudge."""
from clipper import detect
from clipper.scoring import flat_scores


def _cand(energy, snippet="one two three four five six", reason="high-energy audio spike"):
    return {"start": 0.0, "end": 30.0, "energy": energy, "source": "action",
            **flat_scores(int(40 + (detect.UNJUDGED_MAX - 40) * energy), reason),
            "_snippet": snippet, "_seed": 0}


def _judge(score):
    def j(model, snippet):
        return {"score": score, "hook": score, "flow": score - 5, "value": score, "trend": score - 10,
                "score_reason": "real rationale", "scores_estimated": False,
                "title": "Judged Title", "reason": "What happens in the clip"}
    return j


def test_judged_spike_takes_llm_score_plus_small_nudge():
    c = _cand(1.0)
    detect.judge_spikes([c], "m", judge=_judge(60))
    assert c["score"] == 60 + detect.SPIKE_NUDGE
    assert c["title"] == "Judged Title" and c["reason"] == "What happens in the clip"
    assert c["scores_estimated"] is False and c["flow"] == 55


def test_loud_but_bad_moment_ranks_low_once_judged():
    loud = _cand(1.0)
    detect.judge_spikes([loud], "m", judge=_judge(30))
    assert loud["score"] < 72  # no longer passes the auto threshold just for being loud


def test_unjudged_spike_is_capped_below_judged_range():
    c = _cand(1.0, snippet="")
    detect.judge_spikes([c], "m", judge=lambda m, s: None)
    assert c["score"] == detect.UNJUDGED_MAX and c["scores_estimated"] is True


def test_only_strongest_spikes_are_judged():
    seen = []
    cands = [_cand(e / 10) for e in range(10)]

    def j(model, snippet):
        seen.append(1)
        return None
    detect.judge_spikes(cands, "m", limit=3, judge=j)
    assert len(seen) == 3


def test_chat_boost_respects_caps():
    est = _cand(1.0)                         # unjudged, already at the cap
    judged = {"start": 0.0, "end": 30.0, "score": 98, "scores_estimated": False, "reason": "x"}
    moments = [{"win_start": 0.0, "win_end": 30.0, "strength": 1.0}]
    detect.boost_by_chat([est, judged], moments)
    assert est["score"] == detect.UNJUDGED_MAX
    assert judged["score"] == 100


def test_chat_candidate_estimate_capped():
    words = [{"word": "hi", "start": 1.0, "end": 1.2}]
    out = detect._chat_clips([{"time": 50.0, "strength": 1.0}], words, 300.0, 18, 60)
    assert out and out[0]["score"] == detect.UNJUDGED_MAX

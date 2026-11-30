"""Hybrid clip detection: transcript-driven picks + audio-energy action moments.

Speech clips come from the LLM reading the transcript (great for podcasts/IRL).
Action clips come from loudness spikes in the audio (great for gaming/hype with
little speech). The two are merged, de-overlapped, and ranked together."""
from .pick import dedupe_titles, is_ad_read, judge_clip, pick_clips, title_for
from .scoring import calibrate, flat_scores
from .signals import energy_peaks

# Spikes alone don't say whether a moment is any good, so an unjudged (no-speech) spike
# is capped at UNJUDGED_MAX: the loudest still clear the usual 72 bar, but never outrank
# a clip the LLM actually judged higher. Spikes only nudge judged clips.
UNJUDGED_MAX = 75
SPIKE_NUDGE = 5
JUDGE_LIMIT = 12  # LLM calls per chunk, strongest spikes first


def _snippet(words, start, end):
    return " ".join(w["word"] for w in words if w["start"] >= start and w["end"] <= end)


def _action_clips(wav, words, duration, model, min_s, max_s):
    """Build candidate clips centered on audio-energy peaks."""
    peaks = energy_peaks(wav, min_gap=max(min_s, 25))
    if not peaks:
        return []
    clip_len = min(max_s, max(min_s, 30))
    out = []
    for i, pk in enumerate(peaks):
        # put the spike ~40% in, so the build-up and payoff are both captured
        start = max(0.0, pk["time"] - clip_len * 0.4)
        end = min(duration, start + clip_len)
        start = max(0.0, end - clip_len)
        if end - start < min_s:
            continue
        out.append({
            "start": start, "end": end,
            "energy": pk["energy"],
            # energy is relative to this chunk, so it only estimates: 40..UNJUDGED_MAX
            **flat_scores(int(40 + (UNJUDGED_MAX - 40) * pk["energy"]), "high-energy audio spike"),
            "source": "action",
            "_snippet": _snippet(words, start, end),
            "_seed": i,
        })
    return out


def _chat_clips(moments, words, duration, min_s, max_s):
    """Candidates centred on chat-burst moments (already shifted back to the real moment)."""
    clip_len = min(max_s, max(min_s, 30))
    out = []
    for i, m in enumerate(moments):
        start = max(0.0, m["time"] - clip_len * 0.4)
        end = min(duration, start + clip_len)
        start = max(0.0, end - clip_len)
        if end - start < min_s:
            continue
        out.append({
            "start": start, "end": end, "energy": m["strength"],
            **flat_scores(int(45 + (UNJUDGED_MAX - 45) * m["strength"]), "chat spike"),
            "source": "chat", "_snippet": _snippet(words, start, end), "_seed": 100 + i,
        })
    return out


def judge_spikes(cands, model, limit=JUDGE_LIMIT, judge=judge_clip, context=""):
    """Let the LLM score the strongest spike candidates from their transcript. A judged
    clip takes the LLM's score + a small spike nudge; the rest keep their capped estimate."""
    for c in sorted(cands, key=lambda c: c.get("energy", 0), reverse=True)[:limit]:
        j = judge(model, c.get("_snippet", ""), context=context) if context else judge(model, c.get("_snippet", ""))
        if not j:
            continue
        nudge = int(round(SPIKE_NUDGE * c.get("energy", 0)))
        spike = c.get("reason") or "spike"
        c.update(j)
        c["score"] = min(100, j["score"] + nudge)
        c["reason"] = (j.get("reason") or spike)
        if not c.get("title"):
            c.pop("title", None)
    return cands


def boost_by_chat(clips, moments, bonus=SPIKE_NUDGE):
    """Chat burst inside a candidate's span (moment window, shifted back) lifts its score."""
    for c in clips:
        for m in moments:
            if c["start"] <= m["win_end"] and c["end"] >= m["win_start"]:
                cap = UNJUDGED_MAX if c.get("scores_estimated") else 100
                c["score"] = min(cap, max(c["score"], c["score"] + int(round(bonus * m["strength"]))))
                c["reason"] = ((c.get("reason") or "") + " + chat spike").strip(" +")
                break
    return clips


def interval_clips(duration, interval, start=0.0):
    """Chop [start, duration] into fixed-length clips (timeline mode)."""
    clips = []
    k = 1
    t = float(start)
    while t < duration:
        end = min(duration, t + interval)
        if end - t >= max(3.0, interval * 0.3):  # skip a tiny trailing sliver
            clips.append({
                "start": t, "end": end, "title": f"Part {k}",
                "reason": "interval", "source": "interval", **flat_scores(0),
            })
        t += interval
        k += 1
    return clips


def detect_clips(video, wav, words, duration, model="llama3.1:8b", n=40,
                 min_s=18, max_s=60, extra_prompt=None, min_score=0, chat_moments=None,
                 context="", avoid_titles=None):
    """Return clips mixing speech-driven and action-driven moments.

    If min_score > 0 (auto mode) every non-overlapping moment at/above that
    score is kept, up to n. If min_score == 0, the top n are kept.
    context: "who we are clipping" string for every LLM prompt (see pick.build_context).
    avoid_titles: titles already in the session/project; new titles are made distinct from them.
    """
    speech = pick_clips(words, duration, model=model, n=n,
                        min_s=min_s, max_s=max_s, extra_prompt=extra_prompt,
                        context=context, avoid_titles=avoid_titles)
    for c in speech:
        c["source"] = "speech"

    action = _action_clips(wav, words, duration, model, min_s, max_s)
    chat = _chat_clips(chat_moments, words, duration, min_s, max_s) if chat_moments else []
    judge_spikes(action + chat, model, context=context)
    if chat_moments:
        boost_by_chat(speech + action, chat_moments)

    print(f"[detect] {len(speech)} speech + {len(action)} action + {len(chat)} chat candidates")

    # merge, prefer higher score, drop overlaps, apply score threshold
    allc = [c for c in speech + action + chat if not is_ad_read(_snippet(words, c["start"], c["end"]))]
    allc = sorted(calibrate(allc), key=lambda c: c["score"], reverse=True)
    kept = []
    for c in allc:
        if c["score"] < min_score:
            continue
        if any(not (c["end"] <= k["start"] or c["start"] >= k["end"]) for k in kept):
            continue
        kept.append(c)
        if len(kept) >= n:
            break

    # title the surviving action clips (cheap: only the ones we keep)
    seen = list(avoid_titles or []) + [c["title"] for c in kept if c.get("title")]
    for c in kept:
        if c.get("source") in ("action", "chat"):  # judged titles get the same best-of-5 pass
            c["title"] = title_for(model, c.get("_snippet", ""), seed=c.get("_seed", 0),
                                   context=context, avoid=seen, extra=[c.get("title")])
            seen.append(c["title"])
    # unique vs the session's existing titles and each other (best-scored clip keeps its title)
    dedupe_titles(kept, model, avoid_titles or (), context,
                  snippet_for=lambda c: c.get("_snippet") or _snippet(words, c["start"], c["end"]))
    for c in kept:
        c.pop("_snippet", None)
        c.pop("_seed", None)
        c.pop("energy", None)
        c.setdefault("reason", "high-energy moment")
    return kept

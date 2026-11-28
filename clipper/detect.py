"""Hybrid clip detection: transcript-driven picks + audio-energy action moments.

Speech clips come from the LLM reading the transcript (great for podcasts/IRL).
Action clips come from loudness spikes in the audio (great for gaming/hype with
little speech). The two are merged, de-overlapped, and ranked together."""
from .pick import pick_clips, title_for
from .scoring import flat_scores
from .signals import energy_peaks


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
            # energy 0..1 -> score ~40..95 so loud action competes with speech picks
            **flat_scores(int(40 + 55 * pk["energy"]), "high-energy audio spike"),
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
            "start": start, "end": end,
            **flat_scores(int(45 + 50 * m["strength"]), "chat spike"),
            "source": "chat", "_snippet": _snippet(words, start, end), "_seed": 100 + i,
        })
    return out


def boost_by_chat(clips, moments, bonus=15):
    """Chat burst inside a candidate's span (moment window, shifted back) lifts its score."""
    for c in clips:
        for m in moments:
            if c["start"] <= m["win_end"] and c["end"] >= m["win_start"]:
                c["score"] = min(100, c["score"] + int(round(bonus * m["strength"])))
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
                 min_s=18, max_s=60, extra_prompt=None, min_score=0, chat_moments=None):
    """Return clips mixing speech-driven and action-driven moments.

    If min_score > 0 (auto mode) every non-overlapping moment at/above that
    score is kept, up to n. If min_score == 0, the top n are kept.
    """
    speech = pick_clips(words, duration, model=model, n=n,
                        min_s=min_s, max_s=max_s, extra_prompt=extra_prompt)
    for c in speech:
        c["source"] = "speech"

    action = _action_clips(wav, words, duration, model, min_s, max_s)
    chat = []
    if chat_moments:
        boost_by_chat(speech + action, chat_moments)
        chat = _chat_clips(chat_moments, words, duration, min_s, max_s)

    print(f"[detect] {len(speech)} speech + {len(action)} action + {len(chat)} chat candidates")

    # merge, prefer higher score, drop overlaps, apply score threshold
    allc = sorted(speech + action + chat, key=lambda c: c["score"], reverse=True)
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
    for c in kept:
        if c.get("source") in ("action", "chat") and not c.get("title"):
            c["title"] = title_for(model, c.pop("_snippet", ""), seed=c.get("_seed", 0))
        c.pop("_snippet", None)
        c.pop("_seed", None)
        c.pop("energy", None)
        c.setdefault("reason", "high-energy moment")
    return kept

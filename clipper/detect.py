"""Hybrid clip detection: transcript-driven picks + audio-energy action moments.

Speech clips come from the LLM reading the transcript (great for podcasts/IRL).
Action clips come from loudness spikes in the audio (great for gaming/hype with
little speech). The two are merged, de-overlapped, and ranked together."""
from .pick import pick_clips, title_for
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
            "score": int(40 + 55 * pk["energy"]),
            "source": "action",
            "_snippet": _snippet(words, start, end),
            "_seed": i,
        })
    return out


def detect_clips(video, wav, words, duration, model="llama3.1:8b", n=6,
                 min_s=18, max_s=60, extra_prompt=None):
    """Return up to n clips mixing speech-driven and action-driven moments."""
    speech = pick_clips(words, duration, model=model, n=n,
                        min_s=min_s, max_s=max_s, extra_prompt=extra_prompt)
    for c in speech:
        c["source"] = "speech"

    action = _action_clips(wav, words, duration, model, min_s, max_s)

    print(f"[detect] {len(speech)} speech + {len(action)} action candidates")

    # merge, prefer higher score, drop overlaps
    allc = sorted(speech + action, key=lambda c: c["score"], reverse=True)
    kept = []
    for c in allc:
        if any(not (c["end"] <= k["start"] or c["start"] >= k["end"]) for k in kept):
            continue
        kept.append(c)
        if len(kept) >= n:
            break

    # title the surviving action clips (cheap: only the ones we keep)
    for c in kept:
        if c.get("source") == "action" and not c.get("title"):
            c["title"] = title_for(model, c.pop("_snippet", ""), seed=c.get("_seed", 0))
        c.pop("_snippet", None)
        c.pop("_seed", None)
        c.pop("energy", None)
        c.setdefault("reason", "high-energy moment")
    return kept

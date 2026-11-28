"""Pure range math for silence / filler / transcript-based cuts.

All times are seconds on the SOURCE timeline unless noted. A "cut" is a (start, end)
span to REMOVE; "keep" spans are what remains of the clip."""
import re

FILLERS = {"um", "umm", "uh", "uhh", "uhm", "er", "erm", "ah", "ahh", "hmm", "mm", "mmm", "eh"}
MIN_KEEP = 0.15  # drop kept slivers shorter than this (s)


def norm(word: str) -> str:
    return re.sub(r"[^a-z]", "", word.lower())


def merge_ranges(ranges, join=0.0):
    """Sort and merge overlapping/touching (within `join`) ranges; drops empty ones."""
    rs = sorted((float(a), float(b)) for a, b in ranges if b > a)
    out = []
    for a, b in rs:
        if out and a <= out[-1][1] + join:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def silence_cuts(words, start, end, min_gap_ms=600, pad_ms=120):
    """Ranges of dead air inside [start, end] longer than min_gap_ms, trimmed by pad_ms
    on each side so a natural beat of pause remains. Words must be sorted."""
    gap, pad = min_gap_ms / 1000.0, pad_ms / 1000.0
    ws = [w for w in words if w["end"] > start and w["start"] < end]
    cuts = []
    prev_end = start
    for w in ws:
        ws_, we = max(w["start"], start), min(w["end"], end)
        if ws_ - prev_end > gap:
            cuts.append((prev_end + pad, ws_ - pad))
        prev_end = max(prev_end, we)
    if end - prev_end > gap and ws:
        cuts.append((prev_end + pad, end))  # trailing dead air, no pad needed at the very end
    return [(a, b) for a, b in cuts if b - a > 0.05]


def filler_cuts(words, start, end):
    """Spans of "um/uh"-style filler words inside the clip."""
    return [(max(w["start"], start), min(w["end"], end)) for w in words
            if w["end"] > start and w["start"] < end and norm(w["word"]) in FILLERS
            and w["end"] > w["start"]]


def keep_ranges(start, end, cuts):
    """Complement of cuts inside [start, end] -> list of kept (a, b)."""
    keep, cur = [], float(start)
    for a, b in merge_ranges(cuts):
        a, b = max(a, start), min(b, end)
        if b <= a:
            continue
        if a - cur >= MIN_KEEP:
            keep.append((cur, a))
        cur = max(cur, b)
    if end - cur >= MIN_KEEP:
        keep.append((cur, float(end)))
    return keep


def remap_time(t, keep):
    """Source time -> output time after cuts. Times inside a cut snap to the cut point."""
    out = 0.0
    for a, b in keep:
        if t <= a:
            return out
        if t < b:
            return out + (t - a)
        out += b - a
    return out


def remap_words(words, keep):
    """Words shifted onto the cut timeline; words wholly inside a cut are dropped.
    Result is relative to the first kept span (output t=0)."""
    res = []
    for w in words:
        if not any(w["start"] < b and w["end"] > a for a, b in keep):
            continue
        s, e = remap_time(w["start"], keep), remap_time(w["end"], keep)
        res.append({**w, "start": s, "end": max(e, s + 0.01)})
    return res


def total(keep):
    return sum(b - a for a, b in keep)


def words_to_cuts(words, remove_idx, start, end):
    """Cut ranges from a list of word indices removed in the transcript editor."""
    out = []
    for i in remove_idx:
        if isinstance(i, int) and 0 <= i < len(words):
            w = words[i]
            out.append((max(w["start"], start), min(w["end"], end)))
    return [r for r in out if r[1] > r[0]]


def build_cuts(words, start, end, silence_ms=0, fillers=False, extra=()):
    """Combine all cut sources into one merged list. silence_ms 0 = off."""
    cuts = list(extra)
    if silence_ms and silence_ms > 0:
        cuts += silence_cuts(words, start, end, silence_ms)
    if fillers:
        cuts += filler_cuts(words, start, end)
    return merge_ranges(cuts, join=0.02)

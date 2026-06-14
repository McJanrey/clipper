"""Transcript exports: SRT subtitles and plain text from whisper words."""


def _group(words, max_words=8, max_gap=0.8):
    out, cur = [], []
    for w in words:
        if cur and (
            len(cur) >= max_words
            or w["start"] - cur[-1]["end"] > max_gap
            or cur[-1]["word"][-1:] in ".!?"
        ):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def _ts(t: float) -> str:
    if t < 0:
        t = 0
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    ms = int(round((t - int(t)) * 1000))
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(words) -> str:
    lines = []
    for i, grp in enumerate(_group(words), 1):
        text = " ".join(w["word"] for w in grp).strip()
        lines.append(f"{i}\n{_ts(grp[0]['start'])} --> {_ts(grp[-1]['end'])}\n{text}\n")
    return "\n".join(lines)


def to_txt(words) -> str:
    return " ".join(w["word"] for w in words).strip()

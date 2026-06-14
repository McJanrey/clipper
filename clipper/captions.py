"""Generate karaoke-style ASS captions (Opus-Clip look) for a clip range."""


def _fmt(t: float) -> str:
    if t < 0:
        t = 0
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h:d}:{m:02d}:{s:05.2f}"


def _group(words, max_words=4, max_gap=0.7):
    out, cur = [], []
    for w in words:
        if cur and (
            len(cur) >= max_words
            or w["start"] - cur[-1]["end"] > max_gap
            or cur[-1]["word"][-1:] in ".!?,"
        ):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Pop,Arial Black,90,&H0000F0FF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,6,3,2,80,80,520,1

[Events]
Format: Layer, Start, End, Style, MarginL, MarginR, MarginV, Effect, Text
"""


def build_ass(words, clip_start: float, clip_end: float) -> str:
    """Return ASS file text. Highlight sweeps word-by-word (karaoke \\kf)."""
    inrange = [w for w in words if w["end"] > clip_start and w["start"] < clip_end]
    lines = []
    for grp in _group(inrange):
        start = max(grp[0]["start"], clip_start) - clip_start
        end = min(grp[-1]["end"], clip_end) - clip_start
        text = ""
        for w in grp:
            cs = max(1, round((w["end"] - w["start"]) * 100))
            token = w["word"].upper().replace("{", "(").replace("}", ")")
            text += f"{{\\kf{cs}}}{token} "
        lines.append(
            f"Dialogue: 0,{_fmt(start)},{_fmt(end)},Pop,0,0,0,,{text.strip()}"
        )
    return HEADER + "\n".join(lines) + "\n"

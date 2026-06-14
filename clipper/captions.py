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


# caption style presets. colors are ASS &HAABBGGRR. `primary` = highlighted word,
# `secondary` = idle word. Selectable from the web UI.
CAPTION_PRESETS = {
    "karaoke":  {"font": "Arial Black", "size": 90, "primary": "&H0000F0FF", "secondary": "&H00FFFFFF", "outline": "&H00000000", "ow": 6, "marginv": 520},
    "beasty":   {"font": "Impact",      "size": 96, "primary": "&H0000FF00", "secondary": "&H00FFFFFF", "outline": "&H00000000", "ow": 7, "marginv": 540},
    "pod":      {"font": "Arial Black", "size": 88, "primary": "&H0000FFFF", "secondary": "&H00FFFFFF", "outline": "&H00202020", "ow": 6, "marginv": 560},
    "bounce":   {"font": "Arial Black", "size": 92, "primary": "&H00F0A000", "secondary": "&H00FFFFFF", "outline": "&H00000000", "ow": 7, "marginv": 500},
    "fire":     {"font": "Impact",      "size": 94, "primary": "&H000045FF", "secondary": "&H00FFFFFF", "outline": "&H00000000", "ow": 7, "marginv": 540},
}


def _header(preset: str) -> str:
    p = CAPTION_PRESETS.get(preset, CAPTION_PRESETS["karaoke"])
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Pop,{p['font']},{p['size']},{p['primary']},{p['secondary']},{p['outline']},&H00000000,-1,0,0,0,100,100,0,0,1,{p['ow']},3,2,80,80,{p['marginv']},1
Style: Hook,Arial Black,58,&H00FFFFFF,&H00FFFFFF,&H00202020,&H64000000,-1,0,0,0,100,100,0,0,3,6,0,8,70,70,120,1

[Events]
Format: Layer, Start, End, Style, MarginL, MarginR, MarginV, Effect, Text
"""


def build_ass(words, clip_start: float, clip_end: float, title: str | None = None,
              preset: str = "karaoke") -> str:
    """Return ASS file text. Highlight sweeps word-by-word (karaoke \\kf).
    If title is given, burn a hook headline (boxed) at the top for the whole clip."""
    inrange = [w for w in words if w["end"] > clip_start and w["start"] < clip_end]
    lines = []
    if title:
        head = title.strip().upper().replace("{", "(").replace("}", ")")
        dur = clip_end - clip_start
        lines.append(f"Dialogue: 0,{_fmt(0)},{_fmt(dur)},Hook,0,0,0,,{head}")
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
    return _header(preset) + "\n".join(lines) + "\n"

"""Animated word-level ASS captions. One canvas per aspect ratio, 11 templates,
per-clip overrides (position / size / colours / words per line / uppercase) and a
brand kit (font + colours) layered underneath."""
from .layout import ASPECTS, caption_layout, hex_to_ass

BAND_H = 0.1  # top band height (share of canvas); covers a source stat bar in source rows 2-9.5%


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


# colours are ASS &HAABBGGRR. `primary` = highlighted word, `secondary` = idle word.
# mode: sweep (\kf karaoke) | pop (per-word scale-in) | box (per-word highlight box)
#       | static (whole group, fade) | hype (pop + tilt)
CAPTION_PRESETS = {
    "karaoke":  {"font": "Arial Black", "size": 90, "primary": "&H0000F0FF", "secondary": "&H00FFFFFF", "outline": "&H00000000", "ow": 6, "mode": "sweep", "words": 4, "upper": True},
    "beasty":   {"font": "Impact",      "size": 96, "primary": "&H0000FF00", "secondary": "&H00FFFFFF", "outline": "&H00000000", "ow": 7, "mode": "sweep", "words": 4, "upper": True},
    "pod":      {"font": "Arial Black", "size": 88, "primary": "&H0000FFFF", "secondary": "&H00FFFFFF", "outline": "&H00202020", "ow": 6, "mode": "sweep", "words": 4, "upper": True},
    "bounce":   {"font": "Arial Black", "size": 92, "primary": "&H00F0A000", "secondary": "&H00FFFFFF", "outline": "&H00000000", "ow": 7, "mode": "sweep", "words": 4, "upper": True},
    "fire":     {"font": "Impact",      "size": 94, "primary": "&H000045FF", "secondary": "&H00FFFFFF", "outline": "&H00000000", "ow": 7, "mode": "sweep", "words": 4, "upper": True},
    "pop":      {"font": "Arial Black", "size": 92, "primary": "&H0000F0FF", "secondary": "&H00FFFFFF", "outline": "&H00000000", "ow": 7, "mode": "pop", "words": 3, "upper": True},
    "box":      {"font": "Arial Black", "size": 84, "primary": "&H0000E0FF", "secondary": "&H00FFFFFF", "outline": "&H00000000", "ow": 5, "mode": "box", "words": 4, "upper": True},
    "twoline":  {"font": "Arial Black", "size": 72, "primary": "&H0000F0FF", "secondary": "&H00FFFFFF", "outline": "&H00000000", "ow": 6, "mode": "sweep", "words": 8, "upper": True, "lines": 2},
    "emoji":    {"font": "Segoe UI",    "size": 84, "primary": "&H0000D7FF", "secondary": "&H00FFFFFF", "outline": "&H00000000", "ow": 6, "mode": "sweep", "words": 4, "upper": False},
    "minimal":  {"font": "Arial",       "size": 60, "primary": "&H00FFFFFF", "secondary": "&H00F0F0F0", "outline": "&H00000000", "ow": 3, "mode": "static", "words": 6, "upper": False, "position": "bottom", "low": True},
    "hype":     {"font": "Impact",      "size": 104, "primary": "&H00FF00FF", "secondary": "&H00FFFFFF", "outline": "&H00000000", "ow": 8, "mode": "hype", "words": 3, "upper": True},
}

TEMPLATE_NAMES = tuple(CAPTION_PRESETS)


def _esc(s: str, upper: bool) -> str:
    s = s.replace("\\", " ").replace("{", "(").replace("}", ")").replace("\n", " ")
    return s.upper() if upper else s


def resolve_style(preset, style=None, brand=None):
    """Template < brand kit < per-clip style. Returns a flat dict."""
    p = dict(CAPTION_PRESETS.get(preset, CAPTION_PRESETS["karaoke"]))
    st = style or {}
    br = brand or {}
    if br.get("font"):
        p["font"] = str(br["font"])[:60]
    if br.get("primary"):
        p["primary"] = hex_to_ass(br["primary"], p["primary"])
    if br.get("secondary"):
        p["secondary"] = hex_to_ass(br["secondary"], p["secondary"])
    if st.get("font"):
        p["font"] = str(st["font"])[:60]
    if st.get("primary"):
        p["primary"] = hex_to_ass(st["primary"], p["primary"])
    if st.get("secondary"):
        p["secondary"] = hex_to_ass(st["secondary"], p["secondary"])
    if st.get("uppercase") is not None:
        p["upper"] = bool(st["uppercase"])
    try:
        mw = int(st.get("max_words") or 0)
    except (TypeError, ValueError):
        mw = 0
    if mw:
        p["words"] = max(1, min(12, mw))
    try:
        mult = float(st.get("size") or 1.0)
    except (TypeError, ValueError):
        mult = 1.0
    p["mult"] = max(0.4, min(2.0, mult))
    p["position"] = st.get("position") or p.get("position") or "bottom"
    return p


def _header(aspect, p) -> str:
    lay = caption_layout(aspect, p["position"], p["mult"] * p["size"] / 90.0)
    mv = lay["marginv"]
    if p.get("low") and p["position"] == "bottom":
        mv = int(mv * 0.55)  # "minimal lower": hugs the lower edge, still above UI chrome
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {lay['w']}
PlayResY: {lay['h']}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Pop,{p['font']},{lay['fontsize']},{p['primary']},{p['secondary']},{p['outline']},&H00000000,-1,0,0,0,100,100,0,0,1,{p['ow']},3,{lay['alignment']},{lay['marginl']},{lay['marginr']},{mv},1
Style: Hook,Arial Black,{lay['hook_size']},&H00FFFFFF,&H00FFFFFF,&H00202020,&H64000000,-1,0,0,0,100,100,0,0,3,6,0,8,{lay['marginl']},{lay['marginr']},{lay['hook_marginv']},1

[Events]
Format: Layer, Start, End, Style, MarginL, MarginR, MarginV, Effect, Text
"""


def _sweep(grp, clip_start, clip_end, p):
    start = max(grp[0]["start"], clip_start) - clip_start
    end = min(grp[-1]["end"], clip_end) - clip_start
    brk = (len(grp) + 1) // 2 if p.get("lines") == 2 and len(grp) > 3 else -1
    text = ""
    for i, w in enumerate(grp):
        cs = max(1, round((w["end"] - w["start"]) * 100))
        text += f"{{\\kf{cs}}}{_esc(w['word'], p['upper'])}" + ("\\N" if i + 1 == brk else " ")
    return [(start, end, text.strip())]


def _per_word(grp, clip_start, clip_end, p, hype=False, box=False):
    """One event per spoken word; the whole group stays on screen, active word styled."""
    ev = []
    for i, w in enumerate(grp):
        s = max(w["start"], clip_start) - clip_start
        nxt = grp[i + 1]["start"] if i + 1 < len(grp) else w["end"]
        e = min(max(nxt, w["end"] if i + 1 == len(grp) else nxt), clip_end) - clip_start
        if e - s < 0.04:
            e = s + 0.04
        parts = []
        for j, x in enumerate(grp):
            t = _esc(x["word"], p["upper"])
            if j == i:
                if box:
                    parts.append(f"{{\\1c&H00000000&\\3c{p['primary']}&\\bord14}}{t}{{\\r}}")
                elif hype:
                    tilt = (-4, 3, -2, 4)[i % 4]
                    parts.append(f"{{\\1c{p['primary']}&\\frz{tilt}\\fscx135\\fscy135"
                                 f"\\t(0,90,\\fscx100\\fscy100\\frz0)}}{t}{{\\r}}")
                else:
                    parts.append(f"{{\\1c{p['primary']}&\\fscx60\\fscy60"
                                 f"\\t(0,110,\\fscx115\\fscy115)\\t(110,200,\\fscx100\\fscy100)}}{t}{{\\r}}")
            else:
                parts.append(f"{{\\1c{p['secondary']}&}}{t}{{\\r}}")
        ev.append((s, e, " ".join(parts)))
    return ev


def _static(grp, clip_start, clip_end, p):
    start = max(grp[0]["start"], clip_start) - clip_start
    end = min(grp[-1]["end"], clip_end) - clip_start
    text = " ".join(_esc(w["word"], p["upper"]) for w in grp)
    return [(start, end, "{\\fad(90,90)}" + text)]


def build_ass(words, clip_start: float, clip_end: float, title: str | None = None,
              preset: str = "karaoke", aspect: str = "9:16", style: dict | None = None,
              brand: dict | None = None, band: bool = False, stats=None, verdict=None,
              bridges=None, verdict_at=None) -> str:
    """Return ASS text for one aspect canvas. `words` and the clip range must be on the
    same timeline (render remaps them after silence/filler cuts). Optional hook title is
    boxed at the top for the whole clip. `band` lays a full-width bar behind it that hides a
    source's own top title/stat bar (it would peek out around the title box)."""
    if aspect not in ASPECTS:
        aspect = "9:16"
    p = resolve_style(preset, style, brand)
    inrange = [w for w in words if w["end"] > clip_start and w["start"] < clip_end]
    lines = []
    if title:
        head = _esc(title.strip(), True)
        end = _fmt(clip_end - clip_start)
        if band:
            w, h = ASPECTS[aspect][0], int(ASPECTS[aspect][1] * BAND_H)
            lines.append(f"Dialogue: 0,{_fmt(0)},{end},Hook,0,0,0,,"
                         rf"{{\an7\pos(0,0)\bord0\shad0\1c&H202020&\p1}}m 0 0 l {w} 0 {w} {h} 0 {h}{{\p0}}")
        lines.append(f"Dialogue: 1,{_fmt(0)},{end},Hook,0,0,0,,{head}")
    mode = p["mode"]
    for grp in _group(inrange, p["words"]):
        if mode == "sweep":
            evs = _sweep(grp, clip_start, clip_end, p)
        elif mode == "static":
            evs = _static(grp, clip_start, clip_end, p)
        else:
            evs = _per_word(grp, clip_start, clip_end, p, hype=mode == "hype", box=mode == "box")
        for s, e, text in evs:
            lines.append(f"Dialogue: 0,{_fmt(s)},{_fmt(e)},Pop,0,0,0,,{text}")
    lines += card_events(aspect, clip_end - clip_start, stats, verdict, bridges, verdict_at)
    return _header(aspect, p) + "\n".join(lines) + "\n"


STAT_S, VERDICT_S, BRIDGE_S = 2.2, 3.0, 2.4   # on-screen seconds
_POP = r"\fscx40\fscy40\t(0,140,\fscx105\fscy105)\t(140,220,\fscx100\fscy100)"


def card_events(aspect, clip_len, stats=None, verdict=None, bridges=None, verdict_at=None):
    """ASS lines for our commentary cards (times on the output timeline, seconds from clip start):
    stats [{start, label, text}] pop up green under the title; bridges [{start, text, dur?}] are yellow
    narrator captions; verdict {verdict, question} is the black end card over the last seconds (or from
    `verdict_at` when the spoken verdict sits on an added tail)."""
    w, h = ASPECTS.get(aspect, ASPECTS["9:16"])
    k = h / 1920

    def fs(n):
        return max(10, int(n * k))

    out = []
    vstart = (clip_len - VERDICT_S if verdict_at is None else verdict_at) if (verdict and verdict.get("verdict") and clip_len >= 8) else clip_len
    for st in stats or []:
        s = max(0.0, float(st["start"]))
        if s >= min(clip_len - 0.5, vstart - 0.8):  # never under the verdict card
            continue
        txt = (rf"{{\an8\pos({w // 2},{int(h * 0.27)})\3c&H0060AE27&\bord{fs(18)}\shad0{_POP}\fad(0,200)}}"
               rf"{{\fs{fs(50)}\1c&H0000D6FF&}}{_esc(st['label'], True)}\N{{\fs{fs(100)}\1c&H00FFFFFF&}}{_esc(st['text'], False)}")
        out.append(f"Dialogue: 3,{_fmt(s)},{_fmt(min(vstart, s + STAT_S))},Hook,0,0,0,,{txt}")
    for br in bridges or []:
        s = max(0.0, float(br["start"]))
        if not br.get("text") or s >= min(clip_len - 0.5, vstart - 0.8):
            continue
        txt = (rf"{{\an8\pos({w // 2},{int(h * 0.2)})\3c&H0000D6FF&\1c&H00101010&\bord{fs(16)}\shad0\i1\fad(120,160)}}"
               rf"{{\fs{fs(74)}}}{_esc(br['text'], False)}")
        out.append(f"Dialogue: 3,{_fmt(s)},{_fmt(min(vstart, s + float(br.get('dur') or BRIDGE_S)))},Hook,0,0,0,,{txt}")
    if verdict and verdict.get("verdict") and clip_len >= 8:
        s = vstart
        n = len(verdict["verdict"])
        vfs = 86 if n <= 28 else 72 if n <= 44 else 60  # long verdicts shrink instead of overflowing
        txt = (rf"{{\an5\pos({w // 2},{int(h * 0.45)})\3c&H00101010&\bord{fs(24)}\shad0\fad(150,0){_POP}}}"
               rf"{{\fs{fs(46)}\1c&H0000D6FF&}}OUR VERDICT\N{{\fs{fs(vfs)}\1c&H00FFFFFF&}}{_esc(verdict['verdict'], True)}")
        if verdict.get("question"):
            txt += rf"\N{{\fs{fs(62)}\1c&H0000D6FF&}}{_esc(verdict['question'], False)}"
        out.append(f"Dialogue: 4,{_fmt(s)},{_fmt(clip_len)},Hook,0,0,0,,{txt}")
    return out

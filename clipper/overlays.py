"""Our own commentary on top of a clip, so a Short is more than a re-cut (YouTube's "reused content"
rule wants a meaningful difference from the source):
- stat pop-ups: money said in the clip ("$1,200") shown as a labelled card when it is said
- verdict card: the channel's one-line take + a pick-a-side question over the last seconds
- storyline: 2-3 moments from one episode joined with narrator bridge captions

The LLM only labels and writes short lines; the times and numbers come from the transcript."""
import re

from . import pick as P

# ---------------- money in the transcript ----------------
_ONES = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
         "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
         "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_SCALE = {"hundred": 100, "thousand": 1000, "grand": 1000, "k": 1000, "million": 1_000_000}
_DIGITS = re.compile(r"^\$?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?(k)?$", re.I)
_MONEY_AFTER = {"dollars", "dollar", "bucks", "grand", "a", "per", "month", "monthly", "year", "k"}
MIN_GAP = 2.5    # seconds between two pop-ups
MAX_STATS = 3


def _raw(w):
    return re.sub(r"[^\w$.,]", "", str(w.get("word", "")))


def _tok(w):
    return re.sub(r"[^\w$.,]", "", str(w.get("word", ""))).strip(".,").lower()


def _words_value(toks):
    """'a thousand five hundred' -> 1500; None when the run has no hundred/thousand (too ambiguous)."""
    total, cur, scaled = 0, 0, False
    for t in toks:
        if t in ("a", "and"):
            cur = cur or (1 if t == "a" else cur)
            continue
        if t in _ONES:
            cur += _ONES[t]
        elif t in _TENS:
            cur += _TENS[t]
        elif t in _SCALE:
            scaled = True
            if _SCALE[t] == 100:
                cur = (cur or 1) * 100
            else:
                total = (total + (cur or 1)) * _SCALE[t] if _SCALE[t] > 1000 else total + (cur or 1) * _SCALE[t]
                cur = 0
        else:
            return None
    return total + cur if scaled else None


def find_money(words, start=None, end=None):
    """[{start, end, value}] for amounts of money said in [start, end) (source seconds).
    Digits count when they carry a $ / 'dollars' / 'a month' or are >= 20; spelled-out numbers count
    when they include hundred/thousand. Mentions closer than MIN_GAP keep the first."""
    ws = []
    for w in words:  # "twenty-five" -> "twenty" "five" (same timing)
        if (start is None or w["end"] > start) and (end is None or w["start"] < end):
            parts = [p for p in str(w.get("word", "")).split("-") if p] or [""]
            ws += [{**w, "word": p} for p in parts]
    out, i = [], 0
    while i < len(ws):
        t = _tok(ws[i])
        nxt = _tok(ws[i + 1]) if i + 1 < len(ws) else ""
        while i + 1 < len(ws) and re.fullmatch(r",\d{3}", _raw(ws[i + 1])):  # Whisper splits "$50,000" as "$50" ",000"
            t, i = t + _raw(ws[i + 1]), i + 1
            nxt = _tok(ws[i + 1]) if i + 1 < len(ws) else ""
        m = _DIGITS.match(t)
        if m:
            val = float(m.group(1).replace(",", "")) + (float("0." + m.group(2)) if m.group(2) else 0)
            j = i
            if m.group(3):
                val *= 1000
            elif nxt in _SCALE:  # "5 thousand", "$2 million", "20 grand"
                val *= _SCALE[nxt]
                j = i + 1
            after = _tok(ws[j + 1]) if j + 1 < len(ws) else ""
            if t.startswith("$") or j > i or after in _MONEY_AFTER or val >= 20:
                out.append({"start": ws[i]["start"], "end": ws[j]["end"], "value": val})
            i = j + 1
            continue
        if t in _ONES or t in _TENS or (t == "a" and nxt in ("hundred", "thousand", "grand")):
            j = i
            while j < len(ws) and (_tok(ws[j]) in _ONES or _tok(ws[j]) in _TENS or _tok(ws[j]) in _SCALE or _tok(ws[j]) in ("a", "and")):
                j += 1
            val = _words_value([_tok(w) for w in ws[i:j]])
            if val and val >= 20:
                out.append({"start": ws[i]["start"], "end": ws[j - 1]["end"], "value": float(val)})
                i = j
                continue
        i += 1
    kept = []
    for m in out:
        if not kept or m["start"] - kept[-1]["start"] >= MIN_GAP:
            kept.append(m)
    return kept


def fmt_money(v):
    if v >= 1_000_000:
        return f"${v / 1_000_000:.1f}M".replace(".0M", "M")
    return f"${v:,.0f}" if v >= 100 or v == int(v) else f"${v:,.2f}"


def _around(words, t, n=10):
    i = min(range(len(words)), key=lambda k: abs(words[k]["start"] - t)) if words else 0
    return " ".join(str(w.get("word", "")) for w in words[max(0, i - n):i + n])


def label_stats(model, mentions, words):
    """LLM gives each mention a 1-3 word label ("Monthly income", "Credit card debt") or skips it.
    Returns up to MAX_STATS [{start, end, value, label, text}]."""
    if not mentions:
        return []
    lines = "\n".join(f'{i}: "{_around(words, m["start"])}" (amount: {fmt_money(m["value"])})' for i, m in enumerate(mentions[:8]))
    prompt = ("These are moments in a money talk-show clip where an amount is said. For each, give a 1-3 word label"
              " for WHAT the amount is (e.g. \"Monthly income\", \"Car payment\", \"Credit card debt\", \"DoorDash spend\")."
              " Use an empty label if the amount is not about money or is unclear. Plain words, no swearing."
              ' Return JSON only: {"stats":[{"i":0,"label":"..."}]}\n\n' + lines)
    try:
        raw = P._llm_json(prompt, P.title_model(model), 0.2, timeout=120)
    except Exception:  # noqa: BLE001 - pop-ups are optional
        return []
    out = []
    for s in raw.get("stats") or []:
        try:
            m = mentions[int(s.get("i"))]
        except (TypeError, ValueError, IndexError):
            continue
        label = " ".join(str(s.get("label") or "").split()[:3]).strip()
        if not label or P.has_profanity(label):
            continue
        out.append({**m, "label": label[:24], "text": fmt_money(m["value"])})
    out.sort(key=lambda s: s["start"])
    return out[:MAX_STATS]


# ---------------- verdict ----------------
def verdict_for(model, snippet, title=""):
    """{'verdict': 3-8 word blunt take, 'question': <=7 word pick-a-side question} or None."""
    if len((snippet or "").split()) < 8:
        return None
    prompt = ("You host a Shorts channel that clips streamers and shows. Give YOUR blunt, playful one-line take"
              " on what happens in this clip (3-8 words; a money show gets a money judgement like \"She needs a"
              " budget, not a boyfriend\", a gaming or chatting stream gets a reaction like \"Chat never stood a"
              " chance\"). Never mean about a person's looks or body. Then one short question that makes viewers"
              " pick a side in the comments (max 7 words, like \"Who's really right here?\")."
              " No swearing, no hashtags, no emojis." + (f' The clip title is "{title}".' if title else "")
              + ' Return JSON only: {"verdict":"...","question":"..."}\n\nTranscript:\n' + snippet[:900])
    try:
        raw = P._llm_json(prompt, P.title_model(model), 0.6, timeout=120)
    except Exception:  # noqa: BLE001
        return None
    v = " ".join(str(raw.get("verdict") or "").split())
    q = " ".join(str(raw.get("question") or "").split())
    if not (2 <= len(v.split()) <= 10) or P.has_profanity(v) or P.has_profanity(q):
        return None
    q = q if 2 <= len(q.split()) <= 9 else "Who's right here?"
    return {"verdict": v.rstrip(".")[:70], "question": (q if q.endswith("?") else q.rstrip(".") + "?")[:60]}


def enrich(clip, words, model, stats=True, verdict=True, voice=False):
    """Add stats + verdict (+ the spoken intro hook when `voice`) to a clip dict in place (speech clips
    only). Safe to call twice. Callers pass voice=True only when TTS is available."""
    if clip.get("source", "speech") != "speech":
        return clip
    snip = " ".join(str(w.get("word", "")) for w in words if w["end"] > clip["start"] and w["start"] < clip["end"])
    if stats and "stats" not in clip:
        clip["stats"] = label_stats(model, find_money(words, clip["start"], clip["end"]), words)
    if verdict and "verdict" not in clip:
        clip["verdict"] = verdict_for(model, snip, clip.get("title", ""))
    if voice and "voice_intro" not in clip:
        from . import voiceover as VO
        clip["voice_intro"] = VO.intro_line(model, snip, clip.get("title", ""))
    return clip


# ---------------- storyline ----------------
STORY_WINDOW = 150.0   # seconds either side of the anchor clip the beats may come from
STORY_MAX = 58.0       # total spoken length of the beats
BEAT_MAX = 18.0        # one beat


def pick_story(model, words, anchor_start, anchor_end):
    """Ask the LLM for 3 beats (setup, twist, payoff) near an anchor clip + 2 narrator bridges.
    Returns {'segments': [[s, e], ...], 'bridges': [str, str], 'title': str} snapped to words, or None."""
    lo, hi = max(0.0, anchor_start - STORY_WINDOW), anchor_end + STORY_WINDOW
    win = [w for w in words if lo <= w["start"] < hi]
    if len(win) < 60:
        return None
    tx = "\n".join(P._lines(win))[:9000]
    prompt = ("From this money-audit show transcript (times in seconds), build a 3-beat short story for a"
              " vertical Short: SETUP (the situation), TWIST (the reveal or bad decision), PAYOFF (the reaction"
              " or verdict). Each beat 4-16 seconds, in time order, together under 55 seconds. Also write 2"
              " narrator bridge captions (4-8 words each, present tense, like \"Then Caleb checks her bank"
              " statement...\") that lead into beat 2 and beat 3, and a hook title (3-7 words, one CAPS word,"
              " no swearing). Times must be copied from the transcript."
              ' Return JSON only: {"beats":[{"start":0,"end":0},{"start":0,"end":0},{"start":0,"end":0}],'
              '"bridges":["...","..."],"title":"..."}\n\n' + tx)
    try:
        raw = P._llm_json(prompt, P.title_model(model), 0.5, num_ctx=8192, timeout=300)
    except Exception:  # noqa: BLE001
        return None
    return clean_story(raw, win)


def clean_story(raw, words):
    """Validate an LLM story: 2-3 beats, in order, no overlap, 3-18 s each, total <= STORY_MAX, snapped
    to word edges; bridges trimmed. None if it does not hold up."""
    if not isinstance(raw, dict):
        return None
    beats = []
    for b in raw.get("beats") or []:
        try:
            s, e = float(b["start"]), float(b["end"])
        except (KeyError, TypeError, ValueError):
            return None
        ws = [w for w in words if w["end"] > s and w["start"] < e]
        if not ws:
            return None
        s = ws[0]["start"]
        if len(beats) == 3 or (beats and s < beats[-1][1][-1]["end"]):
            return None
        beats.append([s, ws])
    if not (2 <= len(beats) <= 3):
        return None
    cap = min(BEAT_MAX, STORY_MAX / len(beats))
    out = []
    for s, ws in beats:  # LLMs overshoot: trim long beats back to a sentence end inside the cap
        fit = [w for w in ws if w["end"] - s <= cap] or ws[:1]
        ends = [w for w in fit if str(w.get("word", ""))[-1:] in ".!?" and w["end"] - s >= 3.0]
        e = (ends or fit)[-1]["end"]
        if e - s < 3.0:
            return None
        out.append([round(s, 3), round(e, 3)])
    beats = out
    bridges = [" ".join(str(x).split()[:9]) for x in ((raw.get("bridges") or [])[: len(beats) - 1])]
    bridges = ["" if P.has_profanity(b) else b for b in bridges]  # positional: bridge k leads into beat k+1
    title = P.strip_profanity(str(raw.get("title") or "").strip())[:80] or "The Full Story"
    return {"segments": beats, "bridges": bridges, "title": title}

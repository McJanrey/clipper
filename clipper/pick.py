"""Pick viral clip ranges from the transcript using a local Ollama model."""
import difflib
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request

from .scoring import parse_scores

OLLAMA_URL = "http://localhost:11434/api/generate"
OLLAMA_BASE = "http://localhost:11434"


def ensure_ollama(timeout: int = 25) -> bool:
    """Make sure the Ollama server is reachable; start it if it isn't.

    Returns True if up (or successfully started). Called before transcription so
    a stopped daemon fails fast instead of wasting a full whisper pass."""
    def up() -> bool:
        try:
            urllib.request.urlopen(OLLAMA_BASE + "/api/version", timeout=2)
            return True
        except Exception:  # noqa: BLE001
            return False

    if up():
        return True
    exe = shutil.which("ollama")
    if not exe:
        return False
    print("[ollama] server down — starting it...")
    flags = 0x08000000 if os.name == "nt" else 0
    subprocess.Popen(
        [exe, "serve"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )
    start = time.time()
    while time.time() - start < timeout:
        if up():
            print("[ollama] server is up")
            return True
        time.sleep(1)
    return False


def ollama_models(timeout: float = 3):
    """Installed model names, or None when the Ollama server is unreachable."""
    try:
        with urllib.request.urlopen(OLLAMA_BASE + "/api/tags", timeout=timeout) as r:
            return {m.get("name") for m in json.loads(r.read()).get("models", [])}
    except Exception:  # noqa: BLE001
        return None


def has_model(names, model):
    return model in names or (":" not in model and f"{model}:latest" in names)


def required_models():
    """Models a clip run needs: the moment picker (default) and the title writer."""
    return tuple(dict.fromkeys((os.environ.get("CLIPPER_LLM_MODEL", "llama3.1:8b"), TITLE_MODEL)))


def llm_problem(start: bool = True) -> str:
    """Plain-words reason a run cannot use the LLM right now, or "" when it can."""
    names = ollama_models()
    if names is None and start and ensure_ollama():
        names = ollama_models()
    if names is None:
        return "Ollama is not running"
    for m in required_models():
        if not has_model(names, m):
            return f"Model {m} is missing: run ollama pull {m}"
    return ""

# MJ 2026-11-30: a title is the hook that sells the clip to someone who never saw the video.
# "Crazy on the Bus" / "You Suck" say nothing. Style matched to Caleb Hammer's own TikToks (MJ sent 3).
HOOK_RULE = (" TITLE = the hook that makes a stranger stop scrolling. Say what the clip is ABOUT in"
             " plain words: who + the situation, judged. 3-7 words, makes sense with zero context. Put ONE"
             " judgement or emotion word in CAPS (TERRIBLE, BARELY, NEVER, ZERO); the rest Title Case; '!' at"
             " most once. Use a concrete detail (a number, a job, a habit) when it fits. Credit a name only with"
             " what the transcript shows THAT person said or did; a host is not the guest, so when unsure use a"
             " role (Her, His, Guest, Couple, Caller). No vague labels (Crazy X, Wild Moment, Hot Take), no bare"
             " quotes. Good: 'Her Resume Is TERRIBLE!', 'Single Income Household BARELY Surviving'."
             " Bad: 'Crazy on the Bus', 'You Suck'. These show the STYLE only: never reuse their words; every"
             " fact in the title must come from this transcript.")

RUBRIC = """SCORING RUBRIC for the overall "score" (be honest, not generous):
- 90-100 = exceptional, would post today, rare (about 1 in 20 moments).
- 75-89 = strong, worth posting.
- 60-74 = okay, only if the channel needs volume.
- below 60 = skip.
Scores must be spread out and justified by the "why". Most moments are 40-70. There is no
quota: a great stream can have several 90s, a dull one none."""

SYSTEM = ("""You are a world-class short-form video editor (TikTok, Reels, YouTube Shorts).
You are given a timestamped transcript of a long video. Find the BEST self-contained
moments that would go viral as a standalone vertical clip.

Rules for each clip:
- Must make sense WITHOUT the rest of the video (no "as I said earlier").
- Start on a strong hook, end on a punchline / payoff / clean thought.
- Length between {min_s} and {max_s} seconds.
- Pick moments with emotion, controversy, a surprising claim, a story, a hot take,
  a useful tip, or a funny line. Skip filler, intros, and rambling.
- The FIRST spoken words must already be the hook. Never open on filler or a fragment
  ("oh,", "I'm", "now saying", "I just watched", "so yeah").
- Streams: skip moments that only work if you saw the stream: reading chat or names in chat,
  donation / gifted-sub / tip reads, word or puzzle games (Wordle etc.), and in-jokes. A clip
  must land from the creator's own words and face alone. People-conflict and judgment moments
  (someone did something dumb, a confrontation, a verdict on a decision) perform best.
- NEVER pick an ad: sponsor reads, promo codes, or the creator plugging their own product,
  service, merch or app.

Also grade each clip 0-100 on: hook (how strong the first 3 seconds grab), flow (pacing,
self-contained story arc), value (insight, laugh or emotion delivered), trend (fit with
what is currently popular on short-form). "why" is ONE short sentence on the score.
Titles: no swear words or slurs, not even censored.""" + HOOK_RULE + """

""" + RUBRIC + """

Return STRICT JSON only, no prose:
{{"clips":[{{"start":<seconds float>,"end":<seconds float>,"title":"<3-7 word hook that says what happens>","reason":"<what happens, one sentence>","score":<0-100 overall viral potential>,"hook":<0-100>,"flow":<0-100>,"value":<0-100>,"trend":<0-100>,"why":"<one-line score rationale>"}}]}}
""")


# ---------- who we are clipping ----------
def build_context(creator="", login="", game="", title="", notes="", title_label="Stream title"):
    """Short 'who' string for every LLM prompt. Empty when nothing is known (local files).
    e.g. Creator: CaseOh (twitch.tv/caseoh_). Category: Just Chatting. Stream title: "X". Notes: ..."""
    creator, login = (creator or "").strip(), (login or "").strip()
    if creator.lower() == "local file":
        creator = ""
    name = creator or login
    parts = []
    if name:
        parts.append(f"Creator: {name}" + (f" (twitch.tv/{login})" if login else ""))
    elif login:
        parts.append(f"Channel: twitch.tv/{login}")
    if (game or "").strip():
        parts.append(f"Category: {game.strip()}")
    if (title or "").strip():
        parts.append(f'{title_label}: "{title.strip()[:120]}"')
    if (notes or "").strip():
        parts.append(f"Notes: {' '.join(notes.split())[:300]}")
    return ". ".join(parts) + "." if parts else ""


def _ctx_block(context):
    if not (context or "").strip():
        return ""
    return (
        f"\n\nABOUT THIS VIDEO: {context.strip()}\n"
        "If a creator name is given, refer to them by that name; never say \"the streamer\" or "
        "\"a streamer\" generically. Use the creator's real context (their game and format) "
        "when judging and writing."
    )


# ---------- duplicate titles ----------
AVOID_CAP = 30


def _norm_title(t):
    """lowercase, no punctuation/emoji, single spaces"""
    return " ".join(re.sub(r"[^\w\s]|_", "", str(t or "").lower()).split())


# MJ's rule: no swearing in titles, not even censored (f*ck, sh!t). Word-bounded so
# "class", "assistant", "Dickens" are fine.
NO_SWEAR = " No swear words or slurs in the title, not even censored."
_SWEAR = re.compile(
    r"\b(?:f[\W_]*[u*@#!]+[\W_]*c?[\W_]*k\w*|motherf\w*|sh[\W_]*[i*!1][\W_]*t\w*|bullshit\w*|"
    r"bitch\w*|ass|asses|asshole\w*|jackass\w*|dumbass\w*|bastard\w*|dick|dicks|dickhead\w*|"
    r"cunt\w*|piss\w*|damn\w*|goddamn\w*|wtf|stfu|fml|cock|cocks|pussy|pussies|slut\w*|whore\w*)\b",
    re.I)


def has_profanity(text):
    return bool(_SWEAR.search(str(text or "")))


def strip_profanity(text):
    """Remove swear words and tidy the gaps (last resort when a re-ask still swears)."""
    t = _SWEAR.sub("", str(text or ""))
    return re.sub(r"\s{2,}", " ", re.sub(r"\s+([!?.,'])", r"\1", t)).strip(" -:,!?") or ""


def is_dupe_title(title, existing, ratio=0.8):
    """True if `title` equals (after normalising) or is >= `ratio` similar to any existing title."""
    n = _norm_title(title)
    if not n:
        return False
    for e in existing or []:
        m = _norm_title(e)
        if m and (n == m or difflib.SequenceMatcher(None, n, m).ratio() >= ratio):
            return True
    return False


def _style_block():
    """Titles that did well / badly on our channel, from the daily learn (autopost.json). '' until it has data."""
    d = os.environ.get("CLIPPER_SOURCES_DIR") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "clips", "sources")
    try:
        with open(os.path.join(d, "autopost.json"), encoding="utf-8") as f:
            ex = json.load(f).get("title_examples") or {}
        good, bad = [str(t)[:70] for t in ex.get("good") or []][:5], [str(t)[:70] for t in ex.get("bad") or []][:5]
    except (OSError, ValueError, AttributeError, TypeError):
        return ""
    if not good:
        return ""
    return ("\n\nTitles that worked on this channel: " + " | ".join(good)
            + ("\nTitles that flopped: " + " | ".join(bad) if bad else "") + "\n(Learn the style, never copy them.)")


def _avoid_block(existing, strong=False):
    titles = [t for t in (existing or []) if str(t).strip()][-AVOID_CAP:]
    if not titles:
        return ""
    out = "\n\nAvoid these existing titles (do not reuse or closely paraphrase them): " + " | ".join(titles)
    if strong:
        out += "\nYour last try was too similar. Write a clearly DIFFERENT title about this moment's specific details."
    return out


_STOP = set("the a an and or but of to in on at is it that this i you he she we they was were be so just like um uh"
            " yeah okay oh with for as my your his her its our their there then than".split())


def _distinct_from(text, existing):
    """Title built from the clip's own reason/transcript words that doesn't clash with `existing`."""
    words = [w for w in re.findall(r"[\w']+", text or "") if w.lower() not in _STOP]
    for i in range(0, max(1, len(words) - 3)):
        cand = " ".join(words[i:i + 5]).upper()
        if len(cand.split()) >= 3 and not is_dupe_title(cand, existing):
            return cand[:80]
    return ""


def ensure_unique_title(title, existing, regen, fallback_text=""):
    """Keep `title` unless it is a dupe; then try `regen()` once (stronger prompt), then
    fall back to words from the clip itself. Never appends a number."""
    if not is_dupe_title(title, existing):
        return title
    try:
        t = (regen() or "").strip()
    except Exception:  # noqa: BLE001
        t = ""
    if t and not is_dupe_title(t, existing):
        return t
    return _distinct_from(fallback_text, existing) or title


def dedupe_titles(clips, model, existing=(), context="", snippet_for=None, title_fn=None):
    """Make clip titles unique vs `existing` and each other (in order, best clip keeps its title).
    Mutates clips. snippet_for(clip) -> transcript text for the re-ask/fallback."""
    title_fn = title_fn or title_for
    seen = list(existing or [])
    for i, c in enumerate(clips):
        t = c.get("title") or ""
        if t:
            text = " ".join(x for x in (c.get("reason") or "", snippet_for(c) if snippet_for else c.get("_snippet", "")) if x)
            if has_profanity(t):
                try:
                    t2 = (title_fn(model, text, seed=i, context=context, avoid=seen, strong=True) or "").strip()
                except Exception:  # noqa: BLE001
                    t2 = ""
                t = t2 if t2 and not has_profanity(t2) else (strip_profanity(t2 or t) or _distinct_from(strip_profanity(text), seen) or "Clip")
                c["title"] = t
            c["title"] = ensure_unique_title(
                t, seen,
                lambda: title_fn(model, text, seed=i, context=context, avoid=seen, strong=True),
                fallback_text=text)
        if c.get("title"):
            seen.append(c["title"])
    return clips


def _lines(words, max_words=12, max_gap=1.2):
    """Group words into readable timestamped lines for the LLM."""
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
    return [
        f"[{ln[0]['start']:.1f}] " + " ".join(x["word"] for x in ln) for ln in out
    ]


def _snap_start(words, start):
    """Move start to the beginning of the sentence it falls in, so clips don't
    open mid-thought. Returns the start of the first word after the last
    sentence-ending punctuation before `start`."""
    boundary = 0.0
    for i, w in enumerate(words):
        if w["start"] >= start:
            break
        if w["word"][-1:] in ".!?" and i + 1 < len(words):
            boundary = words[i + 1]["start"]
    return boundary if boundary <= start else start


def _snap_end(words, start, min_s, max_s, duration):
    """Pick a natural clip end: at least min_s after start, ending on the next
    sentence boundary, capped at max_s. Gives varied, sentence-aligned lengths
    instead of flooring everything to min_s."""
    floor = start + min_s
    ceil = min(duration, start + max_s)
    end = floor
    for w in words:
        if w["end"] <= start:
            continue
        if w["end"] > ceil:
            break
        end = w["end"]
        if w["end"] >= floor and w["word"][-1:] in ".!?":
            break  # clean sentence end past the minimum
    return min(max(end, floor), ceil)


def _ask(model, transcript, min_s, max_s, temperature, extra_prompt=None, context="", avoid=None):
    focus = ""
    if extra_prompt:
        focus = (
            f"\n\nMOST IMPORTANT — the user specifically wants: {extra_prompt}\n"
            "Prioritize moments matching that request and score them higher."
        )
    prompt = (
        SYSTEM.format(min_s=min_s, max_s=max_s)
        + focus
        + _ctx_block(context)
        + _avoid_block(avoid)
        + _style_block()
        + "\n\nTRANSCRIPT:\n"
        + transcript
        + "\n\nReturn the JSON now."
    )
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "think": False,  # thinking models (qwen3.6) return empty JSON otherwise
        "options": {"temperature": temperature, "num_ctx": 6144},
    }

    def _call(body_dict):
        req = urllib.request.Request(
            OLLAMA_URL,
            data=json.dumps(body_dict).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=600) as r:
            return json.loads(r.read())

    try:
        resp = _call(payload)
    except urllib.error.HTTPError:
        # model doesn't accept the think flag -> retry without it
        payload.pop("think", None)
        resp = _call(payload)
    raw = resp.get("response", "{}")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # some models wrap or add stray text; grab the outer braces
        s, e = raw.find("{"), raw.rfind("}")
        data = json.loads(raw[s : e + 1]) if s >= 0 else {"clips": []}
    return data.get("clips", [])


HYPE_TITLES = [
    "INSANE MOMENT", "WAIT FOR IT", "NO WAY", "CAUGHT ON STREAM",
    "ABSOLUTE CHAOS", "YOU HAD TO BE THERE", "THIS GOT WILD", "UNREAL",
]


def _llm_json(prompt, model, temperature, num_ctx=2048, timeout=120):
    """One small Ollama call that returns the parsed JSON object (raises on failure)."""
    payload = {
        "model": model, "prompt": prompt, "stream": False, "format": "json",
        "think": False, "options": {"temperature": temperature, "num_ctx": num_ctx},
    }
    req = urllib.request.Request(
        OLLAMA_URL, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(json.loads(r.read()).get("response", "{}"))


# Sponsor reads and the creator's own product plugs make dead Shorts (MJ 2026-11-30: a Caleb
# Hammer "personal loans, best rates" plug got picked). 2+ phrase hits = an ad.
AD_PHRASES = re.compile(
    r"promo code|use code|discount code|coupon|link (?:is )?(?:in|down) (?:the |my )?(?:description|bio)|link below"
    r"|sponsor|brought to you by|free trial|sign up|best rates?|personal loans?|\bapr\b|financial services"
    r"|(?:\d+|percent) off|dot com|\.com\b|check (?:them|it) out|get started|download (?:the|their|our) app"
    r"|first month|limited time|merch|patreon|use my link")


def is_ad_read(text):
    return len(AD_PHRASES.findall(str(text or "").lower())) >= 2


VAGUE = ("crazy", "wild moment", "hot take", "insane moment", "epic moment", "you suck")
EXAMPLE_ECHO = ("resume is terrible", "single income household", "barely surviving")  # HOOK_RULE examples
STOP = set("this that with from they them their have has had what when your just like about into than then "
           "been were will would could should over only very much more most some host guest".split())


# Titles use the bigger model when it is installed: in MJ's 2026-11-30 test on 12 Caleb Hammer
# clips it wrote far more specific hooks than llama3.1:8b (which put TERRIBLE/ZERO on 8 of 12).
# ~17 s per clip vs ~5 s on the RTX 2080 (it does not fully fit in 8 GB).
TITLE_MODEL = "gemma4:12b"  # A/B 2026-12-10: more specific titles than gemma3:12b, faster
_TITLE_MODEL_OK = None


def title_model(default):
    """TITLE_MODEL if Ollama has it, else `default`. Checked once per process."""
    global _TITLE_MODEL_OK
    if _TITLE_MODEL_OK is None:
        try:
            with urllib.request.urlopen(OLLAMA_BASE + "/api/tags", timeout=2) as r:
                names = {m.get("name") for m in json.loads(r.read()).get("models", [])}
            _TITLE_MODEL_OK = TITLE_MODEL in names
        except Exception:  # noqa: BLE001
            _TITLE_MODEL_OK = False
    return TITLE_MODEL if _TITLE_MODEL_OK else default


def _caps(title):
    return {w for w in (re.sub(r"[^A-Za-z]", "", x) for x in str(title or "").split()) if len(w) >= 3 and w.isupper()}


def score_title(title, text, avoid=()):
    """Code check of a candidate hook title against HOOK_RULE; higher is better. Pure, unit-tested."""
    words = str(title or "").split()
    if not words:
        return -99.0
    n, low, tx = len(words), _norm_title(title), " " + _norm_title(text) + " "
    s = 0.0 if 3 <= n <= 7 else -1.5 * (3 - n if n < 3 else n - 7)
    caps = [w for w in (re.sub(r"[^A-Za-z]", "", x) for x in words) if len(w) >= 3 and w.isupper()]
    s += 1.0 if len(caps) == 1 else (-1.5 if len(caps) > 2 else 0.0)
    s -= 3.0 * sum(v in low for v in VAGUE + EXAMPLE_ECHO)
    for w in low.split():  # facts must come from the clip: numbers exactly, words by stem
        if w.isdigit():
            s -= 0 if f" {w}" in tx else 3.0
        elif len(w) >= 4 and w not in STOP and w[:5] not in tx:
            s -= 1.0
    if has_profanity(title):
        s -= 10.0
    if is_dupe_title(title, avoid or ()):
        s -= 5.0
    used = set().union(*(_caps(a) for a in avoid)) if avoid else set()
    s -= 1.0 * len(_caps(title) & used)  # every title shouting TERRIBLE reads like a template
    return s


def title_for(model, snippet: str, seed: int = 0, temperature: float = 0.7,
              context: str = "", avoid=None, strong: bool = False, extra=()) -> str:
    """Hook title: the LLM writes what happens + 5 candidates, code picks the best (score_title).
    `extra` = a title already proposed (e.g. by the batch pick), used only if the LLM fails."""
    snippet = (snippet or "").strip()
    extra = [t for t in extra if t and str(t).strip() and str(t).strip().lower() != "clip"]
    if len(snippet.split()) < 5:
        return extra[0] if extra else HYPE_TITLES[seed % len(HYPE_TITLES)]
    prompt = (
        'First write "what": ONE plain sentence on what actually happens in this clip. Then write 5'
        ' different "titles" for it, each a different angle.' + HOOK_RULE + NO_SWEAR
        + ' Return JSON only: {"what":"...","titles":["...","...","...","...","..."]}' + _ctx_block(context)
        + _avoid_block(avoid, strong) + _style_block() + "\n\nTranscript:\n" + snippet[:900]
    )
    cands = []  # the old batch title only stands in when the LLM gives nothing (it is the weak one)
    try:
        raw = _llm_json(prompt, title_model(model), temperature, timeout=180)
        cands += [str(t).strip().strip('"')[:80] for t in (raw.get("titles") or []) + [raw.get("title")] if t]
    except Exception:  # noqa: BLE001
        pass
    if not cands:
        return extra[0] if extra else HYPE_TITLES[seed % len(HYPE_TITLES)]
    return max(cands, key=lambda t: score_title(t, snippet, avoid))  # max keeps the first on ties


def polish_titles(clips, model, context="", snippet_for=None, existing=()):
    """Re-title each clip with title_for (best of 5; current title kept if the LLM fails). Mutates clips."""
    seen = list(existing or [])
    for i, c in enumerate(clips):
        text = snippet_for(c) if snippet_for else c.get("_snippet", "")
        c["title"] = title_for(model, text, seed=i, context=context, avoid=seen, extra=[c.get("title")])
        seen.append(c["title"])
    return clips


def judge_clip(model, snippet: str, temperature: float = 0.3, context: str = ""):
    """Score an action/chat candidate from what is said in it, on the same rubric as speech
    picks. Returns a dict with title, reason and parse_scores() fields, or None when there
    is too little speech to judge or the model fails."""
    snippet = (snippet or "").strip()
    if len(snippet.split()) < 5:
        return None
    prompt = (
        "This moment from a stream had a spike in audio or chat. Judge it as a YouTube Short "
        "from what is said. Be strict." + HOOK_RULE + NO_SWEAR + "\n" + RUBRIC + _ctx_block(context) + "\n"
        'Return JSON only: {"title":"<3-7 word hook that says what happens>","reason":"<what happens, one '
        'sentence>","score":<0-100>,"hook":<0-100>,"flow":<0-100>,"value":<0-100>,'
        '"trend":<0-100>,"why":"<one-line score rationale>"}\n\nTranscript:\n' + snippet[:1200]
    )
    try:
        raw = _llm_json(prompt, model, temperature)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(raw, dict) or not _num_present(raw):
        return None
    out = parse_scores(raw)
    out["title"] = str(raw.get("title", "")).strip()[:80]
    out["reason"] = str(raw.get("reason", "")).strip()[:200]
    return out


def _num_present(raw):
    """False when the model returned no usable score at all (then the clip stays unjudged)."""
    return any(str(raw.get(k, "")).strip() for k in ("score", "hook", "flow", "value", "trend"))


def summarize(model, text, temperature=0.4):
    """Return a list of short summary bullets for a transcript via Ollama."""
    prompt = (
        "Summarize this video transcript into 5 short, punchy bullet points "
        "covering what it's about and the key moments. "
        'Return STRICT JSON only: {"summary":["...","..."]}\n\n' + text[:8000]
    )
    payload = {
        "model": model, "prompt": prompt, "stream": False, "format": "json",
        "think": False, "options": {"temperature": temperature, "num_ctx": 8192},
    }
    try:
        req = urllib.request.Request(
            OLLAMA_URL, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=180) as r:
            raw = json.loads(r.read()).get("response", "{}")
        out = json.loads(raw).get("summary", [])
        return [str(x).strip() for x in out if str(x).strip()][:8]
    except Exception:  # noqa: BLE001
        return []


def pick_clips(
    words,
    duration,
    model="llama3.1:8b",
    n=6,
    min_s=18,
    max_s=60,
    window_s=600,
    temperature=0.4,
    extra_prompt=None,
    context="",
    avoid_titles=None,
):
    """Return up to n clip dicts sorted by score, clamped to valid ranges."""
    # window long videos so the transcript fits comfortably in context
    windows = []
    start = 0.0
    while start < duration:
        end = start + window_s
        chunk = [w for w in words if start <= w["start"] < end]
        if chunk:
            windows.append(chunk)
        start = end

    raw = []
    for i, chunk in enumerate(windows):
        print(f"[pick] window {i + 1}/{len(windows)} ({len(chunk)} words) -> {model}")
        transcript = "\n".join(_lines(chunk))
        try:
            raw.extend(_ask(model, transcript, min_s, max_s, temperature, extra_prompt, context, avoid_titles))
        except Exception as e:  # noqa: BLE001
            print(f"[pick] window {i + 1} failed: {e}")

    clips = []
    for c in raw:
        try:
            s = max(0.0, float(c["start"]))
            e = min(duration, float(c["end"]))
        except (KeyError, ValueError, TypeError):
            continue
        # purposeful boundaries: open at a sentence start, and (since the LLM's
        # end time is unreliable) rebuild the end to a sentence boundary inside
        # the length range. Gives complete-thought clips, not arbitrary cutoffs.
        s = _snap_start(words, s)
        dur = e - s
        if dur < min_s or dur > max_s:
            e = _snap_end(words, s, min_s, max_s, duration)
            dur = e - s
        if dur < min_s * 0.6:
            continue
        clips.append(
            {
                "start": s,
                "end": e,
                "title": str(c.get("title", "clip")).strip()[:80] or "clip",
                "reason": str(c.get("reason", "")).strip()[:200],
                **parse_scores(c),
            }
        )

    # dedupe overlapping picks, keep higher score
    clips.sort(key=lambda c: c["score"], reverse=True)
    kept = []
    for c in clips:
        if any(not (c["end"] <= k["start"] or c["start"] >= k["end"]) for k in kept):
            continue
        kept.append(c)
        if len(kept) >= n:
            break
    snip = lambda c: " ".join(w["word"] for w in words if c["start"] <= w["start"] < c["end"])  # noqa: E731
    polish_titles(kept, model, context, snip, avoid_titles or ())
    dedupe_titles(kept, model, avoid_titles or (), context, snippet_for=snip)
    return kept


def find_moments(words, duration, query, model="llama3.1:8b", min_s=8, max_s=75, window_s=600,
                 context="", progress=None, ask=None):
    """Every moment matching a free-text request ("every time he roasts a spending habit").
    Returns [{start, end, title, reason}] sorted by start, snapped to sentence starts like the main
    picker. `ask(prompt)` -> dict is injectable for tests; `progress(done, total)` after each window."""
    ask = ask or (lambda p: _llm_json(p, model, 0.2, num_ctx=6144, timeout=600))
    windows, start = [], 0.0
    while start < duration:
        chunk = [w for w in words if start <= w["start"] < start + window_s]
        if chunk:
            windows.append(chunk)
        start += window_s
    found = []
    for i, chunk in enumerate(windows):
        prompt = (
            "You search a timestamped transcript for EVERY moment matching the user's request.\n"
            f'REQUEST: "{str(query).strip()[:300]}"\n'
            f"Return each matching moment as a self-contained clip between {min_s} and {max_s} seconds: "
            "start where the moment starts (a full sentence), end on a clean finish. Only real matches, "
            "no padding; return an empty list when nothing matches. Titles: 3-7 words, no swear words."
            + _ctx_block(context)
            + "\n\nTRANSCRIPT:\n" + "\n".join(_lines(chunk))
            + '\n\nReturn STRICT JSON only: {"moments":[{"start":<seconds float>,"end":<seconds float>,'
              '"title":"<3-7 word hook>","reason":"<why it matches, one sentence>"}]}'
        )
        try:
            found += ask(prompt).get("moments") or []
        except Exception as e:  # noqa: BLE001 - one bad window must not lose the rest
            print(f"[find] window {i + 1} failed: {e}")
        if progress:
            progress(i + 1, len(windows))
    out = []
    for m in sorted((m for m in found if isinstance(m, dict)), key=lambda m: _num(m.get("start"))):
        s, e = _num(m.get("start"), -1), _num(m.get("end"), -1)
        if s < 0 or e <= s:
            continue
        s, e = _snap_start(words, s), min(duration, e)
        if not min_s <= e - s <= max_s:
            e = _snap_end(words, s, min_s, max_s, duration)
        if e - s < min_s * 0.6 or (out and s < out[-1]["end"]):  # too short, or overlaps the previous pick
            continue
        title = str(m.get("title") or "").strip()[:80]
        out.append({"start": s, "end": e, "title": "" if has_profanity(title) else title or "Found moment",
                    "reason": str(m.get("reason") or "").strip()[:200]})
    for c in out:
        c["title"] = c["title"] or "Found moment"
    return out[:30]


def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default

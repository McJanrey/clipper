"""Pick viral clip ranges from the transcript using a local Ollama model."""
import json
import os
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

SYSTEM = """You are a world-class short-form video editor (TikTok, Reels, YouTube Shorts).
You are given a timestamped transcript of a long video. Find the BEST self-contained
moments that would go viral as a standalone vertical clip.

Rules for each clip:
- Must make sense WITHOUT the rest of the video (no "as I said earlier").
- Start on a strong hook, end on a punchline / payoff / clean thought.
- Length between {min_s} and {max_s} seconds.
- Pick moments with emotion, controversy, a surprising claim, a story, a hot take,
  a useful tip, or a funny line. Skip filler, intros, and rambling.

Also grade each clip 0-100 on: hook (how strong the first 3 seconds grab), flow (pacing,
self-contained story arc), value (insight, laugh or emotion delivered), trend (fit with
what is currently popular on short-form). "why" is ONE short sentence on the score.

Return STRICT JSON only, no prose:
{{"clips":[{{"start":<seconds float>,"end":<seconds float>,"title":"<punchy 3-6 word hook>","reason":"<why it pops>","score":<0-100 overall viral potential>,"hook":<0-100>,"flow":<0-100>,"value":<0-100>,"trend":<0-100>,"why":"<one-line score rationale>"}}]}}
"""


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


def _ask(model, transcript, min_s, max_s, temperature, extra_prompt=None):
    focus = ""
    if extra_prompt:
        focus = (
            f"\n\nMOST IMPORTANT — the user specifically wants: {extra_prompt}\n"
            "Prioritize moments matching that request and score them higher."
        )
    prompt = (
        SYSTEM.format(min_s=min_s, max_s=max_s)
        + focus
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


def title_for(model, snippet: str, seed: int = 0, temperature: float = 0.6) -> str:
    """Punchy title for an action clip. Uses qwen if there's enough speech context,
    else falls back to a generic hype title."""
    snippet = (snippet or "").strip()
    if len(snippet.split()) < 5:
        return HYPE_TITLES[seed % len(HYPE_TITLES)]
    prompt = (
        "Give ONE punchy 3-6 word viral title (CAPS ok, no quotes) for this clip "
        'moment. Return JSON {"title":"..."} only.\n\n' + snippet[:600]
    )
    payload = {
        "model": model, "prompt": prompt, "stream": False, "format": "json",
        "think": False, "options": {"temperature": temperature, "num_ctx": 2048},
    }
    try:
        req = urllib.request.Request(
            OLLAMA_URL, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = json.loads(r.read()).get("response", "{}")
        t = json.loads(raw).get("title", "").strip()
        return t[:80] or HYPE_TITLES[seed % len(HYPE_TITLES)]
    except Exception:  # noqa: BLE001
        return HYPE_TITLES[seed % len(HYPE_TITLES)]


def judge_clip(model, snippet: str, temperature: float = 0.3):
    """Score an action/chat candidate from what is said in it, on the same rubric as speech
    picks. Returns a dict with title, reason and parse_scores() fields, or None when there
    is too little speech to judge or the model fails."""
    snippet = (snippet or "").strip()
    if len(snippet.split()) < 5:
        return None
    prompt = (
        "This moment from a stream had a spike in audio or chat. Judge it as a YouTube Short "
        "from what is said. Be strict: most moments are 40-70, only rare ones pass 85. "
        'Return JSON only: {"title":"<punchy 3-6 word hook>","reason":"<what happens, one '
        'sentence>","score":<0-100>,"hook":<0-100>,"flow":<0-100>,"value":<0-100>,'
        '"trend":<0-100>,"why":"<one-line score rationale>"}\n\nTranscript:\n' + snippet[:1200]
    )
    payload = {
        "model": model, "prompt": prompt, "stream": False, "format": "json",
        "think": False, "options": {"temperature": temperature, "num_ctx": 2048},
    }
    try:
        req = urllib.request.Request(
            OLLAMA_URL, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = json.loads(json.loads(r.read()).get("response", "{}"))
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
            raw.extend(_ask(model, transcript, min_s, max_s, temperature, extra_prompt))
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
    return kept

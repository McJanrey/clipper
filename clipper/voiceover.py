"""Our own voice on a clip (YouTube's "reused content" rule wants real commentary): a spoken intro hook over
the first seconds and the verdict card read out at the end. Source audio ducks while we talk.

TTS is Kokoro ONNX run in a subprocess of the system Python that has kokoro-onnx (the Clipper runtime must
not gain packages). If that Python or the models are missing, `available()` is False and clips render as
before. Timing/filter building is pure so it is unit-tested; every outside call is injectable."""
import os
import re
import subprocess
import wave

from . import pick as P

LOCAL = os.environ.get("LOCALAPPDATA", "")
MODELS_DIR = os.path.join(LOCAL, "Clipper", "models")
MODEL_FILES = ("kokoro-v1.0.onnx", "voices-v1.0.bin")
SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tts_kokoro.py")
PY_CANDIDATES = ([r"C:\Python314\python.exe"], ["py", "-3.14"])
TTS_TIMEOUT = 60
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

INTRO_MAX_WORDS = 12
INTRO_AT = 0.15          # s after clip start
MAX_LINE_S = 5.0         # a spoken line longer than this is dropped
DUCK = 0.25              # source level while we talk
DUCK_TAIL = 0.12         # source level under the spoken verdict (tail after the clip)
TAIL_GAP, TAIL_PAD = 0.2, 0.2   # verdict voice starts TAIL_GAP after the clip end; tail = gap + voice + pad (voice + 0.4)
DUCK_PAD = (0.1, 0.15)   # duck starts a bit before / ends a bit after the line

_py = [False, None]      # [looked, command]


def find_python(run=subprocess.run, exists=os.path.exists):
    """First candidate command that can `import kokoro_onnx`, else None."""
    for cmd in PY_CANDIDATES:
        if os.path.isabs(cmd[0]) and not exists(cmd[0]):
            continue
        try:
            r = run(cmd + ["-c", "import kokoro_onnx"], capture_output=True, timeout=60, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0:
            return cmd
    return None


def available(run=subprocess.run, exists=os.path.exists):
    """Models present and a Python with kokoro-onnx found (looked up once per process)."""
    if not all(exists(os.path.join(MODELS_DIR, f)) for f in MODEL_FILES):
        return False
    if not _py[0]:
        _py[:] = [True, find_python(run, exists)]
    return bool(_py[1])


def wav_seconds(path):
    try:
        with wave.open(path, "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except (OSError, EOFError, wave.Error, ZeroDivisionError):
        return 0.0


def synth(text, out_wav, runner=subprocess.run, py=None):
    """Speak `text` into out_wav. Returns its length in seconds, 0.0 on any failure."""
    py = py or (_py[1] if _py[0] else find_python())
    if not py or not text:
        return 0.0
    try:
        r = runner(py + [SCRIPT, text, out_wav], capture_output=True, text=True, timeout=TTS_TIMEOUT,
                   creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return 0.0
    if r.returncode != 0 or not os.path.isfile(out_wav):
        return 0.0
    return wav_seconds(out_wav)


# ---------------- intro hook (LLM) ----------------
def clean_intro(raw):
    """LLM output -> a speakable hook of 3-12 words with no swearing, or None."""
    t = raw.get("hook") if isinstance(raw, dict) else None
    t = re.sub(r"[^\w\s'?!.,\-]", " ", str(t or ""))
    t = " ".join(t.split())
    end = t[-1] if t[-1:] in (".", "?", "!") else ""
    t = P.strip_profanity(t)  # also trims trailing punctuation
    words = t.split()
    if len(words) < 3:
        return None
    t = t + end if end and t[-1] not in ".?!" else t
    if len(words) > INTRO_MAX_WORDS:
        words = words[:INTRO_MAX_WORDS]
        words[-1] = words[-1].rstrip(",;:-")
        t = " ".join(words)
        t = t if t[-1] in ".?!" else t + "."
    return t


def intro_line(model, snippet, title="", llm=None):
    """One spoken hook (a question or bold framing of what is about to happen), or None."""
    if len((snippet or "").split()) < 8:
        return None
    prompt = ("You narrate a Shorts channel that clips streams and shows. Write ONE spoken hook line, at most"
              f" {INTRO_MAX_WORDS} words, that frames what is about to happen in this clip: a question or a bold"
              " statement (like \"Can he really pull this off?\"). Stay neutral about who the people are, never"
              " mean about looks or body. No swearing, no hashtags, no emojis."
              + (f' The clip title is "{title}".' if title else "")
              + ' Return JSON only: {"hook":"..."}\n\nTranscript:\n' + snippet[:900])
    try:
        raw = (llm or P._llm_json)(prompt, P.title_model(model), 0.7, timeout=120)
    except Exception:  # noqa: BLE001 - the voice is optional
        return None
    return clean_intro(raw)


# ---------------- timing ----------------
def plan_texts(intro, verdict, out_dur):
    """[{role, text}] to speak. The verdict line only when the verdict card shows (clip >= 8 s)."""
    out = []
    if intro and out_dur >= 6:
        out.append({"role": "intro", "text": intro})
    if verdict and verdict.get("verdict") and out_dur >= 8:
        out.append({"role": "verdict", "text": str(verdict["verdict"])})
    return out


def place(lines, out_dur):
    """lines [{role, text, path, dur}] -> same with start/end on the output timeline. The intro starts at
    INTRO_AT inside the clip. The verdict plays AFTER the clip's last word, on an added tail that starts at
    out_dur (see tail_len). Lines that are too long or (intro) do not fit are dropped."""
    placed = []
    for ln in lines:
        d = float(ln["dur"])
        if not 0 < d <= MAX_LINE_S:
            continue
        s = INTRO_AT if ln["role"] == "intro" else out_dur + TAIL_GAP
        if ln["role"] == "intro" and s + d > out_dur:
            continue
        placed.append({**ln, "start": round(s, 2), "end": round(s + d, 2)})
    placed.sort(key=lambda p: p["start"])
    return placed


def tail_len(placed, out_dur):
    """Seconds added after the clip for the spoken verdict (0 when there is none)."""
    ends = [p["end"] for p in placed if p["role"] == "verdict"]
    return round(max(ends) - out_dur + TAIL_PAD, 2) if ends else 0.0


def prepare(clip, verdict, out_dur, tmp, tts=None):
    """Synthesize the lines this clip wants and place them. `tts(text, wav) -> seconds` is injectable."""
    lines = []
    for i, t in enumerate(plan_texts(clip.get("voice_intro"), verdict, out_dur)):
        wav = os.path.join(tmp, f"voice{i}.wav")
        d = (tts or synth)(t["text"], wav)
        if d:
            lines.append({**t, "path": wav, "dur": d})
    return place(lines, out_dur)


def intro_card(placed):
    """Caption card (yellow bridge style) so the intro reads without sound, on the output timeline."""
    for p in placed:
        if p["role"] == "intro":
            return {"start": p["start"], "end": p["end"], "text": p["text"], "dur": round(p["end"] - p["start"] + 0.3, 2)}
    return None


def duck_windows(placed):
    """[(from, to, level)]; the verdict (in the tail) ducks the source harder, from the clip end."""
    return [(p["start"] - TAIL_GAP, p["end"] + TAIL_PAD, DUCK_TAIL) if p["role"] == "verdict"
            else (max(0.0, p["start"] - DUCK_PAD[0]), p["end"] + DUCK_PAD[1], DUCK) for p in placed]


def mix_chain(placed, first_idx, speech):
    """ffmpeg statements: delay each voice wav (input first_idx + i) to its start, duck `speech` (a filter
    label, '[0:a]', or None when the source has no audio) inside each window, mix. Returns (stmts, label)."""
    st, labels = [], []
    for i, p in enumerate(placed):
        ms = int(p["start"] * 1000)
        st.append(f"[{first_idx + i}:a]aformat=sample_rates=48000:channel_layouts=stereo,adelay={ms}|{ms}[vl{i}]")
        labels.append(f"[vl{i}]")
    ins = list(labels)
    if speech:
        duck = ",".join(f"volume={v}:enable='between(t,{a:.2f},{b:.2f})'" for a, b, v in duck_windows(placed))
        st.append(f"{speech}{duck}[vd]")
        ins.insert(0, "[vd]")
    st.append(f"{''.join(ins)}amix=inputs={len(ins)}:normalize=0:duration=longest,"
              "alimiter=limit=0.95[vm]")
    return st, "[vm]"

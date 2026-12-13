"""Clipper web app — FastAPI backend wrapping the local clip pipeline.

Run:  python web/server.py   (opens http://localhost:8800)
Spawns clip.py per job, streams progress over SSE, serves the clip gallery.
"""
import asyncio
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import webbrowser

# allow `import clipper` when run as `python web/server.py`
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx
from fastapi import FastAPI
from fastapi.responses import (
    FileResponse, JSONResponse, PlainTextResponse, StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from clipper.version import VERSION, REPO
from clipper import sources as SRC
from clipper import brand as BRAND
from clipper import cuts as CUTS
from clipper import edits as EDITS
from clipper import autoedit as AUTO
from clipper import sfx as SFX
from clipper import scoring as SCORING
from clipper import layout as LAY
from clipper import projects as PRJ
from clipper import twitch as TW
from clipper import livewatch as LW
from clipper import ytstats as YTS
from clipper import ytwatch as YW
from clipper import drive as DR
from clipper import updater as UPD
from clipper import autopost as AP
from clipper import overlays as OV
from clipper import voiceover as VO
from clipper import retention as RET
from clipper import pick as PK
from clipper import health as HEALTH
from clipper import report as REPORT
from clipper.pick import has_profanity, is_ad_read
from clipper.captions import TEMPLATE_NAMES, CAPTION_PRESETS

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
APPROOT = ROOT.parent
CLIP_PY = APPROOT / "clip.py"
JOBS_DIR = APPROOT / "clips" / "web"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
SETTINGS_DIR = Path(os.environ.get("CLIPPER_SETTINGS_DIR") or APPROOT / "clips")
SOURCES_DIR = Path(os.environ.get("CLIPPER_SOURCES_DIR") or APPROOT / "clips" / "sources")

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
app = FastAPI(title="Clipper")
JOBS: dict[str, dict] = {}
BATCHES: dict[str, dict] = {}
# one clip job at a time — a single GPU can't run two whisper passes without
# thrashing VRAM (that stacking is what stalled earlier runs).
RUN_LOCK = threading.Lock()
# Set while the LLM is unusable (Ollama down / model missing). Batch jobs, live chunks and the reel worker
# wait in _llm_gate with their item still queued; the UI shows a red banner. Rechecked every BLOCK_RETRY_S.
BLOCK = {"reason": "", "since": 0.0}
BLOCK_RETRY_S = 60


class ClipReq(BaseModel):
    source: str
    clips: int = 0  # 0 = auto (every moment above min_score)
    min_score: int = 72
    interval: int = 0  # >0 = fixed N-second timeline clips
    model: str = "base"
    llm_model: str = "llama3.1:8b"
    nvenc: bool = True
    title: bool = True
    min_s: int = 18
    max_s: int = 60
    section: str | None = None
    prompt: str | None = None
    caption_style: str = "karaoke"
    vid_title: str | None = None
    vid_thumb: str | None = None
    uploader: str | None = None
    duration: int = 0
    source_slug: str | None = None  # Shorts source profile this job belongs to
    hard_cap: int = 0  # >0 = never exceed N seconds
    # Opus-upgrade options; None = use the saved defaults in settings.json
    aspects: list[str] | None = None
    reframe: str | None = None  # auto | center | split
    cam_box: dict | None = None  # normalised {x,y,w,h} cam region for split
    game_box: dict | None = None
    style: dict | None = None  # caption overrides: position,size,primary,secondary,uppercase,max_words,font
    silence_ms: int | None = None
    remove_fillers: bool | None = None
    chat_peaks: str | None = None  # path to a chat-burst JSON (live clipping)
    context: str = ""  # "who we are clipping" for the LLM prompts; built from uploader/title when empty
    avoid_titles: list[str] | None = None  # titles already in the project; new ones must differ
    voice: bool | None = None  # our spoken intro + verdict; None = source profile, then the global default


class EditReq(BaseModel):
    job_id: str
    start: float
    end: float
    caption_style: str = "karaoke"
    title: str | None = None
    nvenc: bool = True
    aspects: list[str] | None = None
    reframe: str | None = None
    cam_box: dict | None = None
    game_box: dict | None = None
    style: dict | None = None
    silence_ms: int | None = None
    remove_fillers: bool | None = None


def _safe_under(base: Path, *parts: str) -> Path | None:
    """Resolve parts under base, rejecting path traversal (.. / absolute)."""
    p = base
    for part in parts:
        part = os.path.basename(part)  # strip any path components
        if not part or part in (".", ".."):
            return None
        p = p / part
    rp = p.resolve()
    if base.resolve() not in rp.parents and rp != base.resolve():
        return None
    return rp


def _real_title(outdir, req) -> str:
    """Project title: what the video was called (yt-dlp title saved by clip.py) beats a URL/id placeholder."""
    t = req.vid_title or os.path.basename(req.source) or req.source
    if PRJ.unnamed(t):
        try:
            t = (outdir / "source_title.txt").read_text(encoding="utf-8").strip() or t
        except OSError:
            pass
    return t


def _saved(path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _write_meta(job_id: str, req: "ClipReq", status: str, clip_count: int = 0):
    outdir = JOBS_DIR / job_id
    outdir.mkdir(parents=True, exist_ok=True)
    meta = {
        "id": job_id, "source": req.source,
        "title": _real_title(outdir, req),
        "thumbnail": req.vid_thumb or "", "uploader": req.uploader or _saved(outdir / "source_uploader.txt"),
        "duration": req.duration, "created": JOBS.get(job_id, {}).get("t0", time.time()),
        "mode": "interval" if req.interval else "viral",
        "status": status, "clip_count": clip_count,
        "source_slug": req.source_slug or "",
        "seconds": 0 if status == "running" else int(time.time() - JOBS.get(job_id, {}).get("t0", time.time())),
    }
    (outdir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")



def _decorate(c: dict) -> dict:
    """Add poster URLs (derived, not stored). One poster per output file."""
    c["poster"] = os.path.splitext(c["file"])[0] + ".jpg"
    c["posters"] = {a: os.path.splitext(f)[0] + ".jpg" for a, f in (c.get("files") or {}).items()}
    if c.get("yt_title"):
        c["yt_title"] = SRC.upload_title(c)  # always the burned title
    return c


def _clean_opts(aspects, reframe, cam_box, game_box, style, silence_ms, remove_fillers, dflt, crop_path=None, dur=None):
    """Merge request options over saved defaults and clamp everything."""
    asp = [a for a in (aspects or dflt["aspects"]) if a in LAY.ASPECTS]
    st = {}
    if isinstance(style, dict):
        if style.get("position") in LAY.POSITIONS:
            st["position"] = style["position"]
        for k in ("primary", "secondary"):
            if isinstance(style.get(k), str) and BRAND.HEX.match(style[k]):
                st[k] = style[k]
        if isinstance(style.get("font"), str) and style["font"].strip() and not re.search(r"[,\\{}\n]", style["font"]):
            st["font"] = style["font"].strip()[:60]
        if style.get("uppercase") is not None:
            st["uppercase"] = bool(style["uppercase"])
        try:
            if style.get("size") is not None:
                st["size"] = max(0.4, min(2.0, float(style["size"])))
            if style.get("max_words") is not None:
                st["max_words"] = max(1, min(12, int(style["max_words"])))
        except (TypeError, ValueError):
            pass
    if not st.get("position") and dflt.get("position"):
        st["position"] = dflt["position"]
    try:
        sil = max(0, min(5000, int(silence_ms if silence_ms is not None else dflt["silence_ms"])))
    except (TypeError, ValueError):
        sil = 0
    path = LAY.clean_crop_path(crop_path, dur)
    if reframe == LAY.MANUAL:
        reframe = LAY.MANUAL if path else "center"
    return {"aspects": list(dict.fromkeys(asp)) or ["9:16"], "crop_path": path,
            "reframe": reframe if reframe in LAY.REFRAMES + (LAY.MANUAL,) else dflt["reframe"],
            "cam_box": LAY.clamp_box(cam_box) if cam_box else None,
            "game_box": LAY.clamp_box(game_box) if game_box else None,
            "style": st, "silence_ms": sil,
            "remove_fillers": bool(dflt["remove_fillers"] if remove_fillers is None else remove_fillers)}


def _voice_on(voice, slug=None) -> bool:
    """Voice commentary on? explicit flag, else the source profile / channel, else the global default (on).
    Rendering still skips it when TTS is unavailable."""
    if voice is not None:
        return bool(voice)
    prof = SRC.get_profile(SOURCES_DIR, slug) if slug else None
    if prof and prof.get("voice") is not None:
        return bool(prof["voice"])
    return bool(BRAND.load(str(SETTINGS_DIR))["defaults"].get("voice", True))


def _render_opts(req) -> dict:
    return _clean_opts(req.aspects, req.reframe, req.cam_box, req.game_box, req.style,
                       req.silence_ms, req.remove_fillers, BRAND.load(str(SETTINGS_DIR))["defaults"])

def _update_stage(line: str, job: dict):
    try:
        print(line, flush=True)
    except (UnicodeEncodeError, OSError):  # console codepage / no console (pythonw) must not kill the job
        pass
    if "no clips found" in line:
        job["no_clips"] = True  # a quiet chunk, not a crash
    st, pct = None, job["pct"]
    if "[fetch] downloading" in line:
        st, pct = "Downloading video", 8
    elif "[fetch] saved" in line:
        st, pct = "Downloaded", 12
    elif "loading whisper" in line:
        st, pct = "Transcribing audio", 20
    elif "words over" in line:
        st, pct = "Transcribed", 45
    elif line.startswith("[detect]"):
        st, pct = "Finding viral moments", 55
    elif "clips selected" in line or line.startswith("[interval]"):
        m = re.search(r"(\d+)", line)
        if m:
            job["total"] = int(m.group(1))
        st, pct = "Rendering clips", 60
    elif line.startswith("[render]"):
        if ", 9:16," not in line and " failed" not in line:  # one line per aspect; count each clip once
            return
        job["rendered"] += 1
        st = f"Rendering {job['rendered']}/{job['total']}"
        pct = min(95, 60 + int(35 * job["rendered"] / max(1, job["total"])))
    elif line.startswith("OUTDIR="):
        return
    if st:
        job["stage"], job["pct"] = st, pct
        eta = 0
        elapsed = time.time() - job.get("t0", time.time())
        if pct > 4:
            eta = int(elapsed * (100 - pct) / pct)
        job["eta"] = eta
        job["events"].append({"stage": st, "pct": pct, "eta": eta, "status": "running"})


def _llm_gate(job=None):
    """Return once Ollama and the needed models are ready. While not, publish BLOCK and wait (item stays queued)."""
    while True:
        why = PK.llm_problem()
        if not why:
            BLOCK.update(reason="", since=0.0)
            return
        if BLOCK["reason"] != why:
            BLOCK.update(reason=why, since=time.time())
        if job is not None:
            job["stage"] = f"Paused: {why}"
        time.sleep(BLOCK_RETRY_S)


def _run_job(job_id: str, req: ClipReq, mirror: bool = True):
    job = JOBS[job_id]
    outdir = JOBS_DIR / job_id
    outdir.mkdir(parents=True, exist_ok=True)
    # clamp user input to sane ranges
    req.interval = max(0, min(req.interval, 3600))
    req.min_score = max(0, min(req.min_score, 100))
    req.clips = max(0, min(req.clips, 40))
    req.min_s = max(3, min(req.min_s, 600))
    req.max_s = max(req.min_s, min(req.max_s, 600))
    up = (req.uploader or "").strip()
    if not req.context and up and up.lower() != "local file":
        from clipper.pick import build_context
        req.context = build_context(creator=up, title=req.vid_title or "", title_label="Video title")
    _write_meta(job_id, req, "running")

    _llm_gate(job)
    if RUN_LOCK.locked():
        job["stage"] = "Waiting for the current job to finish…"
        job["events"].append({"stage": job["stage"], "pct": 1, "eta": 0, "status": "running"})

    with RUN_LOCK:
        job["t0"] = time.time()  # reset so ETA excludes queue wait
        _run_subprocess(job_id, req, job, outdir)
    if mirror and job.get("status") == "done":
        DR.queue_project(JOBS_DIR, job_id)  # phone-review copy on Drive; never raises


def _run_subprocess(job_id, req, job, outdir):
    cmd = [
        sys.executable, "-u", str(CLIP_PY), req.source,
        "--model", req.model, "--llm-model", req.llm_model,
        "--out", str(outdir), "--min", str(req.min_s), "--max", str(req.max_s),
        "--caption-style", req.caption_style,
    ]
    if req.interval > 0:
        cmd += ["--interval", str(req.interval)]
    else:
        cmd += ["--clips", str(req.clips), "--min-score", str(req.min_score)]
    if req.hard_cap > 0:
        cmd += ["--hard-cap", str(req.hard_cap)]
    o = _render_opts(req)
    cmd += ["--aspects", ",".join(o["aspects"]), "--reframe", o["reframe"],
            "--settings-dir", str(SETTINGS_DIR)]
    if o["silence_ms"]:
        cmd += ["--silence-ms", str(o["silence_ms"])]
    if o["remove_fillers"]:
        cmd.append("--remove-fillers")
    for flag, key in (("--cam-box", "cam_box"), ("--game-box", "game_box"), ("--style", "style")):
        if o[key]:
            cmd += [flag, json.dumps(o[key])]
    if req.chat_peaks:
        cmd += ["--chat-peaks", req.chat_peaks]
    if req.context:
        cmd += ["--context", req.context]
    if req.avoid_titles:
        cmd += ["--avoid-titles", json.dumps(req.avoid_titles[-30:])]
    if req.nvenc:
        cmd.append("--nvenc")
    if not req.title:
        cmd.append("--no-title")
    if not _voice_on(req.voice, req.source_slug):
        cmd.append("--no-voice")
    if req.section:
        cmd += ["--section", req.section]
    if req.prompt:
        cmd += ["--prompt", req.prompt]

    env = os.environ.copy()
    env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    env["PYTHONUNBUFFERED"] = "1"  # stream child progress live instead of buffering
    env["PYTHONIOENCODING"] = "utf-8"  # non-ASCII clip titles crash cp1252 pipes
    try:
        p = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1, env=env, creationflags=NO_WINDOW,
        )
        for line in p.stdout:
            _update_stage(line.rstrip(), job)
        p.wait()
        rc = p.returncode
    except Exception as e:  # noqa: BLE001
        job["events"].append({"stage": f"error: {e}", "pct": 100, "status": "failed"})
        rc = 1

    cj = outdir / "clips.json"
    clips = json.loads(cj.read_text(encoding="utf-8")) if cj.exists() else []
    for c in clips:
        _decorate(c)
    prof = SRC.get_profile(SOURCES_DIR, req.source_slug) if req.source_slug else None
    if prof and clips:
        try:
            for c in clips:
                c.update(SRC.package_clip(SOURCES_DIR, prof, job_id, str(outdir), c, req.source))
            cj.write_text(json.dumps(clips, indent=2), encoding="utf-8")
        except Exception as e:  # noqa: BLE001 - packaging must not fail the job
            print(f"[package] failed: {e}", flush=True)
    job["clips"] = clips
    job["status"] = "done" if rc == 0 and clips else "failed"
    job["pct"] = 100
    job["events"].append({"stage": "Done", "pct": 100, "eta": 0, "status": job["status"]})
    _write_meta(job_id, req, job["status"], len(clips))


@app.post("/api/clip")
def start_clip(req: ClipReq):
    jid = uuid.uuid4().hex[:8]
    JOBS[jid] = {
        "status": "running", "stage": "Queued", "pct": 0, "eta": 0,
        "events": [], "clips": [], "total": req.clips, "rendered": 0,
        "t0": time.time(),
    }
    threading.Thread(target=_run_job, args=(jid, req), daemon=True).start()
    return {"id": jid}


@app.get("/api/info")
def video_info(url: str):
    """Fetch lightweight metadata for the preview card (title/thumb/duration)."""
    if not url.lower().startswith(("http://", "https://", "www.")):
        return {"title": os.path.basename(url), "duration": 0,
                "thumbnail": "", "uploader": "local file"}
    try:
        out = subprocess.run(
            [sys.executable, "-m", "yt_dlp", "--no-warnings", "--no-playlist",
             "--print", "%(title)s\n%(duration)s\n%(thumbnail)s\n%(uploader)s", url],
            capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW,
        )
        parts = (out.stdout.strip().splitlines() + ["", "0", "", ""])[:4]
        title, dur, thumb, up = parts
        dur = int(float(dur)) if dur.replace(".", "").isdigit() else 0
        return {"title": title, "duration": dur, "thumbnail": thumb, "uploader": up}
    except Exception as e:  # noqa: BLE001
        return {"title": "", "duration": 0, "thumbnail": "", "uploader": "", "error": str(e)}


def _busy_reason() -> str:
    """Why an update must wait (a recording or a job is running), else ''."""
    lv = LIVE
    if lv is not None and (lv.active or lv.processing):
        return UPD.BUSY_MSG
    if any(j.get("status") == "running" for j in list(JOBS.values()) + list(YT_JOBS.values()))             or any(b.get("status") == "running" for b in BATCHES.values()):
        return "Finish or stop the running jobs first"
    return ""


UPD.busy = _busy_reason


@app.get("/api/version")
def version(force: bool = False):
    try:
        info = UPD.check(force)
    except UPD.UpdateError as e:
        return {"current": VERSION, "latest": None, "update": False, "error": str(e), "installed": UPD.installed()}
    return {"current": VERSION, "latest": info["version"], "update": info["update"], "notes": info["notes"],
            "size": info["size"], "installed": UPD.installed(), "source_msg": None if UPD.installed() else UPD.SOURCE_MSG,
            "busy": _busy_reason() or None}


@app.post("/api/update/install")
def update_install():
    try:
        UPD.begin()
    except UPD.UpdateError as e:
        return _err(str(e), 409)
    return {"started": True}


@app.get("/api/update/progress")
def update_progress():
    return UPD.progress()


@app.get("/api/open-release")
def open_release():
    url = f"https://github.com/{REPO}/releases/latest"
    webbrowser.open(url)
    return {"opened": url}


@app.get("/api/clip/{job_id}/transcript")
def transcript(job_id: str, clip: str = ""):
    outdir = _safe_under(JOBS_DIR, job_id)
    tj = outdir / "transcript.json" if outdir else None
    if tj and tj.exists():
        d = json.loads(tj.read_text(encoding="utf-8"))
        return {"duration": d.get("duration", 0), "words": d.get("words", [])}
    sp = _span(outdir, _clip_entry(outdir, clip)[0]) if clip and outdir and outdir.is_dir() else None
    if sp:  # live clip: words of its kept source span
        return {"duration": sp[2], "words": sp[3]}
    return JSONResponse({"error": "no transcript for this job"}, status_code=404)


class JobReq(BaseModel):
    job_id: str


class HookReq(BaseModel):
    job_id: str
    start: float = 0.0
    end: float = 0.0


class FindReq(BaseModel):
    job_id: str
    query: str


def _load_words(job_id: str):
    outdir = _safe_under(JOBS_DIR, job_id)
    tj = outdir / "transcript.json" if outdir else None
    if tj and tj.exists():
        try:
            d = json.loads(tj.read_text(encoding="utf-8"))
            return d.get("words", []), float(d.get("duration", 0) or 0)
        except (ValueError, OSError):
            return None, 0
    return None, 0


@app.get("/api/clip/{job_id}/srt")
def clip_srt(job_id: str):
    from clipper.subtitles import to_srt
    words, _ = _load_words(job_id)
    if words is None:
        return JSONResponse({"error": "no transcript"}, status_code=404)
    return PlainTextResponse(to_srt(words), headers={
        "Content-Disposition": f'attachment; filename="{os.path.basename(job_id)}.srt"'})


@app.get("/api/clip/{job_id}/txt")
def clip_txt(job_id: str):
    from clipper.subtitles import to_txt
    words, _ = _load_words(job_id)
    if words is None:
        return JSONResponse({"error": "no transcript"}, status_code=404)
    return PlainTextResponse(to_txt(words), headers={
        "Content-Disposition": f'attachment; filename="{os.path.basename(job_id)}.txt"'})


@app.post("/api/summary")
def summary(req: JobReq):
    from clipper.subtitles import to_txt
    from clipper.pick import summarize
    words, _ = _load_words(req.job_id)
    if not words:
        return JSONResponse({"error": "no transcript"}, status_code=404)
    return {"summary": summarize("llama3.1:8b", to_txt(words))}


@app.post("/api/hook")
def hook(req: HookReq):
    from clipper.pick import title_for
    words, _ = _load_words(req.job_id)
    if words is None:
        return JSONResponse({"error": "no transcript"}, status_code=404)
    # overlap (not full-containment) so boundary words aren't dropped
    snippet = " ".join(
        w["word"] for w in words if w["start"] < req.end and w["end"] > req.start)
    return {"title": title_for("llama3.1:8b", snippet, seed=int(req.start))}


@app.post("/api/find")
def find(req: FindReq):
    from clipper.subtitles import _group
    words, _ = _load_words(req.job_id)
    if not words:
        return JSONResponse({"error": "no transcript"}, status_code=404)
    q = req.query.lower().strip()
    if not q:
        return {"results": []}
    res = []
    for grp in _group(words, max_words=14):
        text = " ".join(w["word"] for w in grp)
        if q in text.lower():
            res.append({"start": grp[0]["start"], "end": grp[-1]["end"], "text": text})
    return {"results": res[:40]}


def _job_context(job_id: str):
    """(outdir, words, duration, source, meta, error_response) for a project that can re-render."""
    outdir = _safe_under(JOBS_DIR, job_id)
    if not outdir or not outdir.is_dir():
        return None, None, 0, "", {}, JSONResponse({"error": "job not found"}, status_code=404)
    tj, sf = outdir / "transcript.json", outdir / "source.txt"
    if not tj.exists() or not sf.exists():
        return None, None, 0, "", {}, JSONResponse(
            {"error": "this job predates the editor — re-make it"}, status_code=400)
    data = json.loads(tj.read_text(encoding="utf-8"))
    source = sf.read_text(encoding="utf-8").strip()
    if not os.path.isfile(source):
        return None, None, 0, "", {}, JSONResponse({"error": "source video no longer available"}, status_code=400)
    try:
        meta = json.loads((outdir / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    return outdir, data.get("words", []), float(data.get("duration", 0) or 0), source, meta, None


def _span(outdir, entry):
    """(path, t0, t1, words) of a live clip's kept source span, or None. Times are the clip's own time base."""
    sp = (entry or {}).get("span") or {}
    f = _safe_under(outdir, sp.get("file", "")) if outdir and sp.get("file") else None
    if not f or not f.is_file():
        return None
    w = _safe_under(outdir, sp.get("words", ""))
    try:
        words = json.loads(w.read_text(encoding="utf-8")) if w and w.is_file() else []
        return str(f), float(sp["t0"]), float(sp["t1"]), words
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _next_index(clips) -> int:
    nums = [int(m.group(1)) for c in clips if (m := re.match(r"(\d+)_", c.get("file", "")))]
    return max(nums + [len(clips)]) + 1


def _finish_version(outdir, job_id, meta, clips, entry):
    """Optional Shorts packaging, persist clips.json, return the decorated entry."""
    prof = SRC.get_profile(SOURCES_DIR, meta.get("source_slug", ""))
    if prof:
        try:
            entry.update(SRC.package_clip(SOURCES_DIR, prof, job_id, str(outdir), entry,
                                          meta.get("source", "")))
        except Exception as e:  # noqa: BLE001
            print(f"[package] failed: {e}", flush=True)
    clips.append(entry)
    (outdir / "clips.json").write_text(json.dumps(clips, indent=2), encoding="utf-8")
    if job_id in JOBS:
        JOBS[job_id]["clips"] = clips
    return _decorate(entry)


def _render_version(outdir, job_id, meta, source, words, clip, opts, caption_style, title_on, nvenc,
                    cuts=(), parent=None, version=1, shift=0.0, edits=()):
    """Render `clip` as a NEW clip entry (originals are never overwritten). `shift` = where `source`
    starts in the clip's time base (live span files); the saved entry keeps the original times."""
    from clipper.render import render_all, apply_extras
    orig, saved_edits = clip, list(edits)
    if shift:
        sh = lambda a, b: (a - shift, b - shift)  # noqa: E731
        clip = {**clip, "start": clip["start"] - shift, "end": clip["end"] - shift}
        for k in ("stats", "bridges"):
            if clip.get(k):
                clip[k] = [{**c, "start": c["start"] - shift, "end": c.get("end", c["start"]) - shift} for c in clip[k]]
        words = [{**w, "start": w["start"] - shift, "end": w["end"] - shift} for w in words]
        cuts = [sh(a, b) for a, b in cuts]
        edits = [{**e, "t": e["t"] - shift} for e in edits if e["t"] >= shift]
    cj = outdir / "clips.json"
    clips = json.loads(cj.read_text(encoding="utf-8")) if cj.exists() else []
    index = _next_index(clips)
    try:
        with RUN_LOCK:
            res = render_all(
                source, words, clip, str(outdir), index, nvenc=nvenc, title=title_on,
                caption_style=caption_style, aspects=opts["aspects"], reframe=opts["reframe"],
                cam_box=opts["cam_box"], game_box=opts["game_box"], crop_path=opts["crop_path"], style=opts["style"],
                brand=BRAND.load(str(SETTINGS_DIR))["brand"], brand_dir=str(SETTINGS_DIR),
                silence_ms=opts["silence_ms"], remove_fillers=opts["remove_fillers"], cuts=cuts,
                suffix=f"_v{version}" if version > 1 else "", edits=edits,
                spec_extra={k: orig[k] for k in ("stats", "verdict", "bridges", "voice_intro") if k in orig})  # save source-time cards
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"render failed: {e}"}, status_code=500)
    entry = {**orig, "file": res["file"], "files": res["files"], "srt": res["srt"], "base": res["base"],
             "duration": round(res["duration"], 2), "reframe_used": res["reframe_used"],
             "caption_style": caption_style, "version": version, "edits": saved_edits}
    apply_extras(entry, {**res, "start": res["start"] + shift})  # weak-opening flag / burned subs / chat box
    if parent:
        entry["parent"] = parent
    return _finish_version(outdir, job_id, meta, clips, entry)


@app.post("/api/edit")
def edit_clip(req: EditReq):
    """Legacy trim editor: re-render a range with new caption style/title as a new clip."""
    outdir, words, dur, source, meta, err = _job_context(req.job_id)
    if err:
        return err
    start, end = max(0.0, float(req.start)), float(req.end)
    if dur:
        end = min(end, dur)
    if end - start < 1.0:
        return JSONResponse({"error": "clip is too short"}, status_code=400)
    clip = {"start": start, "end": end, "title": req.title or "Edited clip",
            "reason": "edited", "source": "edited", **SCORING.flat_scores(0, "edited")}
    prof = SRC.get_profile(SOURCES_DIR, meta.get("source_slug", ""))
    if prof:
        SRC.cap_clips([clip], prof["max_s"])
    opts = _render_opts(req)
    return _render_version(outdir, req.job_id, meta, source, words, clip, opts,
                           req.caption_style, bool(req.title), req.nvenc)


# ---------------- per-clip editor ----------------

class ClipEditReq(BaseModel):
    start: float | None = None
    end: float | None = None
    title: str | None = None  # hook text; "" removes the hook overlay
    word_edits: list[dict] | None = None  # [{"start": <src sec>, "word": "text"}]  ("" hides that word)
    remove_words: list[float] | None = None  # word start times to cut out of audio+video
    remove_ranges: list[list[float]] | None = None  # [[src_start, src_end], ...] to cut
    reset_cuts: bool = False
    caption_style: str | None = None
    aspects: list[str] | None = None
    reframe: str | None = None
    cam_box: dict | None = None
    game_box: dict | None = None
    crop_path: list[dict] | None = None  # manual reframe keyframes [{t,x,y,zoom}]
    edits: list[dict] | None = None  # zoom/sfx [{id,type,t(source s),dur,params}]; [] clears
    show_stats: bool | None = None    # money stat pop-ups
    show_verdict: bool | None = None  # "our verdict" end card
    show_voice: bool | None = None    # spoken intro + verdict
    style: dict | None = None
    silence_ms: int | None = None
    remove_fillers: bool | None = None
    nvenc: bool = True


def _clip_entry(outdir: Path, fname: str):
    clips = PRJ.load_clips(str(outdir))
    i = PRJ.find_clip(clips, fname)
    return (clips[i] if i >= 0 else None), clips


def _load_spec(outdir: Path, entry: dict) -> dict:
    base = entry.get("base") or os.path.splitext(entry.get("file", ""))[0]
    f = _safe_under(outdir, base + ".edit.json")
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f and f.is_file() else {}
    except (OSError, ValueError):
        return {}


@app.get("/api/sfx")
def sfx_list():
    return SFX.list_sounds()


@app.get("/api/sfx/{sid}.wav")
def sfx_file(sid: str):
    p = SFX.path_for(sid) if sid in SFX.SOUNDS else None
    if not p:
        return JSONResponse({"error": "unknown sound"}, status_code=404)
    return FileResponse(p, media_type="audio/wav")


@app.get("/api/clips/{job_id}/{fname}")
def clip_detail(job_id: str, fname: str):
    """One clip with its edit spec: words (for the transcript editor), cuts, style, boxes."""
    outdir = _safe_under(JOBS_DIR, job_id)
    if not outdir or not outdir.is_dir():
        return JSONResponse({"error": "job not found"}, status_code=404)
    entry, _ = _clip_entry(outdir, fname)
    if not entry:
        return JSONResponse({"error": "clip not found"}, status_code=404)
    return {**_decorate(dict(entry)), "spec": _load_spec(outdir, entry)}


@app.post("/api/clips/{job_id}/{fname}/edit")
def clip_edit(job_id: str, fname: str, req: ClipEditReq):
    """Re-render a clip as a NEW version (the original stays). Supports trim, caption word
    corrections, transcript cuts (remove words/ranges), template/aspect/reframe/style/brand
    changes and hook text."""
    outdir, tw, dur, source, meta, err = _job_context(job_id)
    shift = 0.0
    if err:  # live clips have no job transcript/source; use the clip's kept source span instead
        od = _safe_under(JOBS_DIR, job_id)
        sp = _span(od, _clip_entry(od, fname)[0]) if od and od.is_dir() else None
        if not sp:
            return err
        outdir, (source, shift, dur, tw) = od, sp
        try:
            meta = json.loads((od / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
    entry, _ = _clip_entry(outdir, fname)
    if not entry:
        return JSONResponse({"error": "clip not found"}, status_code=404)
    spec = _load_spec(outdir, entry)
    start = max(shift, float(req.start if req.start is not None else spec.get("start", entry["start"])))
    end = float(req.end if req.end is not None else spec.get("end", entry["end"]))
    if dur:
        end = min(end, dur)
    if end - start < 1.0:
        return JSONResponse({"error": "clip is too short"}, status_code=400)
    if end - start > 600:
        return JSONResponse({"error": "clip is too long (max 600 s)"}, status_code=400)
    prof = SRC.get_profile(SOURCES_DIR, meta.get("source_slug", ""))
    if prof and end - start > prof["max_s"]:
        end = start + prof["max_s"]

    # words: transcript, overlaid with this clip's earlier corrections and hidden words
    prev = {round(w["start"], 2): w for w in spec.get("words", [])}
    words = [dict(prev.get(round(w["start"], 2), w)) for w in tw]
    if prev:
        lo, hi = min(prev), max(prev)
        words = [w for w in words if not (lo <= round(w["start"], 2) <= hi and round(w["start"], 2) not in prev)]
    for ed in req.word_edits or []:
        try:
            t, txt = float(ed["start"]), " ".join(str(ed.get("word", "")).split())[:40]
        except (KeyError, TypeError, ValueError):
            continue
        near = min(words, key=lambda w: abs(w["start"] - t), default=None)
        if near and abs(near["start"] - t) <= 0.05:
            if txt:
                near["word"] = txt
            else:
                words.remove(near)
    cuts = [] if req.reset_cuts else [tuple(c) for c in spec.get("cuts", [])]
    for t in req.remove_words or []:
        try:
            near = min(words, key=lambda w: abs(w["start"] - float(t)), default=None)
            if near and abs(near["start"] - float(t)) <= 0.05:
                cuts.append((near["start"], near["end"]))
        except (TypeError, ValueError):
            continue
    for r in req.remove_ranges or []:
        try:
            a, b = float(r[0]), float(r[1])
        except (TypeError, ValueError, IndexError):
            continue
        if b > a:
            cuts.append((a, b))
    cuts = CUTS.merge_ranges(cuts)

    dflt = BRAND.load(str(SETTINGS_DIR))["defaults"]
    opts = _clean_opts(
        req.aspects or spec.get("aspects"), req.reframe or spec.get("reframe"),
        req.cam_box if req.cam_box is not None else spec.get("cam_box"),
        req.game_box if req.game_box is not None else spec.get("game_box"),
        req.style if req.style is not None else spec.get("style"),
        req.silence_ms if req.silence_ms is not None else spec.get("silence_ms", 0),
        req.remove_fillers if req.remove_fillers is not None else spec.get("remove_fillers", False),
        dflt, crop_path=req.crop_path if req.crop_path is not None else spec.get("crop_path"), dur=end - start)
    if req.title is not None:
        title_on, title = bool(req.title.strip()), req.title.strip()[:80]
    else:
        title_on, title = bool(spec.get("show_title", True)), entry.get("title", "")
    clip = {k: v for k, v in entry.items()
            if k in ("score", "hook", "flow", "value", "trend", "score_reason", "scores_estimated", "source",
                     "span", "session", "chunk", "storyline", "storyline_of", "weak_open")}
    clip.update({"start": start, "end": end, "title": title or entry.get("title", "clip"),
                 "reason": "edited from " + entry["file"]})
    same_range = abs(start - float(spec.get("start", start))) < 0.05 and abs(end - float(spec.get("end", end))) < 0.05
    for k in ("stats", "verdict", "bridges", "voice_intro"):  # source-time commentary cards from the last version
        if k in spec and (same_range or k == "bridges"):  # a new trim gets fresh stats + verdict
            clip[k] = spec[k]
    clip["show_stats"] = req.show_stats if req.show_stats is not None else spec.get("show_stats", True)
    clip["show_verdict"] = req.show_verdict if req.show_verdict is not None else spec.get("show_verdict", True)
    clip["show_voice"] = req.show_voice if req.show_voice is not None else spec.get("show_voice", True)
    want_voice = clip["show_voice"] and "voice_intro" not in clip and VO.available()
    if (clip["show_stats"] and "stats" not in clip) or (clip["show_verdict"] and "verdict" not in clip) or want_voice:
        try:
            OV.enrich(clip, words, "llama3.1:8b", stats=clip["show_stats"], verdict=clip["show_verdict"], voice=want_voice)
        except Exception:  # noqa: BLE001 - cards are optional
            pass
    cards = {k: clip[k] for k in ("stats", "verdict", "bridges", "voice_intro") if k in clip}
    ver = int(entry.get("version", 1)) + 1
    edits = EDITS.clean_edits(req.edits if req.edits is not None else spec.get("edits"))
    out = _render_version(outdir, job_id, meta, source, words, clip, opts,
                          req.caption_style or spec.get("caption_style", "karaoke"), title_on,
                          req.nvenc, cuts=cuts, parent=entry.get("base"), version=ver, shift=shift, edits=edits)
    if isinstance(out, dict):  # remember corrected words so the next edit keeps them
        sp = _load_spec(outdir, out)
        sp["edits"] = edits  # source-time, not shifted
        sp.update(cards)     # same for the commentary cards
        sp["words"] = [w for w in words if w["end"] > start and w["start"] < end]
        (outdir / (out["base"] + ".edit.json")).write_text(json.dumps(sp), encoding="utf-8")
    return out


def _storyline_context(job_id: str, fname: str):
    """(outdir, entry, words, source, shift, meta) to build a storyline from, or a JSONResponse error.
    Normal projects use the full transcript; live-session clips only have their kept source span
    (clip +/- 20 s), so the story is built from what is inside it."""
    outdir, tw, dur, source, meta, err = _job_context(job_id)
    if not err:
        entry, _ = _clip_entry(outdir, fname)
        return (outdir, entry, tw, source, 0.0, meta) if entry else JSONResponse({"error": "clip not found"}, status_code=404)
    od = _safe_under(JOBS_DIR, job_id)
    entry = _clip_entry(od, fname)[0] if od and od.is_dir() else None
    sp = _span(od, entry) if entry else None
    if not sp:
        if od and (od / "meta.json").exists() and '"live"' in (od / "meta.json").read_text(encoding="utf-8"):
            return JSONResponse({"error": "This live clip has no saved footage to build a storyline from."}, status_code=400)
        return err
    try:
        meta = json.loads((od / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    return od, entry, sp[3], sp[0], sp[1], meta


def build_storyline(job_id: str, fname: str):
    """New clip that tells a 3-beat story (setup, twist, payoff) from moments around this clip, joined
    by narrator bridge captions. Shared by the editor button and the live-session auto-storylines.
    Returns the new decorated clip entry, or a JSONResponse error."""
    ctx = _storyline_context(job_id, fname)
    if isinstance(ctx, JSONResponse):
        return ctx
    outdir, entry, tw, source, shift, meta = ctx
    story = OV.pick_story("llama3.1:8b", tw, float(entry["start"]), float(entry["end"]))
    if not story:
        return JSONResponse({"error": "Couldn't build a storyline around this clip. Try another clip."}, status_code=422)
    segs = story["segments"]
    start, end = segs[0][0], segs[-1][1]
    gaps = [(segs[i][1], segs[i + 1][0]) for i in range(len(segs) - 1) if segs[i + 1][0] - segs[i][1] > 0.05]
    clip = {k: v for k, v in entry.items() if k in ("score", "hook", "flow", "value", "trend", "score_reason",
                                                    "scores_estimated", "source", "span", "session", "chunk")}
    clip.update({"start": start, "end": end, "title": story["title"], "reason": "storyline from " + entry["file"],
                 "storyline": True, "storyline_of": entry["file"],  # autopost: this replaces the plain clip
                 "bridges": [{"start": segs[i + 1][0], "end": segs[i + 1][0] + 0.1, "text": t}
                             for i, t in enumerate(story["bridges"]) if t and i + 1 < len(segs)]})
    clip["show_voice"] = _voice_on(None, meta.get("source_slug"))
    try:
        OV.enrich(clip, tw, "llama3.1:8b", voice=clip["show_voice"] and VO.available())  # stat cards inside a gap are dropped at render
    except Exception:  # noqa: BLE001
        pass
    spec = _load_spec(outdir, entry)
    dflt = BRAND.load(str(SETTINGS_DIR))["defaults"]
    rf = spec.get("reframe") if spec.get("reframe") != LAY.MANUAL else "auto"  # hand keyframes don't fit new beats
    opts = _clean_opts(spec.get("aspects"), rf, spec.get("cam_box"), spec.get("game_box"),
                       spec.get("style"), spec.get("silence_ms", 0), spec.get("remove_fillers", False), dflt,
                       crop_path=None, dur=end - start)
    return _render_version(outdir, job_id, meta, source, tw, clip, opts, spec.get("caption_style", "karaoke"),
                           True, False, cuts=gaps, shift=shift)


@app.post("/api/clips/{job_id}/{fname}/storyline")
def clip_storyline(job_id: str, fname: str):
    return build_storyline(job_id, fname)


class FindReq(BaseModel):
    query: str


def _run_find(pid: str, query: str, outdir, words, dur, source, meta, find=None):
    """Background job: ask the LLM for moments matching `query`, render each as a new clip. Progress rides
    the project's job record, so the project page's normal progress card shows it."""
    job = JOBS[pid]

    def ev(stage, pct, status="running"):
        job.update(stage=stage, pct=pct, status=status)
        job["events"].append({"stage": stage, "pct": pct, "eta": 0, "status": status})
    status = "done"
    try:
        ev("Searching the transcript", 5)
        found = (find or PK.find_moments)(words, dur, query, os.environ.get("CLIPPER_LLM_MODEL", "llama3.1:8b"),
                                          progress=lambda d, t: ev(f"Searching the transcript ({d}/{t})", 5 + int(40 * d / t)))
        prof = SRC.get_profile(SOURCES_DIR, meta.get("source_slug", ""))
        dflt = BRAND.load(str(SETTINGS_DIR))["defaults"]
        done = 0
        for i, m in enumerate(found):
            ev(f"Rendering clip {i + 1} of {len(found)}", 45 + int(50 * i / len(found)))
            clip = {**m, "reason": m["reason"] or query[:200], "source": "search",
                    **SCORING.flat_scores(70, "found by your search")}
            if prof:
                SRC.cap_clips([clip], prof["max_s"])
            opts = _clean_opts(None, None, None, None, None, None, None, dflt, dur=clip["end"] - clip["start"])
            out = _render_version(outdir, pid, meta, source, words, clip, opts, dflt.get("caption_style", "karaoke"),
                                  True, True)
            done += isinstance(out, dict)
        ev(f"Found {done} moment{'s' if done != 1 else ''}" if found else "No moments matched", 100, "done")
    except Exception as e:  # noqa: BLE001
        print(f"[find] failed: {e}", flush=True)
        ev(f"Search failed: {e}"[:160], 100, "failed")


@app.post("/api/projects/{pid}/find")
def project_find(pid: str, req: FindReq):
    """"Find every moment where ...": LLM search of the saved transcript, matches render as new clips."""
    query = " ".join(req.query.split())[:300]
    if len(query) < 3:
        return JSONResponse({"error": "describe the moments you want"}, status_code=400)
    outdir, words, dur, source, meta, err = _job_context(pid)
    if err:
        return err
    if (JOBS.get(pid) or {}).get("status") == "running":
        return JSONResponse({"error": "this project is busy, wait for it to finish"}, status_code=409)
    dur = dur or (words[-1]["end"] if words else 0)
    JOBS[pid] = {"status": "running", "stage": "Queued", "pct": 0, "eta": 0, "events": [],
                 "clips": PRJ.load_clips(str(outdir)), "t0": time.time()}
    threading.Thread(target=_run_find, args=(pid, query, outdir, words, dur, source, meta), daemon=True).start()
    return {"id": pid}


def live_storylines(project_id: str, n: int | None = None, build=None):
    """After a live session: build storyline versions of its top-N clips (score order). `build` is
    injectable for tests. Returns the new clip files. CLIPPER_LIVE_STORYLINES=0 turns it off."""
    n = int(os.environ.get("CLIPPER_LIVE_STORYLINES", "3")) if n is None else n
    pdir = JOBS_DIR / project_id
    done = []
    for e in LW.top_for_storyline(PRJ.load_clips(str(pdir)), n):
        try:
            out = (build or build_storyline)(project_id, e["file"])
        except Exception as ex:  # noqa: BLE001 - one bad clip must not stop the rest
            print(f"[live] storyline failed for {e['file']}: {ex}", flush=True)
            continue
        if isinstance(out, dict):
            done.append(out.get("file"))
    return done


class AiEditReq(BaseModel):
    density: str = "normal"  # light | normal | heavy


@app.post("/api/clips/{job_id}/{fname}/ai-edit")
def clip_ai_edit(job_id: str, fname: str, req: AiEditReq | None = None):
    """Proposed zoom/sfx edits for a clip (source-time, like clip_edit stores them). Renders and saves nothing."""
    outdir, tw, dur, source, meta, err = _job_context(job_id)
    shift = 0.0
    if err:  # live clip: same span fallback as clip_edit
        od = _safe_under(JOBS_DIR, job_id)
        sp = _span(od, _clip_entry(od, fname)[0]) if od and od.is_dir() else None
        if not sp:
            return err
        outdir, (source, shift, dur, tw) = od, sp
        try:
            meta = json.loads((od / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
    entry, _ = _clip_entry(outdir, fname)
    if not entry:
        return JSONResponse({"error": "clip not found"}, status_code=404)
    spec = _load_spec(outdir, entry)
    start = max(shift, float(spec.get("start", entry["start"])))
    end = min(float(spec.get("end", entry["end"])), dur) if dur else float(spec.get("end", entry["end"]))
    if end - start < 1.0:
        return JSONResponse({"error": "clip is too short"}, status_code=400)
    from clipper.pick import build_context
    ctx = build_context(creator=meta.get("uploader", ""), title=meta.get("title", ""), title_label="Video title")
    audio = AUTO.load_audio(source, start - shift, end - start)
    peaks = AUTO.rms_peaks(audio, 16000, start) if audio is not None else []
    return AUTO.propose(spec.get("words") or tw, start, end, spec.get("cuts", []),
                        (req.density if req else "normal"), peaks, ctx)


def _clip_source(outdir: Path, entry: dict, spec: dict):
    """(path, offset_s, note): the raw footage a clip was cut from and where the clip starts in it.
    URL/file jobs keep the downloaded file path in source.txt; live clips come from the session's
    recorded chunk (only present when 'keep raw' is on)."""
    start = float(spec.get("start", entry.get("start", 0)))
    sp = _span(outdir, entry)
    if sp:
        return sp[0], max(0.0, start - sp[1]), ""
    sf = outdir / "source.txt"
    if sf.is_file():
        src = sf.read_text(encoding="utf-8").strip()
        if os.path.isfile(src):
            return src, start, ""
        return None, 0, "The source video was moved or deleted."
    sid, chunk = entry.get("session"), entry.get("chunk")
    if sid and chunk and entry.get("abs_start") is not None:
        sdir = _safe_under(TWITCH_DIR / "sessions", sid)
        raw = sdir / "raw" / os.path.basename(chunk) if sdir else None
        try:
            ses = json.loads((sdir / "session.json").read_text(encoding="utf-8"))
            c = next(c for c in ses["chunks"] if c["name"] == chunk)
            off = float(entry["abs_start"]) - (float(c["epoch"]) - float(ses["t0"])) + (start - float(entry["start"]))
        except (OSError, ValueError, KeyError, StopIteration, TypeError):
            return None, 0, "The live recording for this clip is not available."
        if raw and raw.is_file():
            return str(raw), max(0.0, off), ""
        return None, 0, "This clip was made before live clips kept their source footage, so it cannot be reframed."
    return None, 0, "No source footage is stored for this clip."


@app.get("/api/clips/{job_id}/{fname}/source")
def clip_source(job_id: str, fname: str, pad: float = 20.0):
    """A small browser-playable proxy of the clip's SOURCE footage (clip span +/- pad seconds)
    for the editor's live preview. Cached next to the clip; never touches the original."""
    outdir = _safe_under(JOBS_DIR, job_id)
    if not outdir or not outdir.is_dir():
        return JSONResponse({"error": "job not found"}, status_code=404)
    entry, _ = _clip_entry(outdir, fname)
    if not entry:
        return JSONResponse({"error": "clip not found"}, status_code=404)
    spec = _load_spec(outdir, entry)
    src, off, note = _clip_source(outdir, entry, spec)
    if not src:
        return {"available": False, "note": note}
    dur = float(spec.get("end", entry.get("end", 0))) - float(spec.get("start", entry.get("start", 0)))
    pad = max(0.0, min(30.0, pad))
    p0 = max(0.0, off - pad)
    name = f"{entry.get('base') or os.path.splitext(entry['file'])[0]}.src.mp4"
    out = outdir / name
    key = f"{os.path.getmtime(src):.0f}:{os.path.getsize(src)}:{p0:.2f}:{dur + 2 * pad:.2f}"
    kf = outdir / (name + ".key")
    if not (out.is_file() and kf.is_file() and kf.read_text() == key):
        tmp = outdir / ("tmp_" + name)
        try:
            ok = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{p0:.3f}", "-t", f"{dur + 2 * pad:.3f}", "-i", src,
                                 "-vf", "scale=-2:480", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28", "-g", "15",
                                 "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(tmp)],
                                capture_output=True, text=True, creationflags=NO_WINDOW).returncode == 0
        except OSError:  # ffmpeg missing
            ok = False
        if not ok:
            return {"available": False, "note": "The source footage could not be read."}
        os.replace(tmp, out)
        kf.write_text(key)
    return {"available": True, "url": f"/clips/{job_id}/{name}", "t0": off - p0, "dur": dur}


@app.delete("/api/clips/{job_id}/{fname}")
def clip_delete(job_id: str, fname: str):
    """Delete one clip version (all aspects, srt, poster). Other versions are untouched."""
    outdir = _safe_under(JOBS_DIR, job_id)
    if not outdir or not outdir.is_dir():
        return JSONResponse({"error": "job not found"}, status_code=404)
    entry, err = PRJ.delete_clip(str(outdir.resolve()), fname)
    if err:
        return JSONResponse({"error": err}, status_code=404)
    if job_id in JOBS:
        JOBS[job_id]["clips"] = PRJ.load_clips(str(outdir))
    return {"deleted": entry["file"]}


@app.get("/api/clips/{job_id}/{fname}/export")
def clip_export(job_id: str, fname: str):
    """Download URLs for one clip: every aspect mp4, .srt and .youtube.txt (created if absent)."""
    outdir = _safe_under(JOBS_DIR, job_id)
    if not outdir or not outdir.is_dir():
        return JSONResponse({"error": "job not found"}, status_code=404)
    entry, _ = _clip_entry(outdir, fname)
    if not entry:
        return JSONResponse({"error": "clip not found"}, status_code=404)
    base = entry.get("base") or os.path.splitext(entry["file"])[0]
    yt = outdir / (base + ".youtube.txt")
    if not yt.exists():
        yt.write_text(PRJ.default_youtube_txt(entry), encoding="utf-8")

    def url(n):
        return f"/clips/{job_id}/{n}"

    files = entry.get("files") or {"9:16": entry["file"]}
    srt = entry.get("srt") or base + ".srt"
    return {"mp4": {a: url(f) for a, f in files.items()},
            "srt": url(srt) if (outdir / srt).exists() else None, "youtube_txt": url(yt.name)}


# ---------------- projects ----------------

@app.get("/api/projects")
def projects_list():
    items = PRJ.list_projects(str(JOBS_DIR))
    now = time.time()
    for it in items:
        it["status"] = _live_status(it)
        it["deletes_in_days"] = RET.days_left(it.get("done_at"), now) if it["status"] == "done" else None
    return items


def _live_status(s):
    """meta.json says "running" forever if the app closed mid-job: no live job = "stopped"."""
    j = JOBS.get(s["id"])
    if j and j["status"] == "running":
        return "running"
    if s.get("status") == "running" and s.get("mode") != "live":
        return "stopped"
    return s.get("status")


@app.get("/api/projects/{pid}")
def projects_get(pid: str):
    s = PRJ.summary(str(JOBS_DIR), pid)
    if not s:
        return JSONResponse({"error": "project not found"}, status_code=404)
    clips = PRJ.load_clips(str(JOBS_DIR / pid))
    return {**s, "status": _live_status(s), "clips": [_decorate(c) for c in clips]}


@app.put("/api/projects/{pid}")
def projects_rename(pid: str, body: dict):
    s, err = PRJ.rename(str(JOBS_DIR), pid, body.get("title"))
    if err:
        return JSONResponse({"error": err}, status_code=404 if err == "project not found" else 400)
    return s


@app.delete("/api/projects/{pid}")
def projects_delete(pid: str, confirm: bool = False):
    """Deletes the project's own folder (clips, transcript, meta). NEVER the source video.
    Requires ?confirm=true."""
    j = JOBS.get(pid)
    ok, err, code = PRJ.delete_project(str(JOBS_DIR), pid, confirm,
                                       running=bool(j and j["status"] == "running"))
    if not ok:
        return JSONResponse({"error": err}, status_code=code)
    JOBS.pop(pid, None)
    return {"deleted": pid}


@app.get("/api/projects/{pid}/export.zip")
def projects_zip(pid: str):
    """Export all: every clip's mp4(s) + .srt + .youtube.txt in one zip."""
    import tempfile
    from starlette.background import BackgroundTask
    pdir = PRJ.project_dir(str(JOBS_DIR), pid)
    if not pdir:
        return JSONResponse({"error": "project not found"}, status_code=404)
    fd, tmp = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    if PRJ.build_zip(pdir, tmp) == 0:
        os.remove(tmp)
        return JSONResponse({"error": "no clips to export"}, status_code=404)
    return FileResponse(tmp, media_type="application/zip", filename=f"{pid}.zip",
                        background=BackgroundTask(os.remove, tmp))


# ---------------- settings / brand kit ----------------

@app.get("/api/options")
def options():
    return {"caption_templates": list(TEMPLATE_NAMES),
            "caption_template_info": {k: {"mode": v["mode"], "font": v["font"]} for k, v in CAPTION_PRESETS.items()},
            "aspects": {k: {"width": w, "height": h} for k, (w, h) in LAY.ASPECTS.items()},
            "reframes": list(LAY.REFRAMES), "positions": list(LAY.POSITIONS),
            "logo_positions": list(BRAND.LOGO_POS), "voice_available": VO.available()}


@app.get("/api/settings")
def settings_get():
    return BRAND.load(str(SETTINGS_DIR))


@app.put("/api/settings")
def settings_put(body: dict):
    s, errs = BRAND.save(str(SETTINGS_DIR), body)
    return s if s else _err(errs)


@app.get("/api/brand/logo")
def brand_logo():
    """The saved brand-kit logo (for the Settings preview). Only ever a file inside the settings dir."""
    name = BRAND.load(str(SETTINGS_DIR))["brand"].get("logo", "")
    f = _safe_under(SETTINGS_DIR, name) if name else None
    if not f or not f.is_file():
        return JSONResponse({"error": "no logo saved"}, status_code=404)
    return FileResponse(str(f))


@app.get("/api/library")
def library():
    """List past jobs (persisted on disk) newest first, for the Library view."""
    items = []
    base = JOBS_DIR.resolve()
    for meta in base.glob("*/meta.json"):
        try:
            items.append(json.loads(meta.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            continue
    items.sort(key=lambda m: m.get("created", 0), reverse=True)
    return items


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    job = JOBS.get(job_id)
    if job:
        return {"status": job["status"], "stage": job["stage"], "pct": job["pct"],
                "eta": job.get("eta", 0), "clips": job["clips"]}
    # disk fallback: a finished job from a previous session (Library browse)
    outdir = _safe_under(JOBS_DIR, job_id)
    cj = outdir / "clips.json" if outdir else None
    if cj and cj.exists():
        clips = json.loads(cj.read_text(encoding="utf-8"))
        for c in clips:
            _decorate(c)
        return {"status": "done", "stage": "Done", "pct": 100, "eta": 0, "clips": clips}
    return JSONResponse({"error": "not found"}, status_code=404)


@app.get("/api/events/{job_id}")
async def job_events(job_id: str):
    async def gen():
        last = 0
        while True:
            job = JOBS.get(job_id)
            if not job:
                break
            evs = job["events"]
            while last < len(evs):
                yield f"data: {json.dumps(evs[last])}\n\n"
                last += 1
            if job["status"] in ("done", "failed"):
                break
            await asyncio.sleep(0.3)
    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/clips/{job_id}/{fname}")
def clip_file(job_id: str, fname: str):
    f = _safe_under(JOBS_DIR, job_id, fname)
    if not f or not f.is_file():
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(str(f))


# ---------------- YouTube Shorts: sources / batch queue / tracker ----------------

def _err(errors, code=400):
    return JSONResponse({"errors": errors if isinstance(errors, list) else [errors]}, status_code=code)


@app.get("/api/sources")
def sources_list():
    return SRC.list_profiles(SOURCES_DIR)


@app.post("/api/sources")
def sources_create(body: dict):
    prof, errs = SRC.create_profile(SOURCES_DIR, body)
    if prof:
        _watch_kick(prof["slug"], False, prof)
    return prof if prof else _err(errs)


@app.put("/api/sources/{slug}")
def sources_update(slug: str, body: dict):
    was_on = bool((SRC.get_profile(SOURCES_DIR, slug) or {}).get("watch"))
    prof, errs = SRC.update_profile(SOURCES_DIR, slug, body)
    if prof:
        _watch_kick(slug, was_on, prof)
        return prof
    return _err(errs, 404 if errs == ["source not found"] else 400)


@app.delete("/api/sources/{slug}")
def sources_delete(slug: str):
    # removes the profile only; produced clips, upload sheet and tracker rows stay
    return {"deleted": True} if SRC.delete_profile(SOURCES_DIR, slug) else _err("source not found", 404)


@app.put("/api/sources/{slug}/time")
def sources_time(slug: str, body: dict):
    prof = SRC.get_profile(SOURCES_DIR, slug)
    if not prof:
        return _err("source not found", 404)
    prof["time_spent_min"] = body.get("minutes")
    clean, errs = SRC.validate_profile(prof)
    if errs:
        return _err(errs)
    return SRC.save_profile(SOURCES_DIR, slug, clean)


@app.get("/api/sources/{slug}/jobs")
def sources_jobs(slug: str):
    items = []
    if SRC.valid_slug(slug):
        for meta in JOBS_DIR.resolve().glob("*/meta.json"):
            try:
                m = json.loads(meta.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if m.get("source_slug") == slug:
                items.append(m)
    items.sort(key=lambda m: m.get("created", 0), reverse=True)
    return items


def _run_batch(batch_id: str, prof: dict):
    b = BATCHES[batch_id]
    for item in b["items"]:
        item["status"] = "running"
        jid = uuid.uuid4().hex[:8]
        item["job_id"] = jid
        JOBS[jid] = {
            "status": "running", "stage": "Queued", "pct": 0, "eta": 0,
            "events": [], "clips": [], "total": 0, "rendered": 0, "t0": time.time(),
        }
        req = ClipReq(
            source=item["url"], clips=0, min_score=prof["min_score"],
            min_s=prof["min_s"], max_s=prof["max_s"], hard_cap=prof["max_s"],
            caption_style=prof["caption_style"], prompt=prof["prompt"] or None,
            reframe=prof.get("reframe"), cam_box=prof.get("cam_box"),
            vid_title=item["url"], source_slug=prof["slug"],
            llm_model=os.environ.get("CLIPPER_LLM_MODEL", "llama3.1:8b"),
        )
        try:
            _run_job(jid, req)  # blocks; takes RUN_LOCK, so one GPU job at a time
            j = JOBS[jid]
            item["clips"] = len(j["clips"])
            item["status"] = "done" if j["status"] == "done" else "failed"
            if item["status"] == "failed":
                item["error"] = "no clips produced (download or pipeline failed)"
        except Exception as e:  # noqa: BLE001 - skip failed item, keep going
            item["status"], item["error"] = "failed", str(e)[:200]
    b["status"] = "done"


@app.post("/api/sources/{slug}/run")
def sources_run(slug: str):
    prof = SRC.get_profile(SOURCES_DIR, slug)
    if not prof:
        return _err("source not found", 404)
    if not prof["links"]:
        return _err("this source has no video links yet")
    return {"id": _start_batch(prof, prof["links"])}


def _start_batch(prof: dict, urls: list) -> str:
    bid = uuid.uuid4().hex[:8]
    BATCHES[bid] = {
        "id": bid, "slug": prof["slug"], "status": "running", "created": time.time(),
        "items": [{"url": u, "status": "queued", "job_id": "", "clips": 0, "error": ""} for u in urls],
    }
    threading.Thread(target=_run_batch, args=(bid, prof), daemon=True).start()
    return bid


# ---------- YouTube upload watcher ----------
WATCH_EVERY = 900  # seconds between checks of every watched source
WATCH_LOCK = threading.Lock()  # one check at a time; also keeps the timer and "check now" apart


def _batch_running(slug: str) -> bool:
    return any(b["slug"] == slug and b["status"] == "running" for b in list(BATCHES.values()))


def _watch_check(slug: str):
    with WATCH_LOCK:
        prof = SRC.get_profile(SOURCES_DIR, slug)
        if not prof or not prof.get("watch"):
            return
        st, old_id, urls = YW.load_state(SOURCES_DIR, slug), prof.get("channel_id"), []
        try:
            urls = YW.poll(prof, st, can_queue=not _batch_running(slug))
        except Exception as e:  # noqa: BLE001 - one bad source never stops the loop
            st["last_error"] = str(e)[:200]
        YW.touch(st)
        if urls:
            prof["links"] = list(dict.fromkeys(prof["links"] + urls))[-200:]
        if urls or prof.get("channel_id") != old_id:
            clean, _ = SRC.validate_profile(prof)  # same cleaning as the Edit form; links are pre-trimmed to 200
            SRC.save_profile(SOURCES_DIR, slug, clean)
        YW.save_state(SOURCES_DIR, slug, st)
        if urls:
            _start_batch(prof, urls)


def _watch_kick(slug: str, was_on: bool, prof: dict):
    """After a save: turning the watcher on starts fresh (seed, no backfill) and checks right away."""
    if prof.get("watch") and not was_on:
        YW.reset_state(SOURCES_DIR, slug)
        threading.Thread(target=_watch_check, args=(slug,), daemon=True).start()


TIMERS: dict[str, dict] = {}  # name -> {every, last}; each timer loop stamps `last`, the Health page reads it


def _beat(name: str, every: int, thread: str):
    TIMERS[name] = {"every": every, "last": time.time(), "thread": thread}


def _watch_timer():
    _beat("YouTube upload watcher", WATCH_EVERY, "ytwatch")

    def loop():
        time.sleep(180)
        while True:
            for p in SRC.list_profiles(SOURCES_DIR):
                if p.get("watch"):
                    try:
                        _watch_check(p["slug"])
                    except Exception:  # noqa: BLE001
                        pass
            _beat("YouTube upload watcher", WATCH_EVERY, "ytwatch")
            time.sleep(WATCH_EVERY)
    threading.Thread(target=loop, daemon=True, name="ytwatch").start()


@app.get("/api/sources/{slug}/watch")
def sources_watch(slug: str):
    prof = SRC.get_profile(SOURCES_DIR, slug)
    if not prof:
        return _err("source not found", 404)
    st = YW.load_state(SOURCES_DIR, slug)
    return {"enabled": bool(prof.get("watch")), "channel_id": prof.get("channel_id", ""),
            "last_check": st.get("last_check", 0), "last_error": st.get("last_error", ""),
            "seen": len(st.get("seen") or [])}


@app.post("/api/sources/{slug}/watch/check")
def sources_watch_check(slug: str):
    prof = SRC.get_profile(SOURCES_DIR, slug)
    if not prof:
        return _err("source not found", 404)
    if not prof.get("watch"):
        return _err("turn on auto-clip for this source first")
    threading.Thread(target=_watch_check, args=(slug,), daemon=True).start()
    return {"started": True}


@app.get("/api/batches/{batch_id}")
def batch_status(batch_id: str):
    b = BATCHES.get(batch_id)
    if not b:
        return _err("not found", 404)
    items = []
    for it in b["items"]:
        j = JOBS.get(it["job_id"]) if it["job_id"] else None
        items.append({**it, "pct": 100 if it["status"] in ("done", "failed") else (j["pct"] if j else 0),
                      "stage": j["stage"] if j else ""})
    return {**b, "items": items}


@app.get("/api/tracker")
def tracker_get():
    # a deleted project's clips stay in tracker.csv; hide the ones never posted (posted rows keep their stats)
    rows = [r for r in SRC.load_tracker(SOURCES_DIR)
            if r.get("posted_url") or (JOBS_DIR / r.get("clip_file", "")).is_file()]
    profiles = {p["slug"]: p for p in SRC.list_profiles(SOURCES_DIR)}
    return {"rows": rows, "stats": SRC.tracker_stats(rows, profiles)}


@app.get("/api/calibration")
def calibration_get():
    return SRC.calibration(SRC.load_tracker(SOURCES_DIR))


@app.put("/api/tracker/row")
def tracker_put(body: dict):
    row, errs = SRC.update_tracker_row(SOURCES_DIR, body)
    return row if row else _err(errs, 404 if errs == ["tracker row not found"] else 400)


# ---------- Twitch live auto-clipping ----------
TWITCH_DIR = Path(os.environ.get("CLIPPER_TWITCH_DIR") or APPROOT / "clips" / "twitch")
LIVE: "LW.Manager | None" = None


def _live_process(spec: dict) -> dict:
    """Run the normal pipeline on one chunk through the shared GPU lock."""
    ch = spec["channel"]
    prof = SRC.get_profile(SOURCES_DIR, ch.get("source_slug") or "")
    min_s, max_s = (prof["min_s"], prof["max_s"]) if prof else (18, 60)
    jid = uuid.uuid4().hex[:8]
    JOBS[jid] = {"status": "running", "stage": "Queued", "pct": 0, "eta": 0, "events": [], "clips": [],
                 "total": 0, "rendered": 0, "t0": time.time()}
    req = ClipReq(
        source=spec["input"], clips=0, min_score=ch["min_score"], min_s=min_s, max_s=max_s,
        hard_cap=max_s if prof else 0, caption_style=ch["caption_style"], aspects=ch["aspects"],
        reframe=ch["reframe"], cam_box=ch.get("cam_box"), prompt=(prof or {}).get("prompt") or None,
        vid_title=f"[live] {spec['login']} {spec['chunk']}", chat_peaks=spec["peaks"],
        context=spec.get("context", ""), avoid_titles=spec.get("avoid_titles"),
        voice=_voice_on(ch.get("voice"), ch.get("source_slug")),
        llm_model=os.environ.get("CLIPPER_LLM_MODEL", "llama3.1:8b"))
    _run_job(jid, req, mirror=False)  # chunk clips move into the session project first; livewatch mirrors them
    outdir = JOBS_DIR / jid
    # zero clips on a quiet chunk is normal (clip.py says so); anything else is a pipeline failure
    ok = JOBS[jid]["status"] == "done" or bool(JOBS[jid].get("no_clips"))
    return {"ok": ok, "outdir": str(outdir), "clips": JOBS[jid]["clips"]}


def _live_package(ch: dict, project_id: str, pdir: str, entry: dict, link: str) -> dict:
    prof = SRC.get_profile(SOURCES_DIR, ch.get("source_slug") or "")
    if not prof:
        prof = {"slug": f"{ch.get('platform', 'twitch')}-{ch['login']}", "name": ch["login"], "channel_url": link,
                "credit_template": ch.get("credit") or SRC.DEFAULT_CREDIT,
                "description_template": SRC.DEFAULT_DESC, "hashtags": []}
    elif ch.get("credit"):
        prof = {**prof, "credit_template": ch["credit"]}
    return SRC.package_clip(SOURCES_DIR, prof, project_id, pdir, entry, link)


def live() -> "LW.Manager":
    global LIVE
    if LIVE is None:
        d = LW.Deps()
        d.process, d.package = _live_process, _live_package
        d.after_merge = lambda pid: DR.queue_project(JOBS_DIR, pid)
        d.after_session = lambda pid: threading.Thread(target=live_storylines, args=(pid,), daemon=True,
                                                       name="live-storylines").start()
        LIVE = LW.Manager(TWITCH_DIR, JOBS_DIR, d)
    return LIVE


@app.on_event("startup")
def _live_startup():
    DR.DIR = SOURCES_DIR
    threading.Thread(target=PRJ.backfill_titles, args=(str(JOBS_DIR),), daemon=True, name="title-backfill").start()
    if os.environ.get("CLIPPER_LIVE", "1") != "0":
        DR.start_timer()
        _autopost_timer()
        _watch_timer()
    if os.environ.get("CLIPPER_LIVE", "1") != "0":
        live().start()


@app.on_event("shutdown")
def _live_shutdown():
    if LIVE:
        LIVE.shutdown()


REELS = None


def reels():
    """Reel-notes store + worker, created on first use. Transcribing shares RUN_LOCK with clip jobs."""
    global REELS
    if REELS is None:
        from clipper import reelnotes as RN
        store = RN.Store(SETTINGS_DIR / "reels")
        store.requeue_stale()  # a restart mid-link leaves it "working"
        deps = RN.Deps(RUN_LOCK)
        deps.ready = _llm_gate
        REELS = (RN.Worker(store, deps), store)
    return REELS


@app.post("/api/reels")
def reels_add(body: dict):
    from clipper import reelnotes as RN
    worker, store = reels()
    urls = body.get("urls")
    text = " ".join(urls) if isinstance(urls, list) else str(urls or "")
    n = store.add(RN.filter_links(text, limit=RN.MAX_URLS))
    worker.kick()
    return {"queued": n}


@app.get("/api/reels")
def reels_list():
    from clipper import reelnotes as RN
    worker, store = reels()
    worker.kick()
    rows = store.load()
    keys = {}
    for r in rows:
        k = RN.tool_key(r.get("tool")) if r.get("status") == "done" else ""
        if k:
            keys[k] = keys.get(k, 0) + 1
    items = [{**{k: v for k, v in r.items() if k not in ("transcript", "caption")},
              "same_tool": max(0, keys.get(RN.tool_key(r.get("tool")), 1) - 1) if r.get("status") == "done" else 0}
             for r in rows]
    return {"items": items, "worker": worker.state(), "eta_s": RN.eta(rows)}


@app.get("/api/reels/export")
def reels_export(only: str = ""):
    _, store = reels()
    text, n = store.export(only == "new")
    return PlainTextResponse(text, headers={"X-Notes": str(n)})


@app.delete("/api/reels/{rid}")
def reels_delete(rid: str):
    return {"deleted": True} if reels()[1].delete(rid) else _err("note not found", 404)


@app.get("/api/live")
def live_status():
    return live().status()


@app.post("/api/live/channels")
def live_add(body: dict):
    ch, errs = live().wl.add(body)
    if ch:
        live().poll_now()
    return ch if ch else _err(errs)


@app.put("/api/live/channels/{login}")
def live_update(login: str, body: dict):
    ch, errs = live().wl.update(login, body)
    return ch if ch else _err(errs, 404 if errs == ["channel not found"] else 400)


@app.delete("/api/live/channels/{login}")
def live_remove(login: str):
    if live().active.get(login):
        return _err("stop the running session first")
    return {"deleted": True} if live().wl.remove(login) else _err("channel not found", 404)


@app.post("/api/live/channels/{login}/stop")
def live_stop_channel(login: str):
    if not TW.valid_login(login):
        return _err("bad login")
    return {"stopped": live().stop_channel(login)}


@app.put("/api/live/settings")
def live_settings(body: dict):
    s, errs = live().wl.set_settings(body)
    return s if s else _err(errs)


@app.get("/api/live/sessions")
def live_sessions():
    return live().list_sessions()


@app.post("/api/live/sessions/{sid}/stop")
def live_stop_session(sid: str):
    if sid not in live().sessions:
        return _err("session not found", 404)
    return {"stopped": live().stop_session(sid)}


@app.get("/api/live/sessions/{sid}")
def live_session(sid: str):
    s = live().sessions.get(sid) or TW.load_json(os.path.join(TWITCH_DIR, "sessions", os.path.basename(sid), "session.json"))
    if not s:
        return _err("session not found", 404)
    pdir = PRJ.project_dir(str(JOBS_DIR), s["project_id"])
    clips = [_decorate(dict(c)) for c in PRJ.load_clips(pdir)] if pdir else []
    return {**live().session_view(s), "clips": clips}


@app.get("/")
def index():
    return FileResponse(str(STATIC / "index.html"))


# ---------------- YouTube stats (own channel, read-only) ----------------

def _all_clips():
    """Every produced clip as {clip_file, title, source}; title = yt_title if set."""
    out = []
    for meta in JOBS_DIR.glob("*/meta.json"):
        pid = meta.parent.name
        if not PRJ.valid_id(pid):
            continue
        slug = PRJ.summary(str(JOBS_DIR), pid) or {}
        for c in PRJ.load_clips(str(meta.parent)):
            t = SRC.upload_title(c)
            if c.get("file") and t:
                out.append({"clip_file": f"{pid}/{c['file']}", "title": t, "source": slug.get("source_slug", "")})
    return out


# ---------------- Google Drive mirror (phone review) ----------------

def _drive_dir():
    DR.DIR = SOURCES_DIR
    return DR


@app.get("/api/drive/status")
def drive_status():
    return _drive_dir().status()


@app.put("/api/drive/settings")
def drive_settings(body: dict):
    s, errs = _drive_dir().save_settings(body)
    return s if s else _err(errs)


@app.post("/api/drive/sync")
def drive_sync():
    try:
        return _drive_dir().sync_all(JOBS_DIR)
    except YTS.YTError as e:
        return _err(str(e))


@app.post("/api/drive/cleanup")
def drive_cleanup(dry_run: bool = True):
    try:
        return _drive_dir().cleanup(dry_run=dry_run)
    except YTS.YTError as e:
        return _err(str(e))
    except httpx.HTTPError as e:
        return _err(f"Could not reach Google Drive: {e}", 502)


@app.get("/api/youtube/status")
def youtube_status():
    return YTS.status()


@app.post("/api/youtube/connect")
def youtube_connect(kind: str = "youtube"):
    if YTS.status()["connecting"]:
        return _err("Sign-in already in progress. Finish it in your browser.", 409)
    kind = "drive" if kind == "drive" else "youtube"
    q: "queue.Queue" = queue.Queue()
    threading.Thread(target=lambda: YTS.connect(on_url=q.put, kind=kind), daemon=True).start()
    try:
        return {"auth_url": q.get(timeout=10)}
    except queue.Empty:
        return _err(YTS.status()["error"] or "Could not start sign-in", 400)


@app.post("/api/youtube/sync")
def youtube_sync():
    try:
        return YTS.sync(str(SOURCES_DIR), _all_clips())
    except YTS.YTError as e:
        return _err(str(e))
    except httpx.HTTPError as e:
        return _err(f"Could not reach YouTube: {e}", 502)


# ---------------- schedule a clip on YouTube ----------------

YT_JOBS: dict[str, dict] = {}


def _schedule_gate(pid: str) -> "str | None":
    """Reason this project's clips may not be scheduled (live channel or source without confirmed permission), else None."""
    pdir = PRJ.project_dir(str(JOBS_DIR), pid)
    try:
        meta = json.loads((Path(pdir) / "meta.json").read_text(encoding="utf-8")) if pdir else {}
    except (OSError, ValueError):
        meta = {}
    if meta.get("mode") != "live" and meta.get("source_slug"):
        prof = SRC.get_profile(SOURCES_DIR, meta["source_slug"])
        if prof and not prof.get("permission"):
            return f"Clipping permission is not confirmed for {prof.get('name', meta['source_slug'])}. Tick it on the Sources page first."
    return YTS.permission_error(meta, live().wl.channels if meta.get("mode") == "live" else {})


@app.get("/api/youtube/next-slot")
def youtube_next_slot(pid: str = ""):
    from datetime import datetime, timezone
    out = YTS.next_slot(datetime.now(timezone.utc), SRC.load_tracker(SOURCES_DIR))
    out["blocked"] = _schedule_gate(pid) if pid else None
    return out


@app.get("/api/youtube/scheduled")
def youtube_scheduled():
    return YTS.scheduled(str(SOURCES_DIR))


def _run_schedule(jid: str, path: str, clip_file: str, source: str, title: str, desc: str, when, sources_dir: str):
    job = YT_JOBS[jid]
    try:
        res = YTS.schedule_short(path, title, desc, when, progress=lambda p: job.update(pct=p))
        YTS.record_schedule(sources_dir, clip_file, source, title, res)
        pid, _, fname = clip_file.partition("/")
        DR.queue_scheduled(JOBS_DIR, pid, fname, res["publish_at"])
        res["label"] = SRC.et_label(SRC.to_eastern(res["publish_at"]))
        job.update(status="done", pct=100, result=res)
    except YTS.YTError as e:
        job.update(status="error", error=str(e))
    except (httpx.HTTPError, OSError) as e:
        job.update(status="error", error=f"Upload failed: {e}")


# ---------------- auto-post (N Shorts a day, rotating slots) ----------------
AP_LOCK = threading.Lock()
AP_STATE = {"last_run": None, "last_error": None, "last": [], "running": False}


def _autopost_candidates():
    """Finished clips that may be scheduled: project done, permission gate passed, no swearing, no ad
    reads, and only the newest project of each source video (a re-clip replaces the old run)."""
    newest = {}
    skip = set(AP.load(str(SOURCES_DIR)).get("exclude") or [])
    for meta in JOBS_DIR.glob("*/meta.json"):
        pid = meta.parent.name
        try:
            m = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not PRJ.valid_id(pid) or m.get("status") != "done" or _schedule_gate(pid):
            continue
        if (m.get("uploader") or "").lower() in skip:
            continue
        k = AP.source_key(m.get("source"))
        if k not in newest or (m.get("created") or 0) > (newest[k][1].get("created") or 0):
            newest[k] = (meta.parent, m)
    out = []
    for pdir, m in newest.values():
        pid = pdir.name
        for c in PRJ.load_clips(str(pdir)):
            t = SRC.upload_title(c).strip()
            if not (c.get("file") and t and not has_profanity(t) and (pdir / c["file"]).is_file()):
                continue
            try:
                words = json.loads((pdir / f"{c.get('base') or Path(c['file']).stem}.edit.json").read_text(encoding="utf-8")).get("words", [])
            except (OSError, ValueError):
                words = []
            said = " ".join(w.get("word", "") for w in words)
            if is_ad_read(said) or (c.get("dup_check") or {}).get("verdict") == "duplicate":
                continue  # a duplicate's storyline sibling (same family) still gets through
            try:  # live-session clips: when it finished rendering, for the post-first slot
                live_at = (pdir / c["file"]).stat().st_mtime if m.get("mode") == "live" else 0
            except OSError:
                live_at = 0
            out.append({"clip_file": f"{pid}/{c['file']}", "title": t, "score": c.get("score"),
                        # a storyline shares its anchor clip's family, so only one of the two gets posted
                        "family": f"{pid}/{AP.family_key(Path(c.get('storyline_of') or c.get('base') or c['file']).stem)}",
                        "version": c.get("version") or 1, "storyline": bool(c.get("storyline")),
                        "session": c.get("session") or "", "live_at": live_at,
                        "said": said[:1500], "dup_checked": bool(c.get("dup_check")),
                        "created": m.get("created") or 0, "uploader": m.get("uploader", ""),
                        "source": m.get("source_slug", "")})
    return out


def _dup_check(c, now):
    """True when 3+ other channels already posted this moment in the last 48 h: the clip is marked
    (clips.json dup_check) and skipped. One search.list (100 units), 8 a day; past the cap or on any
    search error the clip goes out unchecked. A storyline version is never checked."""
    if c.get("storyline") or c["dup_checked"] or not c.get("uploader") or not c.get("said"):
        return False
    st = AP.load(str(SOURCES_DIR))
    words = AP.dup_keywords(f"{c['title']} {c['said']}")
    if AP.dup_left(st, now) <= 0 or len(words) < 2:
        return False
    try:
        res = YTS.search_recent(f"{c['uploader']} {' '.join(words)}", now)
    except (YTS.YTError, httpx.HTTPError):
        return False
    AP.dup_spend(st, now)
    AP.save(str(SOURCES_DIR), st)
    d = {"at": int(now.timestamp()), **AP.dup_verdict(res, c["uploader"], words, YTS.status().get("channel") or "")}
    pid, _, fname = c["clip_file"].partition("/")
    clips = PRJ.load_clips(str(JOBS_DIR / pid))
    i = PRJ.find_clip(clips, fname)
    if i >= 0:
        clips[i]["dup_check"] = d
        PRJ.save_clips(str(JOBS_DIR / pid), clips)
    return d["verdict"] == "duplicate"


def _autopost_run():
    """Upload what the plan says (one at a time). Safe to call from the timer and the Run now button."""
    from datetime import datetime, timezone
    if not AP_LOCK.acquire(blocking=False):
        return
    done = []
    AP_STATE["running"] = True
    try:
        ap_st = AP.load(str(SOURCES_DIR))
        now = datetime.now(timezone.utc)
        for _ in range(AP.DUP_CAP + 1):  # a duplicate drops out of the candidates, so re-plan until none is left
            todo = AP.plan(ap_st, now, YTS.load_schedule(str(SOURCES_DIR)), _autopost_candidates())
            if not [1 for c, _s in todo if _dup_check(c, now)]:
                break
        if todo:
            st = YTS.status()
            if not (st["connected"] and st["can_upload"]):
                raise YTS.YTError("YouTube is not connected for uploads. Reconnect it on the Sources page.")
        for c, slot in todo:
            when = SRC.from_eastern(slot).replace(tzinfo=timezone.utc)
            res = YTS.schedule_short(str(JOBS_DIR / c["clip_file"]), c["title"], AP.description(c["uploader"], c.get("said", ""), c["clip_file"], (SRC.get_profile(SOURCES_DIR, c.get("source", "")) or {}).get("hashtags") if c.get("source")
                                         else (ap_st.get("creator_tags") or {}).get((c.get("uploader") or "").lower(), ())), when)
            YTS.record_schedule(str(SOURCES_DIR), c["clip_file"], c["source"], c["title"], res)
            pid, _, fname = c["clip_file"].partition("/")
            DR.queue_scheduled(JOBS_DIR, pid, fname, res["publish_at"])
            done.append({"title": c["title"], "label": SRC.et_label(slot), "video_id": res["video_id"]})
            if c.get("fast"):  # one fast post per live session, remembered across runs
                cur = AP.load(str(SOURCES_DIR))
                cur["fast_sessions"] = ((cur.get("fast_sessions") or []) + [c["session"]])[-200:]
                AP.save(str(SOURCES_DIR), cur)
            if c.get("explore"):  # one untested-creator post per ET day
                cur = AP.load(str(SOURCES_DIR))
                cur["explored_on"] = slot.date().isoformat()
                AP.save(str(SOURCES_DIR), cur)
        AP_STATE["last_error"] = None
    except YTS.YTError as e:
        AP_STATE["last_error"] = str(e)
    except (httpx.HTTPError, OSError) as e:
        AP_STATE["last_error"] = f"Upload failed: {e}"
    finally:
        AP_STATE.update(last_run=time.time(), last=done, running=False)
        AP_LOCK.release()


def _retention_run():
    """Delete done projects after 30 days and published Shorts' local files (clipper/retention.py)."""
    try:
        done = RET.apply(str(JOBS_DIR), YTS.load_schedule(str(SOURCES_DIR)),
                         log=str(JOBS_DIR.parent / "retention.log"))
        if done["clips"] or done["projects"]:
            print(f"[retention] deleted {len(done['clips'])} clips, {len(done['projects'])} projects", flush=True)
    except Exception as e:  # noqa: BLE001 - cleanup must never stop the timer
        print(f"[retention] failed: {e}", flush=True)


def _autopost_learn():
    """Once a day: re-learn creator weights from the channel's real views (2 cheap Data API calls)."""
    from datetime import datetime, timezone
    st = AP.load(str(SOURCES_DIR))
    if time.time() - (st.get("learned_at") or 0) < 86400 or not YTS.status().get("connected"):
        return
    try:
        creator_of, ours = {}, set()
        for r in YTS.load_schedule(str(SOURCES_DIR)):
            ours.add(r.get("video_id"))
            try:
                m = json.loads((JOBS_DIR / r["clip_file"].split("/")[0] / "meta.json").read_text(encoding="utf-8"))
                creator_of[r.get("video_id")] = m.get("uploader", "")
            except (OSError, ValueError, KeyError):
                pass
        # only Clipper's own uploads: personal videos on the channel would teach the wrong titles/hours
        shorts = [s for s in YTS._fetch_shorts(YTS._channel()["uploads"]) if s["id"] in ours]
        now = datetime.now(timezone.utc)
        st = AP.load(str(SOURCES_DIR))  # fresh: a run may have saved dup counters / fast sessions meanwhile
        st["weights"] = {**(st.get("weights") or {}), **AP.learn_weights(shorts, creator_of, now)}
        st["hour_weights"] = AP.learn_hour_weights(shorts, now)
        st["title_examples"] = AP.title_examples(shorts, now)
        st["learned_at"] = int(time.time())
        AP.save(str(SOURCES_DIR), st)
        print(f"[autopost] creator weights {st['weights']} hours {st['hour_weights']}", flush=True)
    except Exception as e:  # noqa: BLE001 - learning must never stop posting
        print(f"[autopost] learn failed: {e}", flush=True)
        return
    try:
        _autopost_review(shorts, creator_of, now)
    except Exception as e:  # noqa: BLE001
        print(f"[autopost] review failed: {e}", flush=True)


def _clip_facts(clip_file):
    """What we knew about a clip when we posted it (its project may be gone: then nothing)."""
    pid, _, fname = clip_file.partition("/")
    clips = PRJ.load_clips(str(JOBS_DIR / pid))
    i = PRJ.find_clip(clips, fname)
    if i < 0:
        return {}
    c = clips[i]
    return {"score": c.get("score"), "duration": c.get("duration"), "storyline": bool(c.get("storyline")),
            "voice": bool(c.get("voice_intro")), "has_verdict": bool(c.get("verdict"))}


def _autopost_review(shorts, creator_of, now):
    """Append a results row to reviews.jsonl for each scheduled Short that has been public 48 h (data only)."""
    d = str(SOURCES_DIR)
    done = {r.get("video_id") for r in AP.load_reviews(d)}
    due, med = AP.review_due(YTS.load_schedule(d), shorts, done, now)
    if not due:
        return
    ids, retention, subs = [s["id"] for _, s in due], {}, {}
    for fn, out in ((YTS._retention, retention), (YTS._subs_gained, subs)):
        try:
            out.update(fn(ids))
        except (YTS.YTError, httpx.HTTPError) as e:  # a row without these numbers still helps
            print(f"[autopost] review: {e}", flush=True)
    AP.append_reviews(d, AP.build_reviews(due, med, retention, subs, creator_of,
                                          {i["clip_file"]: _clip_facts(i["clip_file"]) for i, _ in due}, now))


@app.get("/api/reviews")
def reviews_get():
    return AP.load_reviews(str(SOURCES_DIR), 20)[::-1]


def _autopost_timer(interval_s=3600):
    _beat("Auto-post timer", interval_s, "autopost")

    def loop():
        time.sleep(120)  # let the app settle first
        while True:
            _autopost_learn()
            _autopost_run()
            _retention_run()
            _report_write()
            _beat("Auto-post timer", interval_s, "autopost")
            time.sleep(interval_s)
    threading.Thread(target=loop, daemon=True, name="autopost").start()


@app.get("/api/autopost")
def autopost_get():
    from datetime import datetime, timezone
    st, now = AP.load(str(SOURCES_DIR)), datetime.now(timezone.utc)
    items = YTS.load_schedule(str(SOURCES_DIR))
    nxt = AP.plan(st, now, items, _autopost_candidates(), preview=True)
    return {**st, **AP_STATE, "uploads_today": AP.uploads_today(items, now), "daily_cap": AP.DAILY_UPLOADS,
            "next": [{"title": c["title"], "score": c.get("score"), "label": SRC.et_label(t)} for c, t in nxt]}


@app.put("/api/autopost")
def autopost_put(body: dict):
    try:
        AP.save(str(SOURCES_DIR), AP.clean(body, AP.load(str(SOURCES_DIR))))
    except (TypeError, ValueError):
        return _err("Invalid auto-post settings.")
    return autopost_get()


@app.post("/api/autopost/run")
def autopost_run_now():
    if AP_STATE["running"]:
        return _err("Auto-post is already running.", 409)
    threading.Thread(target=_autopost_run, daemon=True).start()
    return {"started": True}


@app.post("/api/youtube/schedule")
def youtube_schedule(body: dict):
    pid, fname = str(body.get("pid") or ""), str(body.get("file") or "")
    outdir = _safe_under(JOBS_DIR, pid)
    entry = _clip_entry(outdir, fname)[0] if outdir and outdir.is_dir() else None
    path = _safe_under(outdir, entry["file"]) if entry else None
    if not path or not path.is_file():
        return _err("clip not found", 404)
    gate = _schedule_gate(pid)
    if gate:
        return _err(gate, 403)
    try:
        when = YTS.parse_publish_at(body.get("publish_at"))
        st = YTS.status()
        if not st["connected"]:
            raise YTS.YTError("YouTube is not connected. Click Connect YouTube on the Sources page.")
        if not st["can_upload"]:
            raise YTS.YTError("Reconnect YouTube to allow scheduling.")
    except YTS.YTError as e:
        return _err(str(e))
    clip_file = f"{pid}/{entry['file']}"
    if any(j["clip_file"] == clip_file and j["status"] == "running" for j in YT_JOBS.values()):
        return _err("This clip is already uploading.", 409)
    title = str(body.get("title") or SRC.upload_title(entry))
    jid = uuid.uuid4().hex[:8]
    YT_JOBS[jid] = {"status": "running", "pct": 0, "clip_file": clip_file}
    source = (PRJ.summary(str(JOBS_DIR), pid) or {}).get("source_slug", "")
    threading.Thread(target=_run_schedule, daemon=True,
                     # sources dir fixed at request time, so a late-finishing job can't write elsewhere
                     args=(jid, str(path), clip_file, source, title, str(body.get("description") or ""), when,
                           str(SOURCES_DIR))).start()
    return {"job": jid}


@app.get("/api/youtube/schedule/{job}")
def youtube_schedule_job(job: str):
    j = YT_JOBS.get(job)
    return {k: v for k, v in j.items() if k != "clip_file"} if j else _err("job not found", 404)


# ---------------- health + daily report ----------------
_CACHE: dict[str, list] = {}  # key -> [expires_at, value]


def _cached(key: str, ttl: float, fn):
    hit = _CACHE.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    val = fn()
    _CACHE[key] = [time.time() + ttl, val]
    return val


@app.get("/api/blocked")
def blocked():
    return dict(BLOCK)


def _health_checks():
    now, alive = time.time(), {t.name for t in threading.enumerate() if t.is_alive()}
    timers = {n: {"alive": t["thread"] in alive, "last": t["last"], "every": t["every"]} for n, t in TIMERS.items()}
    if LIVE is not None:
        timers["Live watcher"] = {"alive": any(t.is_alive() for t in LIVE.threads), "last": now, "every": 60}
    failed = sum(1 for p in PRJ.list_projects(str(JOBS_DIR)) if p.get("status") == "failed" and p.get("created", 0) >= now - 86400)
    return HEALTH.run(clips_dir=str(JOBS_DIR), youtube=YTS.status(), voice_ok=VO.available(), timers=timers,
                      failed_24h=failed, now=now)


@app.get("/api/health")
def health():
    return {"checks": _cached("health", 10, _health_checks), "blocked": dict(BLOCK)}


def _yt_week():
    """(shorts, retention, error) for the channel; one Data API sweep + one Analytics call, cached 1 h."""
    if not YTS.status().get("connected"):
        return [], {}, "YouTube is not connected"
    try:
        shorts = YTS._fetch_shorts(YTS._channel()["uploads"])
    except (YTS.YTError, httpx.HTTPError) as e:
        return [], {}, str(e)
    ret, err = {}, ""
    try:
        cut = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 7 * 86400))
        ids = [s["id"] for s in shorts if s.get("at", "") >= cut]
        ret = YTS._retention(ids) if ids else {}
    except (YTS.YTError, httpx.HTTPError) as e:
        err = f"retention unavailable: {e}"
    return shorts, ret, err


def _daily_report():
    from datetime import datetime, timezone
    shorts, ret, err = _cached("yt_week", 3600, _yt_week)
    return REPORT.build(datetime.now(timezone.utc), YTS.load_schedule(str(SOURCES_DIR)), shorts, ret,
                        AP.load(str(SOURCES_DIR)).get("weights"), PRJ.list_projects(str(JOBS_DIR)), err)


@app.get("/api/report/daily")
def report_daily():
    r = _daily_report()
    return {**r, "markdown": REPORT.to_markdown(r)}


def _report_write():
    """After 23:00 local, once a day: clips/reports/YYYY-MM-DD.md. Never raises (it rides the hourly timer)."""
    try:
        now = time.localtime()
        out = JOBS_DIR.parent / "reports" / f"{time.strftime('%Y-%m-%d', now)}.md"
        if now.tm_hour < 23 or out.exists():
            return
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(REPORT.to_markdown(_daily_report()), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        print(f"[report] failed: {e}", flush=True)


@app.middleware("http")
async def _revalidate_static(request, call_next):
    """UI files change on every app update; make the window re-check them instead of serving stale JS."""
    resp = await call_next(request)
    if request.url.path.startswith("/static/") or request.url.path == "/":
        resp.headers["Cache-Control"] = "no-cache"
    return resp


app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


def main():
    import webbrowser
    import uvicorn
    port = int(os.environ.get("CLIPPER_PORT", "8800"))
    threading.Timer(1.2, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()


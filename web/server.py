"""Clipper web app — FastAPI backend wrapping the local clip pipeline.

Run:  python web/server.py   (opens http://localhost:8800)
Spawns clip.py per job, streams progress over SSE, serves the clip gallery.
"""
import asyncio
import json
import os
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

from fastapi import FastAPI
from fastapi.responses import (
    FileResponse, JSONResponse, PlainTextResponse, StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from clipper.version import VERSION, REPO
from clipper import sources as SRC

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
APPROOT = ROOT.parent
CLIP_PY = APPROOT / "clip.py"
JOBS_DIR = APPROOT / "clips" / "web"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
SOURCES_DIR = Path(os.environ.get("CLIPPER_SOURCES_DIR") or APPROOT / "clips" / "sources")

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
app = FastAPI(title="Clipper")
JOBS: dict[str, dict] = {}
BATCHES: dict[str, dict] = {}
# one clip job at a time — a single GPU can't run two whisper passes without
# thrashing VRAM (that stacking is what stalled earlier runs).
RUN_LOCK = threading.Lock()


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


class EditReq(BaseModel):
    job_id: str
    start: float
    end: float
    caption_style: str = "karaoke"
    title: str | None = None
    nvenc: bool = True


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


def _write_meta(job_id: str, req: "ClipReq", status: str, clip_count: int = 0):
    outdir = JOBS_DIR / job_id
    outdir.mkdir(parents=True, exist_ok=True)
    meta = {
        "id": job_id, "source": req.source,
        "title": req.vid_title or os.path.basename(req.source) or req.source,
        "thumbnail": req.vid_thumb or "", "uploader": req.uploader or "",
        "duration": req.duration, "created": JOBS.get(job_id, {}).get("t0", time.time()),
        "mode": "interval" if req.interval else "viral",
        "status": status, "clip_count": clip_count,
        "source_slug": req.source_slug or "",
        "seconds": 0 if status == "running" else int(time.time() - JOBS.get(job_id, {}).get("t0", time.time())),
    }
    (outdir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


def _update_stage(line: str, job: dict):
    print(line, flush=True)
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


def _run_job(job_id: str, req: ClipReq):
    job = JOBS[job_id]
    outdir = JOBS_DIR / job_id
    outdir.mkdir(parents=True, exist_ok=True)
    # clamp user input to sane ranges
    req.interval = max(0, min(req.interval, 3600))
    req.min_score = max(0, min(req.min_score, 100))
    req.clips = max(0, min(req.clips, 40))
    req.min_s = max(3, min(req.min_s, 600))
    req.max_s = max(req.min_s, min(req.max_s, 600))
    _write_meta(job_id, req, "running")

    if RUN_LOCK.locked():
        job["stage"] = "Waiting for the current job to finish…"
        job["events"].append({"stage": job["stage"], "pct": 1, "eta": 0, "status": "running"})

    with RUN_LOCK:
        job["t0"] = time.time()  # reset so ETA excludes queue wait
        _run_subprocess(job_id, req, job, outdir)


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
    if req.nvenc:
        cmd.append("--nvenc")
    if not req.title:
        cmd.append("--no-title")
    if req.section:
        cmd += ["--section", req.section]
    if req.prompt:
        cmd += ["--prompt", req.prompt]

    env = os.environ.copy()
    env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    env["PYTHONUNBUFFERED"] = "1"  # stream child progress live instead of buffering
    try:
        p = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, env=env, creationflags=NO_WINDOW,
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
        c["poster"] = os.path.splitext(c["file"])[0] + ".jpg"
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


_ver_cache = {"latest": None, "t": 0.0}


def _ver_tuple(v):
    try:
        return tuple(int(x) for x in str(v).lstrip("v").split(".")[:3])
    except Exception:  # noqa: BLE001
        return (0,)


def _github_latest():
    """Latest release tag via the user's authed gh CLI (repo is private)."""
    if time.time() - _ver_cache["t"] < 1800 and _ver_cache["latest"]:
        return _ver_cache["latest"]
    try:
        out = subprocess.run(
            ["gh", "api", f"repos/{REPO}/releases/latest", "--jq", ".tag_name"],
            capture_output=True, text=True, timeout=12, creationflags=NO_WINDOW,
        )
        tag = out.stdout.strip().lstrip("v")
        if tag:
            _ver_cache.update(latest=tag, t=time.time())
            return tag
    except Exception:  # noqa: BLE001
        pass
    return None


@app.get("/api/version")
def version():
    latest = _github_latest()
    update = bool(latest and _ver_tuple(latest) > _ver_tuple(VERSION))
    return {"current": VERSION, "latest": latest, "update": update}


@app.get("/api/open-release")
def open_release():
    url = f"https://github.com/{REPO}/releases/latest"
    webbrowser.open(url)
    return {"opened": url}


@app.get("/api/clip/{job_id}/transcript")
def transcript(job_id: str):
    outdir = _safe_under(JOBS_DIR, job_id)
    tj = outdir / "transcript.json" if outdir else None
    if tj and tj.exists():
        d = json.loads(tj.read_text(encoding="utf-8"))
        return {"duration": d.get("duration", 0), "words": d.get("words", [])}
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


@app.post("/api/edit")
def edit_clip(req: EditReq):
    """Re-render a clip from the saved source/transcript with new trim, caption
    style and title. Appends the result as a new clip in the job."""
    outdir = _safe_under(JOBS_DIR, req.job_id)
    if not outdir or not outdir.is_dir():
        return JSONResponse({"error": "job not found"}, status_code=404)
    tj, sf = outdir / "transcript.json", outdir / "source.txt"
    if not tj.exists() or not sf.exists():
        return JSONResponse({"error": "this job predates the editor — re-make it"}, status_code=400)
    data = json.loads(tj.read_text(encoding="utf-8"))
    words, dur = data.get("words", []), float(data.get("duration", 0) or 0)
    source = sf.read_text(encoding="utf-8").strip()
    if not os.path.isfile(source):
        return JSONResponse({"error": "source video no longer available"}, status_code=400)

    start = max(0.0, float(req.start))
    end = float(req.end)
    if dur:
        end = min(end, dur)
    if end - start < 1.0:
        return JSONResponse({"error": "clip is too short"}, status_code=400)

    cj = outdir / "clips.json"
    clips = json.loads(cj.read_text(encoding="utf-8")) if cj.exists() else []
    index = len(clips) + 1
    clip = {"start": start, "end": end, "title": req.title or "Edited clip",
            "score": 0, "reason": "edited", "source": "edited"}
    meta = {}
    try:
        meta = json.loads((outdir / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    prof = SRC.get_profile(SOURCES_DIR, meta.get("source_slug", ""))
    if prof:
        SRC.cap_clips([clip], prof["max_s"])

    from clipper.render import render_clip
    try:
        with RUN_LOCK:
            path = render_clip(source, words, clip, str(outdir), index,
                               nvenc=req.nvenc, title=bool(req.title),
                               caption_style=req.caption_style)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"render failed: {e}"}, status_code=500)

    fname = os.path.basename(path)
    entry = {**clip, "file": fname, "poster": os.path.splitext(fname)[0] + ".jpg"}
    if prof:
        try:
            entry.update(SRC.package_clip(SOURCES_DIR, prof, req.job_id, str(outdir), entry,
                                          meta.get("source", "")))
        except Exception as e:  # noqa: BLE001
            print(f"[package] failed: {e}", flush=True)
    clips.append(entry)
    cj.write_text(json.dumps(clips, indent=2), encoding="utf-8")
    if req.job_id in JOBS:
        JOBS[req.job_id]["clips"] = clips
    return entry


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
            c["poster"] = os.path.splitext(c["file"])[0] + ".jpg"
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
    return prof if prof else _err(errs)


@app.put("/api/sources/{slug}")
def sources_update(slug: str, body: dict):
    prof, errs = SRC.update_profile(SOURCES_DIR, slug, body)
    if prof:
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
    bid = uuid.uuid4().hex[:8]
    BATCHES[bid] = {
        "id": bid, "slug": slug, "status": "running", "created": time.time(),
        "items": [{"url": u, "status": "queued", "job_id": "", "clips": 0, "error": ""}
                  for u in prof["links"]],
    }
    threading.Thread(target=_run_batch, args=(bid, prof), daemon=True).start()
    return {"id": bid}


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
    rows = SRC.load_tracker(SOURCES_DIR)
    profiles = {p["slug"]: p for p in SRC.list_profiles(SOURCES_DIR)}
    return {"rows": rows, "stats": SRC.tracker_stats(rows, profiles)}


@app.put("/api/tracker/row")
def tracker_put(body: dict):
    row, errs = SRC.update_tracker_row(SOURCES_DIR, body)
    return row if row else _err(errs, 404 if errs == ["tracker row not found"] else 400)


@app.get("/")
def index():
    return FileResponse(str(STATIC / "index.html"))


app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


def main():
    import webbrowser
    import uvicorn
    port = int(os.environ.get("CLIPPER_PORT", "8800"))
    threading.Timer(1.2, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()

"""Clipper web app — FastAPI backend wrapping the local clip pipeline.

Run:  python web/server.py   (opens http://localhost:8800)
Spawns clip.py per job, streams progress over SSE, serves the clip gallery.
"""
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
APPROOT = ROOT.parent
CLIP_PY = APPROOT / "clip.py"
JOBS_DIR = APPROOT / "clips" / "web"
JOBS_DIR.mkdir(parents=True, exist_ok=True)

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
app = FastAPI(title="Clipper")
JOBS: dict[str, dict] = {}


class ClipReq(BaseModel):
    source: str
    clips: int = 6
    model: str = "base"
    llm_model: str = "llama3.1:8b"
    nvenc: bool = False
    title: bool = True
    min_s: int = 18
    max_s: int = 60
    section: str | None = None
    prompt: str | None = None
    caption_style: str = "karaoke"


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
    elif "clips selected" in line:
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
    cmd = [
        sys.executable, "-u", str(CLIP_PY), req.source,
        "--clips", str(req.clips), "--model", req.model,
        "--llm-model", req.llm_model, "--out", str(outdir),
        "--min", str(req.min_s), "--max", str(req.max_s),
        "--caption-style", req.caption_style,
    ]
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
    job["clips"] = clips
    job["status"] = "done" if rc == 0 and clips else "failed"
    job["pct"] = 100
    job["events"].append({"stage": "Done", "pct": 100, "status": job["status"]})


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


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        return JSONResponse({"error": "not found"}, status_code=404)
    return {"status": job["status"], "stage": job["stage"], "pct": job["pct"],
            "eta": job.get("eta", 0), "clips": job["clips"]}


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
    f = JOBS_DIR / job_id / fname
    if not f.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(str(f))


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

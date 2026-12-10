"""Health checks for the Health page: each is {name, ok, detail, fix}. Cheap by design (no models are loaded)."""
import importlib.util
import shutil
import time

from . import pick as PK

MIN_FREE_GB = 15


def _c(name, ok, detail="", fix=""):
    return {"name": name, "ok": bool(ok), "detail": detail, "fix": "" if ok else fix}


def _gpu():
    try:
        import ctranslate2
        n = ctranslate2.get_cuda_device_count()
    except Exception as e:  # noqa: BLE001
        return _c("GPU for transcription", False, f"Could not check: {e}"[:160], "Reinstall the Clipper runtime; whisper falls back to the CPU")
    return _c("GPU for transcription", n > 0, f"{n} CUDA device(s)" if n else "No CUDA device visible",
              "Update the NVIDIA driver. Until then transcription runs on the CPU (slow)")


def _tool(name, module, exe):
    found = shutil.which(exe) or (module and importlib.util.find_spec(module))
    return _c(name, found, "found" if found else "not found", f"Reinstall Clipper, or install {name} and put it on PATH")


def _timer(name, t, now):
    late = now - t["last"] > 2 * t["every"]
    ok = t["alive"] and not late
    ago = int((now - t["last"]) / 60)
    return _c(name, ok, f"last run {ago} min ago (every {t['every'] // 60} min)" if t["alive"] else "thread is not running",
              "Restart Clipper; if it keeps happening check the app log")


def run(*, clips_dir, youtube, voice_ok, timers, failed_24h, now=None):
    """timers: {name: {alive, last, every}} (last = epoch seconds). youtube = ytstats.status() dict."""
    now = now or time.time()
    names = PK.ollama_models()
    out = [_c("Ollama", names is not None, "reachable" if names is not None else "not reachable",
              "Start the Ollama app, or install it from https://ollama.com/download")]
    for m in PK.required_models():
        have = names is not None and PK.has_model(names, m)
        out.append(_c(f"Model {m}", have, "installed" if have else "missing" if names is not None else "Ollama is down",
                      f"Run: ollama pull {m}"))
    free = shutil.disk_usage(clips_dir).free / 1e9
    yt_ok = youtube.get("connected") and youtube.get("can_upload")
    out += [_gpu(), _tool("ffmpeg", None, "ffmpeg"), _tool("streamlink", "streamlink", "streamlink"),
            _tool("yt-dlp", "yt_dlp", "yt-dlp"),
            _c("Free disk (clips drive)", free >= MIN_FREE_GB, f"{free:.1f} GB free", f"Free up space: below {MIN_FREE_GB} GB recording and renders pause"),
            _c("YouTube upload", yt_ok, f"connected as {youtube.get('channel') or '?'}" if yt_ok else "not connected for uploads",
               "Open Sources and connect YouTube again"),
            _c("Kokoro voice", voice_ok, "available" if voice_ok else "not available",
               "Install the Kokoro model files; clips are made without a voice until then")]
    out += [_timer(n, t, now) for n, t in timers.items()]
    out.append(_c("Failed projects (24 h)", failed_24h == 0, f"{failed_24h} failed", "Open Projects and check the failed ones"))
    return out

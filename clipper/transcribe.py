"""Audio extraction + word-level transcription via faster-whisper."""
import os
import site
import subprocess
import tempfile


def _register_cuda_dlls():
    """Add pip-installed nvidia cublas/cudnn bin dirs to the DLL search path
    so ctranslate2 can find cublas64_12.dll / cudnn64_9.dll on Windows."""
    if not hasattr(os, "add_dll_directory"):
        return
    roots = site.getsitepackages() + [site.getusersitepackages()]
    added = []
    for root in roots:
        for sub in ("cuda_runtime", "cublas", "cudnn", "cuda_nvrtc"):
            d = os.path.join(root, "nvidia", sub, "bin")
            if os.path.isdir(d) and d not in added:
                added.append(d)
                try:
                    os.add_dll_directory(d)
                except OSError:
                    pass
    if added:
        # ctranslate2 resolves cublas/cudnn via PATH, not just add_dll_directory
        os.environ["PATH"] = os.pathsep.join(added) + os.pathsep + os.environ.get("PATH", "")


_register_cuda_dlls()


def extract_audio(video_path: str) -> str:
    """Pull 16kHz mono wav out of the video for whisper."""
    fd, wav = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    subprocess.run(
        ["ffmpeg", "-y", "-i", video_path, "-vn", "-ar", "16000", "-ac", "1", wav],
        check=True,
        capture_output=True,
    )
    return wav


def transcribe(video_path: str, model_size: str = "base", prefer_cuda: bool = True):
    """Return (words, duration). words = [{start,end,word}]."""
    from faster_whisper import WhisperModel

    wav = extract_audio(video_path)
    model = None
    last_err = None
    attempts = []
    if prefer_cuda:
        attempts.append(("cuda", "float16"))
    attempts.append(("cpu", "int8"))

    for device, ctype in attempts:
        try:
            print(f"[transcribe] loading whisper '{model_size}' on {device}/{ctype}...")
            model = WhisperModel(model_size, device=device, compute_type=ctype)
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
            print(f"[transcribe] {device} failed: {e}")
    if model is None:
        os.remove(wav)
        raise RuntimeError(f"could not load whisper model: {last_err}")

    segments, info = model.transcribe(wav, word_timestamps=True, vad_filter=True)

    words = []
    for seg in segments:
        if not seg.words:
            continue
        for w in seg.words:
            txt = w.word.strip()
            if not txt:
                continue
            words.append({"start": float(w.start), "end": float(w.end), "word": txt})

    print(f"[transcribe] {len(words)} words over {info.duration:.0f}s")
    # caller is responsible for deleting wav (reused for audio-energy detection)
    return words, float(info.duration), wav

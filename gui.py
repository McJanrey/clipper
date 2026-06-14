#!/usr/bin/env python
"""Clipper desktop GUI.

A thin tkinter front-end. The heavy pipeline (faster-whisper + CUDA + ffmpeg)
is NOT bundled into this exe. On first launch it bootstraps a private runtime in
%LOCALAPPDATA%\\Clipper using the bundled uv.exe:
  - provisions Python 3.13
  - installs faster-whisper + NVIDIA CUDA wheels
  - fetches a static ffmpeg if none is on PATH
Subsequent runs just drive that runtime.
"""
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import urllib.request
import zipfile
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

APP = "Clipper"
APPDATA = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), APP)
RUNTIME = os.path.join(APPDATA, "runtime")
APPSRC = os.path.join(APPDATA, "app")
TOOLS = os.path.join(APPDATA, "tools")
PYEXE = os.path.join(RUNTIME, "Scripts", "python.exe")
CLIP_PY = os.path.join(APPSRC, "clip.py")
APP_PY = os.path.join(APPSRC, "app.py")

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
FFMPEG_ZIP = (
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
    "ffmpeg-master-latest-win64-gpl.zip"
)
PIP_PKGS = [
    "faster-whisper",
    "nvidia-cublas-cu12",
    "nvidia-cudnn-cu12",
    "nvidia-cuda-runtime-cu12",
    "yt-dlp",
    "numpy",
    "fastapi",
    "uvicorn",
    "pywebview",
]
APP_VERSION = "1.6.0"  # bump on every release so installs re-sync source + deps
STAMP = os.path.join(APPSRC, ".version")


def is_frozen() -> bool:
    return hasattr(sys, "_MEIPASS")


def resource_path(rel: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


def installed_version() -> str:
    try:
        with open(STAMP, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def sync_after_update(uv_path, log):
    """When a new exe runs over an existing install, refresh the copied app
    source and pick up any newly-added pip packages (e.g. yt-dlp in 1.1)."""
    _copy_app_source(log)
    if os.path.isfile(PYEXE):
        log("updating dependencies for new version...")
        _stream([uv_path, "pip", "install", "--python", PYEXE, *PIP_PKGS], log)
    with open(STAMP, "w", encoding="utf-8") as f:
        f.write(APP_VERSION)
    log(f"updated to {APP_VERSION}")


def child_env() -> dict:
    """Env for child processes, with our ffmpeg dir prepended to PATH."""
    env = os.environ.copy()
    if os.path.isdir(TOOLS):
        env["PATH"] = TOOLS + os.pathsep + env.get("PATH", "")
    return env


def ffmpeg_ready() -> bool:
    return shutil.which("ffmpeg") is not None or os.path.isfile(
        os.path.join(TOOLS, "ffmpeg.exe")
    )


def runtime_ready() -> bool:
    return os.path.isfile(PYEXE) and os.path.isfile(CLIP_PY)


# --------------------------------------------------------------------------- #
# bootstrap (runs in a worker thread; logs via callback)                      #
# --------------------------------------------------------------------------- #
def _stream(cmd, log, env=None):
    log("$ " + " ".join(str(c) for c in cmd))
    p = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=env or os.environ.copy(),
        creationflags=NO_WINDOW,
    )
    for line in p.stdout:
        log(line.rstrip())
    p.wait()
    return p.returncode


def _copy_app_source(log):
    os.makedirs(APPSRC, exist_ok=True)
    for sub in ("clipper", "web"):
        dst = os.path.join(APPSRC, sub)
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        shutil.copytree(resource_path(sub), dst)
    shutil.copy2(resource_path("clip.py"), CLIP_PY)
    shutil.copy2(resource_path("app.py"), APP_PY)
    log("app source copied")


def _ensure_ffmpeg(log):
    if ffmpeg_ready():
        log("ffmpeg: found")
        return
    log("ffmpeg: downloading static build (one-time)...")
    os.makedirs(TOOLS, exist_ok=True)
    zip_path = os.path.join(TOOLS, "ffmpeg.zip")
    urllib.request.urlretrieve(FFMPEG_ZIP, zip_path)
    with zipfile.ZipFile(zip_path) as z:
        for member in z.namelist():
            base = os.path.basename(member)
            if base.lower() in ("ffmpeg.exe", "ffprobe.exe"):
                with z.open(member) as src, open(
                    os.path.join(TOOLS, base), "wb"
                ) as out:
                    shutil.copyfileobj(src, out)
    os.remove(zip_path)
    log("ffmpeg: installed")


def bootstrap(uv_path, log):
    log("=== first-time setup (a few minutes, ~1GB download) ===")
    os.makedirs(APPDATA, exist_ok=True)
    _copy_app_source(log)

    if not os.path.isfile(PYEXE):
        log("creating Python 3.13 runtime via uv...")
        if _stream([uv_path, "venv", RUNTIME, "--python", "3.13"], log) != 0:
            raise RuntimeError("uv venv failed")

    log("installing whisper + CUDA wheels (big download)...")
    if _stream([uv_path, "pip", "install", "--python", PYEXE, *PIP_PKGS], log) != 0:
        raise RuntimeError("pip install failed")

    _ensure_ffmpeg(log)
    with open(STAMP, "w", encoding="utf-8") as f:
        f.write(APP_VERSION)
    log("=== setup complete ===")


# --------------------------------------------------------------------------- #
# GUI                                                                          #
# --------------------------------------------------------------------------- #
class ClipperGUI:
    def __init__(self, root):
        self.root = root
        self.uv = resource_path(os.path.join("vendor", "uv.exe"))
        if not os.path.isfile(self.uv):
            self.uv = shutil.which("uv") or "uv"
        self.q = queue.Queue()
        self.busy = False
        self._build()
        self.root.after(100, self._pump)
        self._check_ready()

    def _build(self):
        self.root.title("Clipper — local Opus Clip")
        self.root.geometry("760x620")
        self.root.minsize(680, 540)
        pad = {"padx": 8, "pady": 4}

        top = ttk.Frame(self.root)
        top.pack(fill="x", **pad)
        ttk.Label(top, text="Video file or URL:").grid(row=0, column=0, sticky="w")
        self.src = tk.StringVar()
        ttk.Entry(top, textvariable=self.src, width=60).grid(
            row=0, column=1, sticky="ew", padx=4
        )
        ttk.Button(top, text="Browse…", command=self._browse).grid(row=0, column=2)
        ttk.Label(
            top, text="Paste a YouTube / Twitch / TikTok link, or browse to a file.",
            foreground="#7a8694",
        ).grid(row=1, column=1, sticky="w", padx=4)
        top.columnconfigure(1, weight=1)

        opt = ttk.LabelFrame(self.root, text="Options")
        opt.pack(fill="x", **pad)
        ttk.Label(opt, text="Clips:").grid(row=0, column=0, sticky="w", padx=4, pady=4)
        self.clips = tk.IntVar(value=6)
        ttk.Spinbox(opt, from_=1, to=30, textvariable=self.clips, width=5).grid(
            row=0, column=1, sticky="w"
        )
        ttk.Label(opt, text="Whisper:").grid(row=0, column=2, sticky="w", padx=4)
        self.model = tk.StringVar(value="base")
        ttk.Combobox(
            opt,
            textvariable=self.model,
            values=["tiny", "base", "small", "medium"],
            width=8,
            state="readonly",
        ).grid(row=0, column=3, sticky="w")
        ttk.Label(opt, text="LLM model:").grid(row=0, column=4, sticky="w", padx=4)
        self.llm = tk.StringVar(value="llama3.1:8b")
        ttk.Entry(opt, textvariable=self.llm, width=14).grid(row=0, column=5, sticky="w")
        self.nvenc = tk.BooleanVar(value=False)
        ttk.Checkbutton(opt, text="GPU encode (nvenc)", variable=self.nvenc).grid(
            row=0, column=6, sticky="w", padx=8
        )

        ttk.Label(opt, text="Trim (URL):").grid(row=1, column=0, sticky="w", padx=4, pady=4)
        self.trim = tk.StringVar()
        ttk.Entry(opt, textvariable=self.trim, width=18).grid(row=1, column=1, columnspan=2, sticky="w")
        ttk.Label(opt, text="mm:ss-mm:ss", foreground="#7a8694").grid(row=1, column=3, sticky="w")
        self.title_on = tk.BooleanVar(value=True)
        ttk.Checkbutton(opt, text="Burn hook title", variable=self.title_on).grid(
            row=1, column=5, columnspan=2, sticky="w", padx=8
        )

        bar = ttk.Frame(self.root)
        bar.pack(fill="x", **pad)
        self.run_btn = ttk.Button(bar, text="Make Clips", command=self._on_run)
        self.run_btn.pack(side="left")
        self.web_btn = ttk.Button(bar, text="🚀 Open Clipper App", command=self._open_app)
        self.web_btn.pack(side="left", padx=6)
        self.setup_btn = ttk.Button(bar, text="Run First-Time Setup", command=self._on_setup)
        self.open_btn = ttk.Button(bar, text="Open Output Folder", command=self._open_out, state="disabled")
        self.open_btn.pack(side="right")
        self.status = tk.StringVar(value="…")
        ttk.Label(bar, textvariable=self.status).pack(side="left", padx=12)

        self.prog = ttk.Progressbar(self.root, mode="indeterminate")
        self.prog.pack(fill="x", **pad)

        self.log = tk.Text(self.root, height=20, wrap="word", state="disabled",
                           bg="#101418", fg="#cdd6e0", insertbackground="#cdd6e0")
        self.log.pack(fill="both", expand=True, **pad)
        self.out_dir = None

    # -- helpers -----------------------------------------------------------
    def _browse(self):
        f = filedialog.askopenfilename(
            title="Pick a video",
            filetypes=[("Video", "*.mp4 *.mkv *.mov *.webm *.avi"), ("All", "*.*")],
        )
        if f:
            self.src.set(f)

    def log_line(self, s):
        self.q.put(s)

    def _pump(self):
        try:
            while True:
                s = self.q.get_nowait()
                self.log.configure(state="normal")
                self.log.insert("end", s + "\n")
                self.log.see("end")
                self.log.configure(state="disabled")
        except queue.Empty:
            pass
        self.root.after(100, self._pump)

    def _set_busy(self, on, status=None):
        self.busy = on
        if status:
            self.status.set(status)
        state = "disabled" if on else "normal"
        self.run_btn.configure(state=state)
        self.setup_btn.configure(state=state)
        if on:
            self.prog.start(12)
        else:
            self.prog.stop()

    def _check_ready(self):
        if runtime_ready():
            self.setup_btn.pack_forget()
            if is_frozen() and installed_version() != APP_VERSION:
                self._auto_sync()
            else:
                self.status.set("Ready")
                self.root.after(500, self._auto_open_once)
        else:
            self.status.set("First-time setup required")
            self.run_btn.configure(state="disabled")
            self.setup_btn.pack(side="left", padx=6)

    def _auto_sync(self):
        """New exe over an existing install -> refresh source + deps quietly."""
        self._set_busy(True, f"Updating to {APP_VERSION}…")
        self.log_line(f"New version {APP_VERSION} detected — updating install…")

        def work():
            try:
                sync_after_update(self.uv, self.log_line)
            except Exception as e:  # noqa: BLE001
                self.log_line(f"update failed: {e}")
            self.root.after(0, lambda: self._set_busy(False, "Ready"))
            self.root.after(500, self._auto_open_once)

        threading.Thread(target=work, daemon=True).start()

    def _auto_open_once(self):
        if not getattr(self, "_app", None):
            self._open_app()

    # -- actions -----------------------------------------------------------
    def _on_setup(self):
        if self.busy:
            return
        self._set_busy(True, "Setting up…")

        def work():
            try:
                bootstrap(self.uv, self.log_line)
                self.root.after(0, self._setup_done, True, None)
            except Exception as e:  # noqa: BLE001
                self.root.after(0, self._setup_done, False, str(e))

        threading.Thread(target=work, daemon=True).start()

    def _setup_done(self, ok, err):
        self._set_busy(False, "Ready" if ok else "Setup failed")
        if ok:
            self.run_btn.configure(state="normal")
            self.setup_btn.pack_forget()
            messagebox.showinfo(APP, "Setup complete. You can make clips now.")
        else:
            messagebox.showerror(APP, f"Setup failed:\n{err}")

    def _on_run(self):
        if self.busy:
            return
        src = self.src.get().strip().strip('"')
        is_link = src.lower().startswith(("http://", "https://", "www."))
        if not src or (not is_link and not os.path.isfile(src)):
            messagebox.showwarning(APP, "Pick a valid video file or paste a URL first.")
            return
        if not runtime_ready():
            messagebox.showwarning(APP, "Run first-time setup first.")
            return
        if shutil.which("ollama") is None:
            if not messagebox.askyesno(
                APP,
                "Ollama not detected. The clip picker needs it.\n\n"
                "Install from https://ollama.com/download then pull a model "
                "(e.g. 'ollama pull qwen3.6').\n\nContinue anyway?",
            ):
                return

        self.out_dir = None
        self._total = 0
        self._rendered = 0
        self.open_btn.configure(state="disabled")
        self._set_busy(True, "Downloading…" if is_link else "Making clips…")

        cmd = [
            PYEXE, CLIP_PY, src,
            "--clips", str(self.clips.get()),
            "--model", self.model.get(),
            "--llm-model", self.llm.get().strip() or "qwen3.6",
        ]
        if not is_link:
            # for local files put clips next to the source; URLs land in ~/Videos/Clipper
            out = os.path.join(os.path.dirname(src), "clips",
                               os.path.splitext(os.path.basename(src))[0])
            cmd += ["--out", out]
            self.out_dir = out
        if is_link and self.trim.get().strip():
            cmd += ["--section", self.trim.get().strip()]
        if not self.title_on.get():
            cmd.append("--no-title")
        if self.nvenc.get():
            cmd.append("--nvenc")

        def work():
            env = child_env()
            env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
            try:
                code = _stream(cmd, self._on_log, env=env)
                self.root.after(0, self._run_done, code)
            except Exception as e:  # noqa: BLE001
                self.log_line(f"ERROR: {e}")
                self.root.after(0, self._run_done, 1)

        threading.Thread(target=work, daemon=True).start()

    def _on_log(self, line):
        # clip.py prints OUTDIR=<abs path> at the end; use it to enable Open Folder
        if line.startswith("OUTDIR="):
            self.out_dir = line[len("OUTDIR="):].strip()
            return
        self.log_line(line)
        self._update_stage(line)

    def _update_stage(self, line):
        """Translate clip.py's log markers into a live status label."""
        st = None
        if "[fetch] downloading" in line:
            st = "Downloading video…"
        elif "[fetch] saved" in line:
            st = "Download complete"
        elif "loading whisper" in line:
            st = "Transcribing audio…"
        elif line.startswith("[pick] window"):
            st = "Finding viral moments…"
        elif "clips selected" in line:
            m = re.search(r"\[pick\] (\d+) clips selected", line)
            if m:
                self._total = int(m.group(1))
                st = f"Found {self._total} clips — rendering…"
        elif line.startswith("[render]"):
            self._rendered += 1
            st = f"Rendering clip {self._rendered}/{self._total or '?'}…"
        if st:
            self.root.after(0, self.status.set, st)

    def _run_done(self, code):
        ok = code == 0
        n = self._rendered
        self._set_busy(False, f"Done — {n} clips" if ok else "Failed")
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK if ok else winsound.MB_ICONHAND)
        except Exception:  # noqa: BLE001
            pass
        if ok and self.out_dir and os.path.isdir(self.out_dir):
            self.open_btn.configure(state="normal")
            if messagebox.askyesno(APP, f"Done — {n} clips saved to:\n{self.out_dir}\n\nOpen the folder now?"):
                self._open_out()
        elif not ok:
            messagebox.showerror(APP, "Clip job failed — see the log.")

    def _open_out(self):
        if self.out_dir and os.path.isdir(self.out_dir):
            os.startfile(self.out_dir)  # noqa: S606

    def _open_app(self):
        if not runtime_ready():
            messagebox.showwarning(APP, "Run first-time setup first.")
            return
        if getattr(self, "_app", None) and self._app.poll() is None:
            self.status.set("Clipper app already open")
            return
        if not os.path.isfile(APP_PY):
            messagebox.showerror(APP, "App not installed in this build.")
            return
        env = child_env()
        env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
        self.log_line("launching Clipper app (native window)…")
        self.status.set("Starting Clipper app…")
        self._app = subprocess.Popen([PYEXE, APP_PY], cwd=APPSRC, env=env,
                                     creationflags=NO_WINDOW)


def main():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista")
    except tk.TclError:
        pass
    ClipperGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()

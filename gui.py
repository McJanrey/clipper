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
import time
import urllib.request
import zipfile
import tkinter as tk
from tkinter import ttk

APP = "Clipper"
APPDATA = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), APP)
RUNTIME = os.path.join(APPDATA, "runtime")
APPSRC = os.path.join(APPDATA, "app")
TOOLS = os.path.join(APPDATA, "tools")
PYEXE = os.path.join(RUNTIME, "Scripts", "python.exe")
CLIP_PY = os.path.join(APPSRC, "clip.py")
APP_PY = os.path.join(APPSRC, "app.py")
APP_PORT_FILE = os.path.join(APPDATA, "app.port")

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
APP_VERSION = "1.9.2"  # bump on every release so installs re-sync source + deps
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
SETUP_LOG = os.path.join(APPDATA, "setup.log")


def _stream(cmd, log, env=None):
    """Run cmd, echo output to log + setup.log. Returns (returncode, last output line)."""
    log("$ " + " ".join(str(c) for c in cmd))
    os.makedirs(APPDATA, exist_ok=True)
    last = ""
    p = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=env or os.environ.copy(),
        creationflags=NO_WINDOW,
    )
    with open(SETUP_LOG, "a", encoding="utf-8") as f:
        f.write("$ " + " ".join(str(c) for c in cmd) + "\n")
        for line in p.stdout:
            line = line.rstrip()
            f.write(line + "\n")
            log(line)
            if line.strip():
                last = line.strip()
    p.wait()
    return p.returncode, last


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


PYTHONS = os.path.join(APPDATA, "python")


def _real_python(root):
    """Newest cpython-3.13.N dir under root that is a real folder (not uv's junction)."""
    found = []
    for name in os.listdir(root) if os.path.isdir(root) else []:
        m = re.fullmatch(r"cpython-3\.13\.(\d+)-windows-x86_64-none", name)
        path = os.path.join(root, name)
        exe = os.path.join(path, "python.exe")
        if m and os.path.isfile(exe) and not os.path.islink(path) and not _is_junction(path):
            found.append((int(m.group(1)), exe))
    return max(found)[1] if found else None


def _is_junction(path):
    try:
        return os.path.isjunction(path)  # 3.12+
    except AttributeError:
        return os.path.realpath(path) != os.path.abspath(path)


def _install_python(uv_path, log):
    """uv-managed CPython 3.13 in our own folder; returns the real python.exe path."""
    env = os.environ.copy()
    env["UV_PYTHON_INSTALL_DIR"] = PYTHONS
    rc, last = _stream(
        [uv_path, "python", "install", "3.13", "--no-bin", "--no-registry"], log, env
    )
    exe = _real_python(PYTHONS)
    if not exe:
        raise RuntimeError(f"python install failed: {last} (full log: {SETUP_LOG})")
    return exe


def bootstrap(uv_path, log):
    log("=== first-time setup (a few minutes, ~1GB download) ===")
    os.makedirs(APPDATA, exist_ok=True)
    _copy_app_source(log)

    if not os.path.isfile(PYEXE):
        log("creating Python 3.13 runtime via uv...")
        # A half-built runtime from an interrupted first run makes uv refuse
        # ("A directory already exists"); no python.exe means it is ours and broken.
        if os.path.isdir(RUNTIME):
            shutil.rmtree(RUNTIME, ignore_errors=True)
        base = _install_python(uv_path, log)
        # venv from the real interpreter path. uv's own `uv venv` goes through its
        # cpython-3.13-... junction, which Windows Redirection Guard can block
        # ("untrusted mount point", os error 448) and then the venv can't start.
        rc, last = _stream([base, "-m", "venv", "--without-pip", RUNTIME], log)
        if rc != 0:
            raise RuntimeError(f"venv failed: {last} (full log: {SETUP_LOG})")

    log("installing whisper + CUDA wheels (big download)...")
    rc, last = _stream([uv_path, "pip", "install", "--python", PYEXE, *PIP_PKGS], log)
    if rc != 0:
        raise RuntimeError(f"pip install failed: {last} (full log: {SETUP_LOG})")

    _ensure_ffmpeg(log)
    with open(STAMP, "w", encoding="utf-8") as f:
        f.write(APP_VERSION)
    log("=== setup complete ===")


# --------------------------------------------------------------------------- #
# GUI                                                                          #
# --------------------------------------------------------------------------- #
class Splash:
    """Tiny boot window. Runs first-time setup / update if needed, launches the
    native app window, then closes itself. No buttons — the app IS the webview."""

    def __init__(self, root):
        self.root = root
        self.uv = resource_path(os.path.join("vendor", "uv.exe"))
        if not os.path.isfile(self.uv):
            self.uv = shutil.which("uv") or "uv"
        self.q = queue.Queue()
        self._build()
        self.root.after(100, self._pump)
        threading.Thread(target=self._boot, daemon=True).start()

    def _build(self):
        self.root.title("Clipper")
        self.root.configure(bg="#0a0b0d")
        self.root.resizable(False, False)
        w, h = 440, 240
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

        tk.Label(self.root, text="Clipper", bg="#0a0b0d", fg="#1ee07a",
                 font=("Segoe UI", 28, "bold")).pack(pady=(34, 2))
        tk.Label(self.root, text=f"v{APP_VERSION}", bg="#0a0b0d", fg="#5a6472",
                 font=("Segoe UI", 9)).pack()

        self.status = tk.StringVar(value="Starting…")
        tk.Label(self.root, textvariable=self.status, bg="#0a0b0d", fg="#cdd6e0",
                 font=("Segoe UI", 10), wraplength=420).pack(pady=(16, 6))
        self.prog = ttk.Progressbar(self.root, mode="indeterminate", length=320)
        self.prog.pack()
        self.prog.start(12)
        self.detail = tk.StringVar(value="")
        tk.Label(self.root, textvariable=self.detail, bg="#0a0b0d", fg="#5a6472",
                 font=("Consolas", 8)).pack(pady=(8, 0))

    def log(self, s):
        self.q.put(str(s))

    def _pump(self):
        last = None
        try:
            while True:
                last = self.q.get_nowait()
        except queue.Empty:
            pass
        if last is not None:
            self.detail.set(last[-60:])
        self.root.after(120, self._pump)

    def _set(self, s):
        self.root.after(0, self.status.set, s)

    def _boot(self):
        try:
            if not runtime_ready():
                self._set("Setting up Clipper (one-time, ~1 GB)…")
                bootstrap(self.uv, self.log)
            elif is_frozen() and installed_version() != APP_VERSION:
                self._set(f"Updating to v{APP_VERSION}…")
                sync_after_update(self.uv, self.log)

            self._set("Starting Clipper…")
            self._launch_app()
            if self._wait_app(60):
                self.root.after(300, self.root.destroy)  # app window is up
            else:
                self._set("Couldn't start the app — check Ollama / GPU")
                self.prog.stop()
        except Exception as e:  # noqa: BLE001
            self._set(f"Setup failed: {e}")
            self.log(str(e))
            self.prog.stop()

    def _launch_app(self):
        try:
            os.remove(APP_PORT_FILE)
        except OSError:
            pass
        env = child_env()
        env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
        if is_frozen():  # tells the app it is the installed one, so it may update itself (clipper/updater.py)
            env["CLIPPER_INSTALL_DIR"] = os.path.dirname(sys.executable)
        subprocess.Popen([PYEXE, APP_PY], cwd=APPSRC, env=env, creationflags=NO_WINDOW)

    def _wait_app(self, timeout):
        """Wait until the native app writes its port and the server answers."""
        end = time.time() + timeout
        while time.time() < end:
            try:
                with open(APP_PORT_FILE, encoding="utf-8") as f:
                    port = int(f.read().strip())
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/version", timeout=1)
                return True
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        return False


def main():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista")
    except tk.TclError:
        pass
    Splash(root)
    root.mainloop()


if __name__ == "__main__":
    main()

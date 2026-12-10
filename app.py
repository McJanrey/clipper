#!/usr/bin/env python
"""Clipper native app.

Runs inside the provisioned runtime. On launch it:
  1. starts the Ollama server if it isn't running,
  2. starts the FastAPI backend on a free local port (bound to 127.0.0.1),
  3. opens the web UI in a NATIVE desktop window (pywebview) — no browser,
     no visible localhost address bar.
"""
import os
import socket
import sys
import threading
import time
import urllib.request

# make sure clipper/ and web/ are importable when launched by path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# pythonw (the desktop shortcut) has no console: stdout/stderr are None and uvicorn's
# logger crashes on sys.stdout.isatty(), so the server never starts. Log to a file instead.
if sys.stdout is None or sys.stderr is None:
    _log_dir = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Clipper")
    os.makedirs(_log_dir, exist_ok=True)
    _log = open(os.path.join(_log_dir, "app.log"), "w", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or _log
    sys.stderr = sys.stderr or _log

if os.name == "nt":
    import subprocess as _sp

    # Chocolatey's ffmpeg.exe in chocolatey\bin is a launcher that opens the real ffmpeg in its own
    # console window (it popped up and stole focus on every render/recording). Put the real binary first.
    _real_ff = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "chocolatey", "lib", "ffmpeg", "tools", "ffmpeg", "bin")
    if os.path.isfile(os.path.join(_real_ff, "ffmpeg.exe")):
        os.environ["PATH"] = _real_ff + os.pathsep + os.environ.get("PATH", "")

    # Every child process (ffmpeg, yt-dlp, clip.py, streamlink) starts without a visible console;
    # their own children inherit that hidden console. Callers that pass creationflags keep theirs.
    _NO_WINDOW = 0x08000000
    _popen_init = _sp.Popen.__init__

    # pythonw.exe children (yt-dlp, clip.py, streamlink) have NO console, so the ffmpeg they start gets a
    # new visible one. python.exe + CREATE_NO_WINDOW gives them a hidden console their children share.
    _pyw = sys.executable if sys.executable.lower().endswith("pythonw.exe") else None
    _py = _pyw[:-len("pythonw.exe")] + "python.exe" if _pyw else None

    def _hidden_popen(self, *a, **kw):
        if not kw.get("creationflags"):
            kw["creationflags"] = _NO_WINDOW
        args = a[0] if a else kw.get("args")
        if _py and isinstance(args, list) and args and args[0] == _pyw and os.path.isfile(_py):
            args = [_py] + args[1:]
            a = (args,) + a[1:] if a else a
            if "args" in kw:
                kw["args"] = args
        _popen_init(self, *a, **kw)

    _sp.Popen.__init__ = _hidden_popen


def _free_port(preferred=8801):
    for port in range(preferred, preferred + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return preferred


def _wait_up(url, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=1)
            return True
        except Exception:  # noqa: BLE001
            time.sleep(0.3)
    return False


class Api:
    """Exposed to the page as window.pywebview.api: a native file picker (browsers hide real paths)."""

    def pick_file(self, kind="video"):
        import webview
        types = {"video": ("Video files (*.mp4;*.mkv;*.mov;*.webm;*.avi;*.ts)", "All files (*.*)"),
                 "image": ("Images (*.png;*.jpg;*.jpeg;*.webp)",)}.get(kind, ("All files (*.*)",))
        mode = webview.FileDialog.OPEN if hasattr(webview, "FileDialog") else webview.OPEN_DIALOG
        res = webview.windows[0].create_file_dialog(mode, allow_multiple=False, file_types=types)
        return res[0] if res else ""


def _already_running(port_file):
    """A Clipper already up (e.g. started hidden at boot)? Ask it to show its window and say so."""
    try:
        with open(port_file, encoding="utf-8") as f:
            port = int(f.read().strip())
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/app/show", method="POST")
        return urllib.request.urlopen(req, timeout=2).status == 200
    except (OSError, ValueError):
        return False


def main():
    from clipper.pick import ensure_ollama
    from clipper.version import VERSION

    hidden = "--tray" in sys.argv  # Windows startup launch: go straight to the tray
    port_file = os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Clipper", "app.port")
    if _already_running(port_file):
        return
    print(f"[app] Clipper {VERSION} starting…")
    ensure_ollama()  # start the LLM brain if it's down

    port = _free_port()
    os.environ["CLIPPER_PORT"] = str(port)
    # hand the port to the launcher splash so it knows when we're up
    try:
        os.makedirs(os.path.dirname(port_file), exist_ok=True)
        with open(port_file, "w", encoding="utf-8") as f:
            f.write(str(port))
    except OSError:
        pass

    import uvicorn
    from web.server import app as fastapi_app

    def serve():
        uvicorn.run(fastapi_app, host="127.0.0.1", port=port, log_level="warning")

    threading.Thread(target=serve, daemon=True).start()

    if not _wait_up(f"http://127.0.0.1:{port}/", 20):
        print("[app] server failed to start")
        sys.exit(1)

    import webview
    # off by default in pywebview: clip/caption downloads did nothing. On = native "Save as" dialog.
    webview.settings["ALLOW_DOWNLOADS"] = True
    win = webview.create_window(
        f"Clipper {VERSION}",
        f"http://127.0.0.1:{port}/",
        width=1320, height=880, min_size=(1100, 700), js_api=Api(), background_color="#08090a", hidden=hidden,
    )

    def show():
        win.show()
        win.restore()

    fastapi_app.add_api_route("/api/app/show", lambda: show() or {"ok": True}, methods=["POST"])
    tray = None
    if os.name == "nt":
        from clipper.tray import Tray
        tray = Tray(f"Clipper {VERSION}", os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "clipper.ico"),
                    on_open=show, on_quit=win.destroy)
        tray.start()
        win.events.minimized += win.hide  # minimize = hide to the tray; the X button still quits
    webview.start()  # blocks until the window is closed
    if tray:
        tray._remove()  # no ghost icon left in the tray after quitting


if __name__ == "__main__":
    main()

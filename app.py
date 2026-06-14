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


def main():
    from clipper.pick import ensure_ollama
    from clipper.version import VERSION

    print(f"[app] Clipper {VERSION} starting…")
    ensure_ollama()  # start the LLM brain if it's down

    port = _free_port()
    os.environ["CLIPPER_PORT"] = str(port)
    # hand the port to the launcher splash so it knows when we're up
    port_file = os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Clipper", "app.port")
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
    webview.create_window(
        f"Clipper {VERSION}",
        f"http://127.0.0.1:{port}/",
        width=1320, height=880, min_size=(960, 640),
    )
    webview.start()  # blocks until the window is closed


if __name__ == "__main__":
    main()

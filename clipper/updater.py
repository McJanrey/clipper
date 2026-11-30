"""In-app updates from GitHub releases (StandBy GFX's way): the release's Clipper-Setup.exe is downloaded,
checked against GitHub's sha256 digest and run silently; it replaces the program files, keeps user data
(clips, settings, YouTube token, the provisioned runtime all live outside the install dir) and reopens Clipper.
Only the installed app updates itself; a source checkout is told to git pull.
"""
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .version import REPO, VERSION

ASSET = "Clipper-Setup.exe"
SOURCE_MSG = "You are running Clipper from source. Update with git pull, or install the release."
BUSY_MSG = "Finish or stop the live recordings first"
log = logging.getLogger("clipper")
before_exit = []   # cleanup run just before the app exits for the installer (os._exit skips finally blocks)
busy = lambda: ""  # noqa: E731  hook: the server sets it; returns a reason string while a recording or job runs

_token = None
_cache = {"t": 0.0, "info": None}
_lock = threading.Lock()
_state = {"state": "idle", "done": 0, "total": 0, "error": ""}   # idle | downloading | installing | error
CACHE_S = 3600


class UpdateError(Exception):
    """A refusal or failure whose message is shown to the user as is."""


def parse(v):
    nums = re.findall(r"\d+", (v or "").lstrip("vV"))
    return tuple(int(n) for n in nums[:3]) if nums else None


def newer(latest, installed):
    lt, it = parse(latest), parse(installed)
    return lt is not None and (it is None or lt > it)


def installed():
    """True for the app started by the installed Clipper.exe launcher (it sets CLIPPER_INSTALL_DIR)."""
    d = os.environ.get("CLIPPER_INSTALL_DIR")
    return bool(d) and os.path.isdir(d)


def token():
    """GitHub login for the private repo: GITHUB_TOKEN / GH_TOKEN, else the gh CLI's. None = public only."""
    global _token
    if _token is None:
        _token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
        if not _token:
            try:
                _token = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10,
                                        creationflags=0x08000000 if os.name == "nt" else 0).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                _token = ""
    return _token or None


def _request(url, accept="application/vnd.github+json"):
    req = urllib.request.Request(url, headers={"User-Agent": "clipper-updater", "Accept": accept})
    if token() and url.startswith("https://api.github.com/"):
        req.add_unredirected_header("Authorization", "Bearer " + token())   # never forwarded to the storage link
    return req


def _get_json(url):
    with urllib.request.urlopen(_request(url), timeout=15) as r:
        return json.loads(r.read())


def _notes(body):
    """Release body as plain text: drop markdown marks, keep the lines."""
    t = re.sub(r"```|`|\*\*|__|^#+\s*", "", body or "", flags=re.M)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    return t.strip()[:4000]


def check(force=False):
    """Latest release vs this build. Cached an hour. Raises UpdateError with a message fit to show."""
    with _lock:
        if not force and _cache["info"] and time.time() - _cache["t"] < CACHE_S:
            return _cache["info"]
        try:
            rel = _get_json(f"https://api.github.com/repos/{REPO}/releases/latest")
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):
                raise UpdateError("GitHub refused the update check (the repo is private). "
                                  "Run gh auth login, or set GITHUB_TOKEN.") from e
            raise UpdateError(f"GitHub answered {e.code} to the update check") from e
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            raise UpdateError("Couldn't reach GitHub to check for updates") from e
        except ValueError as e:
            raise UpdateError("GitHub sent something unreadable") from e
        z = next((a for a in rel.get("assets") or [] if a.get("name") == ASSET), None)
        latest = (rel.get("tag_name") or "").lstrip("vV")
        digest = (z or {}).get("digest") or ""
        info = {"current": VERSION, "version": latest, "update": bool(z) and newer(latest, VERSION),
                "url": z and (z.get("url") or z.get("browser_download_url")), "size": z and z.get("size"),
                "checksum": digest.split(":", 1)[1] if digest.startswith("sha256:") else None,
                "notes": _notes(rel.get("body")), "has_installer": bool(z)}
        _cache.update(t=time.time(), info=info)
        return info


def download(url, dest, expected, size=None, progress=None):
    if not expected:
        raise UpdateError("The release has no checksum, so it was not downloaded")
    h, done, part = hashlib.sha256(), 0, dest + ".part"
    try:
        with urllib.request.urlopen(_request(url, "application/octet-stream"), timeout=60) as r, open(part, "wb") as f:
            total = size or int(r.headers.get("Content-Length") or 0)
            while chunk := r.read(1 << 16):
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        if (size and done != size) or h.hexdigest() != expected.lower():
            raise UpdateError("The download doesn't match the release, so it was not installed")
        os.replace(part, dest)
        return dest
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(f"The download failed: {e}") from e
    finally:
        if os.path.exists(part):
            os.remove(part)


def _refuse():
    """Raise UpdateError if installing now is not allowed."""
    if not installed():
        raise UpdateError(SOURCE_MSG)
    why = busy()
    if why:
        raise UpdateError(why if isinstance(why, str) else BUSY_MSG)


def install(info, progress=None):
    """Download, verify, hand over to the installer, then exit the app. Raises UpdateError."""
    _refuse()
    if not info or not info.get("update"):
        raise UpdateError("No update")
    tmp = Path(tempfile.gettempdir(), "clipper-update")
    tmp.mkdir(exist_ok=True)
    setup = download(info["url"], str(tmp / f"Clipper-Setup-{info['version']}.exe"), info["checksum"],
                     info.get("size"), progress)
    _refuse()   # the download can take minutes: a recording may have started meanwhile
    args = [setup, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"]   # same AppId: Inno reuses the existing install dir
    _state.update(state="installing")
    flags = 0x08 | 0x200   # detached + new process group: outlives this app
    try:
        subprocess.Popen(args, creationflags=flags | 0x01000000, close_fds=True)   # + out of the job object
    except OSError:
        subprocess.Popen(args, creationflags=flags, close_fds=True)
    threading.Timer(1.5, exit_now).start()   # let the page get its answer; the installer reopens Clipper


def exit_now():
    for f in before_exit:
        try:
            f()
        except Exception:  # noqa: BLE001
            log.exception("Cleanup before the update failed")
    os._exit(0)


def progress():
    return dict(_state)


def begin():
    """Start the update in a thread. Refusals raise UpdateError so the endpoint can answer 409."""
    _refuse()
    info = check()
    if not info["update"]:
        raise UpdateError("Clipper is up to date" if info["has_installer"] else "The latest release has no installer")
    with _lock:
        if _state["state"] in ("downloading", "installing"):
            raise UpdateError("An update is already running")
        _state.update(state="downloading", done=0, total=info.get("size") or 0, error="")

    def work():
        try:
            install(info, lambda d, t: _state.update(done=d, total=t or _state["total"]))
        except UpdateError as e:
            _state.update(state="error", error=str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("Update failed")
            _state.update(state="error", error=f"Update failed: {e}")
    threading.Thread(target=work, daemon=True).start()

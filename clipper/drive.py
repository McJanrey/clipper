"""Mirror finished clips to a Google Drive folder so they can be reviewed on a phone.

Reuses the Google sign-in in ytstats.py (drive.file scope = only files this app creates).
A background worker uploads one clip at a time; failures stay queued and are retried on the
next pass (any new clip, or the hourly tick). A ledger at <sources dir>/drive.json remembers
what was uploaded, the settings, and when the Sunday cleanup last ran.
Sunday (US Eastern) cleanup permanently deletes Clipper's Drive files older than 7 days
unless they are scheduled on YouTube for the future.
"""
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx

from . import projects as PRJ
from . import sources as SRC
from . import ytstats as YTS
from .ytstats import YTError

DEFAULT_FOLDER = "1EkNZSLwyYq5GFY-uW-76cHqSkJ9pWrSA"
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
KEEP_DAYS = 7
NAME_MAX = 120
FOLDER_RE = re.compile(r"^[A-Za-z0-9_-]{10,100}$")
RECONNECT = "Reconnect YouTube to allow Drive backup"

DIR = None                      # sources dir; the server sets it at startup (tests set it per case)
_lock = threading.RLock()       # ledger + queue state
_q = {}                         # clip_file -> item, insertion order = upload order
_state = {"error": None, "worker": None}
_wake = threading.Event()
_run_lock = threading.Lock()    # one upload pass at a time


# ---------- ledger ----------
def _path():
    return os.path.join(str(DIR), "drive.json")


def _load():
    try:
        with open(_path(), encoding="utf-8") as f:
            j = json.load(f)
        j = j if isinstance(j, dict) else {}
    except (OSError, ValueError):
        j = {}
    j.setdefault("files", {})
    j.setdefault("deleted", [])
    return j


def _save(j):
    os.makedirs(str(DIR), exist_ok=True)
    tmp = _path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(j, f, indent=2)
    os.replace(tmp, _path())


def _update(fn):
    with _lock:
        j = _load()
        fn(j)
        _save(j)


OWN_FOLDER = "Clipper clips"


def settings():
    j = _load()
    return {"enabled": j.get("enabled", True) is not False, "folder_id": j.get("folder_id") or DEFAULT_FOLDER}


def save_settings(data):
    """-> (settings, errors)."""
    data = data if isinstance(data, dict) else {}
    cur, upd = settings(), {}
    if "enabled" in data:
        upd["enabled"] = bool(data["enabled"])
    if "folder_id" in data:
        fid = str(data["folder_id"] or "").strip() or DEFAULT_FOLDER
        if not FOLDER_RE.match(fid):
            return None, ["folder_id: paste the id from the Drive folder link"]
        upd["folder_id"] = fid
    _update(lambda j: j.update(upd))
    return {**cur, **upd}, []


# ---------- errors ----------
def _error(r):
    j = YTS._json(r).get("error") or {}
    reasons = {x.get("reason") for x in (j.get("errors") or []) if isinstance(x, dict)} if isinstance(j, dict) else set()
    msg = j.get("message", "") if isinstance(j, dict) else str(j)
    if reasons & {"accessNotConfigured", "SERVICE_DISABLED"} or "has not been used" in msg:
        return YTError("Enable the Google Drive API in the Google Cloud project that owns client_secret.json")
    if reasons & {"storageQuotaExceeded", "quotaExceeded"} and r.status_code == 403:
        return YTError("Google Drive is full. Run the cleanup or free space.")
    if r.status_code == 404:
        return YTError("The Drive folder was not found or Clipper can't add files to it.")
    if r.status_code == 403 and ("insufficient" in msg.lower() or "insufficientPermissions" in reasons):
        return YTError(RECONNECT + ".")
    return YTS._api_error(r, "Google Drive API")


def _call(c, method, url, **kw):
    r = c.request(method, url, headers={"Authorization": f"Bearer {YTS._access_token('drive')}"}, **kw)
    if r.status_code >= 400:
        raise _error(r)
    return r


def _client():
    return httpx.Client(timeout=120, transport=YTS._transport)


def _q_str(s):
    return s.replace("\\", "\\\\").replace("'", "\\'")


# ---------- Drive calls ----------
def find_existing(c, folder, clip_file):
    q = (f"'{_q_str(folder)}' in parents and appProperties has {{ key='clip_file' and value='{_q_str(clip_file)}' }}"
         " and trashed=false")
    r = _call(c, "GET", f"{API}/files", params={"q": q, "fields": "files(id,appProperties)", "pageSize": 1})
    files = YTS._json(r).get("files") or []
    return files[0] if files else None


def set_props(c, file_id, props):
    _call(c, "PATCH", f"{API}/files/{file_id}", params={"fields": "id"}, json={"appProperties": props})


def upload_clip(path, name, folder_id, app_props, c=None):
    """Upload `path` unless a file with the same clip_file property is already in the folder.
    Returns {id, existed}. When it existed and app_props has a scheduled_at, that property is updated."""
    own = c is None
    c = c or _client()
    try:
        old = find_existing(c, folder_id, app_props["clip_file"])
        if old:
            if app_props.get("scheduled_at") and (old.get("appProperties") or {}).get("scheduled_at") != app_props["scheduled_at"]:
                set_props(c, old["id"], {"scheduled_at": app_props["scheduled_at"]})
            return {"id": old["id"], "existed": True}
        total = os.path.getsize(path)
        if not total:
            raise YTError("The clip file is empty.")
        props = {k: str(v) for k, v in app_props.items() if v not in (None, "")}
        r = c.post(
            UPLOAD, params={"uploadType": "resumable", "fields": "id"},
            json={"name": name, "parents": [folder_id], "appProperties": props},
            headers={"Authorization": f"Bearer {YTS._access_token('drive')}", "X-Upload-Content-Length": str(total),
                     "X-Upload-Content-Type": "video/mp4"})
        if r.status_code != 200 or not r.headers.get("Location"):
            raise _error(r)
        res = YTS._upload_chunks(c, r.headers["Location"], path, total, lambda n: None, err=_error, label="Google Drive")
        if not res.get("id"):
            raise YTError("Google Drive did not return a file id.")
        return {"id": res["id"], "existed": False}
    finally:
        if own:
            c.close()


def clip_name(score, title, creator):
    """'<score> - <title> (<creator>).mp4', safe characters, at most NAME_MAX chars."""
    def clean(s):
        return " ".join(re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", str(s or "")).split())
    head, tail = f"{int(round(float(score or 0)))} - ", f" ({clean(creator) or 'clip'}).mp4"
    title = clean(title) or "Clip"
    room = max(8, NAME_MAX - len(head) - len(tail))
    return head + title[:room].rstrip() + tail


# ---------- what to upload ----------
def _items(jobs_dir, pid, scheduled=None):
    """Upload items for a project's clips: the 9:16 mp4 only. `scheduled` = {fname: iso} marks publish times."""
    pdir = PRJ.project_dir(str(jobs_dir), pid)
    if not pdir:
        return []
    try:
        meta = json.loads(open(os.path.join(pdir, "meta.json"), encoding="utf-8").read())
    except (OSError, ValueError):
        meta = {}
    out = []
    for e in PRJ.load_clips(pdir):
        fn = (e.get("files") or {}).get("9:16") or ("" if e.get("files") else e.get("file", ""))
        p = os.path.join(pdir, fn) if fn else ""
        if not fn or not os.path.isfile(p):
            continue
        sched = (scheduled or {}).get(e.get("file")) or (scheduled or {}).get(fn)
        out.append({"clip_file": f"{pid}/{fn}", "path": p,
                    "name": clip_name(e.get("score"), e.get("title"), meta.get("uploader")),
                    "props": {"clipper": "1", "clip_file": f"{pid}/{fn}", "project": pid,
                              "score": int(round(float(e.get("score") or 0))), "scheduled_at": sched or ""},
                    "scheduled_at": sched or ""})
    return out


def _wanted():
    s = settings()
    if not s["enabled"]:
        return False
    if not YTS.status()["can_drive"]:
        _state["error"] = RECONNECT + "."
        return False
    return True


def enqueue(items, force=False):
    """Queue items not already uploaded (a scheduled one is always queued so its publish time is stored)."""
    n = 0
    with _lock:
        led = _load()["files"]
        for it in items:
            ent = led.get(it["clip_file"])
            done = ent and not ent.get("deleted_at")
            skip = ent if not it["scheduled_at"] else (done and ent.get("scheduled_at") == it["scheduled_at"])
            if skip and not force:
                continue
            _q[it["clip_file"]] = {**_q.get(it["clip_file"], {}), **it}
            n += 1
    if n:
        kick()
    return n


def queue_project(jobs_dir, pid):
    """Hook for finished jobs / live merges. Never raises."""
    try:
        if _wanted():
            return enqueue(_items(jobs_dir, pid))
    except Exception as e:  # noqa: BLE001 - a backup problem must not break a clip job
        _state["error"] = str(e)
    return 0


def queue_scheduled(jobs_dir, pid, fname, publish_at):
    """Hook after a YouTube schedule succeeds: upload if missing, store the publish time. Never raises."""
    try:
        if _wanted():
            return enqueue(_items(jobs_dir, pid, {fname: publish_at}))
    except Exception as e:  # noqa: BLE001
        _state["error"] = str(e)
    return 0


def sync_all(jobs_dir):
    """Backfill: queue every clip not uploaded yet. Raises YTError when Drive isn't usable."""
    if not settings()["enabled"]:
        raise YTError("Drive backup is off. Turn it on first.")
    st = YTS.status()
    if not st["connected"]:
        raise YTError("YouTube is not connected. Click Connect YouTube on the Sources page.")
    if not st["can_drive"]:
        raise YTError(RECONNECT + ".")
    n = 0
    for pid in sorted(os.listdir(str(jobs_dir))) if os.path.isdir(str(jobs_dir)) else []:
        if PRJ.valid_id(pid):
            n += enqueue(_items(jobs_dir, pid))
    return {"queued": n}


# ---------- worker ----------
_ok_folders = set()


def _usable_folder(c):
    """The folder id to upload into. drive.file only lets Clipper see folders it created itself, so a
    folder made by hand answers 404: then Clipper makes its own "Clipper clips" folder once and uses it
    from now on (it can be moved anywhere in Drive afterwards, the id stays the same)."""
    fid = settings()["folder_id"]
    if fid in _ok_folders:
        return fid
    r = c.get(f"{API}/files/{fid}", params={"fields": "id"},
              headers={"Authorization": f"Bearer {YTS._access_token('drive')}"})
    if r.status_code == 404:
        fid = YTS._json(_call(c, "POST", f"{API}/files", params={"fields": "id"},
                              json={"name": OWN_FOLDER, "mimeType": "application/vnd.google-apps.folder"}))["id"]
        _update(lambda j: j.update(folder_id=fid))
    elif r.status_code >= 400:
        raise _error(r)
    _ok_folders.add(fid)
    return fid


def _process(it, c):
    folder = _usable_folder(c)
    ent = _load()["files"].get(it["clip_file"]) or {}
    if ent.get("drive_id") and not ent.get("deleted_at"):
        if it["scheduled_at"] and ent.get("scheduled_at") != it["scheduled_at"]:
            set_props(c, ent["drive_id"], {"scheduled_at": it["scheduled_at"]})
        did = ent["drive_id"]
    else:
        did = upload_clip(it["path"], it["name"], folder, it["props"], c)["id"]
    now = YTS._iso(datetime.now(timezone.utc))

    def rec(j):
        e = j["files"].get(it["clip_file"]) or {}
        e.pop("deleted_at", None)
        e.update(drive_id=did, uploaded_at=e.get("uploaded_at") or now)
        if it["scheduled_at"]:
            e["scheduled_at"] = it["scheduled_at"]
        j["files"][it["clip_file"]] = e
    _update(rec)


def run_pass():
    """Upload everything queued, oldest first. Stops at the first failure (retried on the next pass).
    Returns the number uploaded."""
    with _run_lock:
        return _pass()


def _pass():
    done = 0
    with _lock:
        keys = list(_q)
    for key in keys:
        with _lock:
            it = _q.get(key)
        if not it:
            continue
        if not os.path.isfile(it["path"]):
            with _lock:
                _q.pop(key, None)  # clip was deleted or re-edited; nothing to upload
            continue
        try:
            with _client() as c:
                _process(it, c)
        except (YTError, httpx.HTTPError, OSError) as e:
            _state["error"] = str(e) or e.__class__.__name__
            break
        _state["error"] = None
        with _lock:
            _q.pop(key, None)
        done += 1
    return done


def _worker():
    while True:
        _wake.wait()
        _wake.clear()
        try:
            run_pass()
        except Exception as e:  # noqa: BLE001 - keep the worker alive
            _state["error"] = str(e)


def kick():
    """Wake the (lazily started) single upload thread."""
    with _lock:
        t = _state["worker"]
        if not t or not t.is_alive():
            _state["worker"] = t = threading.Thread(target=_worker, daemon=True, name="drive-upload")
            t.start()
    _wake.set()


# ---------- Sunday cleanup ----------
def _list_clipper_files(c, folder):
    q = f"'{_q_str(folder)}' in parents and appProperties has {{ key='clipper' and value='1' }} and trashed=false"
    out, token = [], None
    while True:
        p = {"q": q, "fields": "nextPageToken,files(id,name,createdTime,appProperties)", "pageSize": 1000}
        if token:
            p["pageToken"] = token
        j = YTS._json(_call(c, "GET", f"{API}/files", params=p))
        out += j.get("files") or []
        token = j.get("nextPageToken")
        if not token:
            return out


def _utc(s):
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def cleanup(dry_run=True, now=None):
    """Permanently delete Clipper files uploaded more than KEEP_DAYS ago, except ones scheduled in the future.
    Returns {dry_run, files:[{id,name,created}], kept_scheduled, kept_recent}."""
    now = now or datetime.now(timezone.utc)
    if not YTS.status()["can_drive"]:
        raise YTError(RECONNECT + ".")
    cut = now - timedelta(days=KEEP_DAYS)
    gone, kept_sched, kept_recent = [], 0, 0
    with _client() as c:
        for f in _list_clipper_files(c, settings()["folder_id"]):
            props = f.get("appProperties") or {}
            if props.get("clipper") != "1":
                continue
            made = _utc(f.get("createdTime"))
            if not made or made > cut:
                kept_recent += 1
                continue
            sch = _utc(props.get("scheduled_at")) if props.get("scheduled_at") else None
            if sch and sch > now:
                kept_sched += 1
                continue
            gone.append({"id": f["id"], "name": f.get("name", ""), "created": f.get("createdTime", "")})
        if not dry_run:
            for g in list(gone):
                r = c.delete(f"{API}/files/{g['id']}", headers={"Authorization": f"Bearer {YTS._access_token('drive')}"})
                if r.status_code >= 400 and r.status_code != 404:  # 404 = already gone
                    raise _error(r)
    if not dry_run and gone:
        ids, stamp = {g["id"] for g in gone}, YTS._iso(now)

        def rec(j):
            for ent in j["files"].values():
                if ent.get("drive_id") in ids:
                    ent["deleted_at"] = stamp
            j["deleted"] = (j["deleted"] + [{**g, "at": stamp} for g in gone])[-200:]
        _update(rec)
    return {"dry_run": dry_run, "files": gone, "kept_scheduled": kept_sched, "kept_recent": kept_recent}


def _et_date(now):
    return SRC.to_eastern(YTS._iso(now.astimezone(timezone.utc))).date()


def cleanup_due(now=None):
    """True on a Sunday (US Eastern) when cleanup has not run yet that day."""
    today = _et_date(now or datetime.now(timezone.utc))
    return today.weekday() == 6 and _load().get("last_cleanup") != today.isoformat()


def tick(now=None):
    """Hourly: retry queued uploads, and run the Sunday cleanup once per Sunday. Never raises."""
    now = now or datetime.now(timezone.utc)
    try:
        if not settings()["enabled"]:
            return None
        if _q:
            kick()
        if cleanup_due(now) and YTS.status()["can_drive"]:
            res = cleanup(dry_run=False, now=now)
            _update(lambda j: j.update(last_cleanup=_et_date(now).isoformat()))
            return res
    except Exception as e:  # noqa: BLE001
        _state["error"] = str(e)
    return None


def start_timer(interval_s=3600):
    """Background hourly tick (daemon thread, started once)."""
    if _state.get("timer"):
        return
    _state["timer"] = True

    def loop():
        while True:
            time.sleep(interval_s)
            tick()
    threading.Thread(target=loop, daemon=True, name="drive-tick").start()


def status():
    st, s, j = YTS.status(), settings(), _load()
    with _lock:
        queued = len(_q)
    return {"enabled": s["enabled"], "can_drive": st["can_drive"], "folder_id": s["folder_id"], "queued": queued,
            "uploaded_count": sum(1 for e in j["files"].values() if e.get("drive_id") and not e.get("deleted_at")),
            "last_cleanup": j.get("last_cleanup"), "last_error": _state["error"]}

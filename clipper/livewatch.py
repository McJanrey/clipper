"""Live watcher: poll Twitch for live/offline, record HLS into rolling chunks, read chat,
and feed finished chunks through the clip pipeline one at a time (fair across channels).

All outside-world calls go through `Deps` so tests can mock network/recorder/pipeline."""
import json
import os
import random
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime
from html import unescape

from . import twitch as T
from . import ytwatch as YW
from .pick import build_context

GQL_URL = "https://gql.twitch.tv/gql"
GQL_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"  # public web-player client id, no login
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
MIN_CHUNK_S = 5.0
FIN_OFFLINE_POLLS = 2  # debounce: offline must be seen twice before a stream counts as ended


# ---------- real-world adapters ----------
def gql_live(login):
    """None if offline, else {viewers,title,game}. Raises on network error (caller keeps old state)."""
    q = {"query": "query($l:String!){user(login:$l){stream{id viewersCount title game{name}}}}",
         "variables": {"l": login}}
    req = urllib.request.Request(GQL_URL, json.dumps(q).encode(),
                                 {"Client-ID": GQL_CLIENT_ID, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=12) as r:
        d = json.load(r)
    st = ((d.get("data") or {}).get("user") or {}).get("stream")
    if not st:
        return None
    return {"viewers": st.get("viewersCount") or 0, "title": st.get("title") or "",
            "game": (st.get("game") or {}).get("name", "")}


def parse_yt_live(html):
    """None if the /live page is not a running stream, else {viewers,title,game}. Pure (fixture-tested)."""
    if '"isUpcoming":true' in html:
        return None
    canonical = re.search(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=', html)
    if '"isLiveNow":true' not in html and not ('"isLive":true' in html and canonical):
        return None
    m = re.search(r'<meta property="og:title" content="([^"]*)"', html)
    # viewers stay 0: the page has no reliable concurrent-viewer field
    return {"viewers": 0, "title": unescape(m.group(1)) if m else "", "game": ""}


def yt_live(channel_url):
    """Same contract as gql_live for a YouTube channel (its /live page). Raises on network error."""
    return parse_yt_live(YW.http_get(channel_url.rstrip("/") + "/live"))


def parse_irc_lines(buf):
    """Split a recv buffer into (complete lines, remainder)."""
    parts = buf.split("\r\n")
    return parts[:-1], parts[-1]


class ChatReader(threading.Thread):
    """Anonymous (justinfan) read-only IRC. Logs {t, m} per message (no usernames)."""

    def __init__(self, login, logpath):
        super().__init__(daemon=True, name=f"chat-{login}")
        self.login, self.logpath = login, logpath
        self.count = 0
        self.stop_ev = threading.Event()

    def stop(self):
        self.stop_ev.set()

    def run(self):
        os.makedirs(os.path.dirname(self.logpath), exist_ok=True)
        backoff = 2
        with open(self.logpath, "a", encoding="utf-8", buffering=1) as log:
            while not self.stop_ev.is_set():
                try:
                    raw = socket.create_connection(("irc.chat.twitch.tv", 6697), 15)
                    s = ssl.create_default_context().wrap_socket(raw, server_hostname="irc.chat.twitch.tv")
                    s.settimeout(5)
                    s.sendall(f"PASS SCHMOOPIIE\r\nNICK justinfan{random.randint(10000, 99999)}\r\n"
                              f"JOIN #{self.login}\r\n".encode())
                    buf, backoff = "", 2
                    while not self.stop_ev.is_set():
                        try:
                            data = s.recv(8192)
                        except socket.timeout:
                            continue
                        if not data:
                            break
                        lines, buf = parse_irc_lines(buf + data.decode("utf-8", "replace"))
                        for line in lines:
                            if line.startswith("PING"):
                                s.sendall(b"PONG :tmi.twitch.tv\r\n")
                                continue
                            txt = T.parse_privmsg(line)
                            if txt is not None:
                                log.write(json.dumps({"t": round(time.time(), 2), "m": txt[:500]}) + "\n")
                                self.count += 1
                    s.close()
                except Exception:  # noqa: BLE001 - reconnect with backoff
                    pass
                self.stop_ev.wait(backoff)
                backoff = min(backoff * 2, 60)


def start_chat(login, logpath):
    r = ChatReader(login, logpath)
    r.start()
    return r


class Recorder:
    """streamlink (handles Twitch ad filtering) -> ffmpeg segment muxer (-c copy, mpegts chunks)."""

    def __init__(self, login, quality, pattern, chunk_s, url=None):
        self.procs = []
        sl = subprocess.Popen(
            [sys.executable, "-m", "streamlink", "--stdout", "--loglevel", "error",
             url or f"https://www.twitch.tv/{login}", quality],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        ff = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-c", "copy",
             "-f", "segment", "-segment_time", str(int(chunk_s)), "-segment_format", "mpegts",
             "-reset_timestamps", "1", "-y", pattern],
            stdin=sl.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        sl.stdout.close()
        self.procs = [sl, ff]
        self.pids = [sl.pid, ff.pid]

    def alive(self):
        return all(p.poll() is None for p in self.procs)

    def stop(self):
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
        for p in self.procs:
            try:
                p.wait(8)
            except subprocess.TimeoutExpired:
                p.kill()


def kill_stale(pids):
    """Kill recorder processes orphaned by an app crash (only if still ffmpeg/python)."""
    for pid in pids or []:
        try:
            if os.name == "nt":
                out = subprocess.run(["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"],
                                     capture_output=True, text=True, creationflags=NO_WINDOW).stdout.lower()
                if "ffmpeg" in out or "python" in out:
                    subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                                   capture_output=True, creationflags=NO_WINDOW)
        except Exception:  # noqa: BLE001
            pass


def probe_duration(path):
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                              "default=nw=1:nk=1", path], capture_output=True, text=True, timeout=30,
                             creationflags=NO_WINDOW).stdout.strip()
        return float(out)
    except Exception:  # noqa: BLE001
        return 0.0


def _ff(args):
    return subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"] + args,
                          capture_output=True, creationflags=NO_WINDOW).returncode == 0


def extract_tail(src, dst, dur, secs):
    return _ff(["-ss", f"{max(0.0, dur - secs):.2f}", "-i", src, "-c", "copy", dst])


def concat_ts(tail, chunk, dst):
    return _ff(["-i", f"concat:{tail}|{chunk}", "-c", "copy", dst])


def remux_mp4(src, dst):
    """Stream-copy a recorded .ts into an indexed .mp4 (seconds, no re-encode). Rendering straight from the .ts
    froze the first 1-3 s of most clips: the render's input seek lands past the keyframe it needs."""
    return _ff(["-i", src, "-c", "copy", "-movflags", "+faststart", dst])


def cut_span(src, dst, start, dur):
    """Full-quality copy of [start, start+dur] so a live clip can be reframed after its chunk is deleted.
    Re-encoded (not stream-copied) so the span starts exactly at `start`, not at the previous keyframe."""
    return _ff(["-ss", f"{start:.3f}", "-i", src, "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "veryfast",
                "-crf", "18", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", dst])


def top_for_storyline(clips, n):
    """The session's best `n` original clips (not storylines or edited versions) that kept their source
    footage and have no storyline yet, highest score first."""
    have = {c.get("storyline_of") for c in clips if c.get("storyline_of")}
    cand = [c for c in clips if c.get("span") and not c.get("storyline") and (c.get("version") or 1) == 1
            and c.get("file") not in have]
    return sorted(cand, key=lambda c: -(c.get("score") or 0))[:max(0, n)]


def free_gb(path):
    p = path
    while not os.path.exists(p) and os.path.dirname(p) != p:
        p = os.path.dirname(p)
    return shutil.disk_usage(p).free / 1e9


class Deps:
    """Everything that touches the outside world. Tests replace these."""
    live_check = staticmethod(gql_live)          # (twitch login)
    yt_live_check = staticmethod(yt_live)        # (youtube channel url)
    start_recorder = staticmethod(Recorder)
    start_chat = staticmethod(start_chat)
    probe = staticmethod(probe_duration)
    tail = staticmethod(extract_tail)
    concat = staticmethod(concat_ts)
    remux = staticmethod(remux_mp4)
    span = staticmethod(cut_span)
    free_gb = staticmethod(free_gb)
    process = None   # (spec) -> {ok, outdir, clips}; set by the server (uses the GPU lock)
    package = None   # (channel, project_id, projdir, entry, link) -> dict of extra clip fields
    after_merge = None   # (project_id) -> None; called after new clips land in a session project
    after_session = None  # (project_id) -> None; called once when a session is finished (storylines)


class Manager:
    def __init__(self, base, jobs_dir, deps=None, clock=time.time):
        self.base, self.jobs_dir = str(base), str(jobs_dir)
        self.d = deps or Deps()
        self.clock = clock
        self.wl = T.Watchlist(os.path.join(self.base, "watchlist.json"))
        self.lock = threading.RLock()
        self.sessions = {}      # sid -> session dict (persisted)
        self.active = {}        # login -> sid of session still recording/draining
        self.rt = {}            # sid -> runtime (recorder, chat, fails, next_try)
        self.status_by = {}     # login -> poll state
        self.suppress = set()   # stopped by user; don't re-record until the stream ends
        self.queue = T.FairQueue()
        self.guard = T.DiskGuard()
        self.events = []
        self.processing = None
        self.stop_ev = threading.Event()
        self.threads = []

    # ----- plumbing -----
    def event(self, kind, msg, login="", sid=""):
        with self.lock:
            self.events.append({"id": (self.events[-1]["id"] + 1) if self.events else 1, "t": self.clock(),
                                "kind": kind, "msg": msg, "login": login, "session": sid})
            del self.events[:-100]

    def sdir(self, sid):
        return os.path.join(self.base, "sessions", sid)

    def save(self, s):
        T.save_json(os.path.join(self.sdir(s["id"]), "session.json"), s)

    def project_dir(self, s):
        return os.path.join(self.jobs_dir, s["project_id"])

    # ----- lifecycle -----
    def start(self):
        self.resume()
        for fn in (self._loop, self._worker):
            t = threading.Thread(target=fn, daemon=True)
            t.start()
            self.threads.append(t)

    def shutdown(self):
        self.stop_ev.set()
        for sid in list(self.rt):
            self._stop_capture(sid)

    def resume(self):
        """Reload unfinished sessions from disk; requeue chunks that were mid-processing."""
        root = os.path.join(self.base, "sessions")
        for sid in sorted(os.listdir(root)) if os.path.isdir(root) else []:
            s = T.load_json(os.path.join(root, sid, "session.json"))
            if not s or s.get("state") == "done":
                continue
            kill_stale(s.pop("pids", None))
            self.sessions[sid] = s
            for c in s["chunks"]:
                raw = os.path.join(self.sdir(sid), "raw", c["name"])
                if c["status"] in ("processing", "recorded"):
                    c["status"] = "recorded" if os.path.exists(raw) else "failed"
            if s["state"] == "live" and s["login"] in self.wl.channels:
                self.active[s["login"]] = sid
            else:
                s["state"] = "finishing"
                self.active[s["login"]] = sid
            for c in s["chunks"]:
                if c["status"] == "recorded":
                    self.queue.push(s["login"], (sid, c["name"]))
            self.save(s)
            self.event("resume", f"resumed session {sid}", s["login"], sid)

    def _loop(self):
        while not self.stop_ev.is_set():
            try:
                self.tick(self.clock())
            except Exception as e:  # noqa: BLE001 - never kill the watcher
                self.event("error", f"watcher error: {e}")
            self.stop_ev.wait(2)

    def _worker(self):
        while not self.stop_ev.is_set():
            item = self.queue.pop()
            if item is None:
                self.stop_ev.wait(1)
                continue
            login, (sid, name) = item
            try:
                self.process_chunk(sid, name)
            except Exception as e:  # noqa: BLE001
                self.event("error", f"processing failed: {e}", login, sid)
                self._set_chunk(sid, name, status="failed")

    # ----- polling + state machine -----
    def tick(self, now):
        cfg = self.wl.settings
        for login, ch in list(self.wl.channels.items()):
            st = self.status_by.setdefault(login, {"live": False, "viewers": 0, "title": "", "game": "",
                                                   "offline_polls": 0, "next_poll": 0, "known": False})
            if not ch["enabled"] and login not in self.active:
                continue
            if now >= st["next_poll"]:
                st["next_poll"] = now + cfg["poll_s"] * random.uniform(0.85, 1.15)
                self._poll(login, st)
        # channels removed or disabled while recording -> wind down
        for login, sid in list(self.active.items()):
            ch = self.wl.channels.get(login)
            if (not ch or not ch["enabled"]) and self.sessions[sid]["state"] == "live":
                self.sessions[sid]["state"] = "finishing"
        free = self.d.free_gb(self.base)
        paused = self.guard.check(free, cfg["min_free_gb"])
        for login, st in self.status_by.items():
            ch = self.wl.channels.get(login)
            if ch and ch["enabled"] and st["live"] and login not in self.active and login not in self.suppress \
                    and st["known"] and not paused and self._live_sessions() < cfg["max_concurrent_recordings"]:
                self._new_session(login, ch)
        for login, sid in list(self.active.items()):
            self._service(sid, now, paused)

    def _live_sessions(self):
        return sum(1 for sid in self.active.values() if self.sessions[sid]["state"] == "live")

    def _recording_count(self):
        return sum(1 for r in self.rt.values() if r.get("rec") and r["rec"].alive())

    def _poll(self, login, st):
        ch = self.wl.channels.get(login) or {}
        try:
            info = self.d.yt_live_check(ch["url"]) if ch.get("platform") == "youtube" else self.d.live_check(login)
        except Exception as e:  # noqa: BLE001 - unknown, keep previous state
            st["error"] = str(e)[:120]
            return
        st["error"], st["known"] = "", True
        if info:
            st.update(live=True, offline_polls=0, **{k: info.get(k, "") for k in ("viewers", "title", "game")})
        else:
            st["offline_polls"] += 1
            if st["offline_polls"] >= FIN_OFFLINE_POLLS or login in self.suppress:
                st["live"] = False
                self.suppress.discard(login)
                sid = self.active.get(login)
                if sid and self.sessions[sid]["state"] == "live":
                    self.sessions[sid]["state"] = "finishing"
                    self.event("offline", f"{login} went offline", login, sid)

    def _new_session(self, login, ch):
        now = self.clock()
        stamp = datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M%S")
        sid = f"{login}-{stamp}"
        day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        st_title = " ".join(str(self.status_by.get(login, {}).get("title") or "").split())[:100]  # first one stays
        s = {"id": sid, "login": login, "project_id": f"live-{sid}", "state": "live", "created": now,
             "t0": None, "run": 0, "runs": {}, "chunks": [], "clip_count": 0, "warn": "", "stream_title": st_title,
             "title": f"{st_title} ({login}, {day})" if st_title else f"{login} live {day}"}
        os.makedirs(os.path.join(self.sdir(sid), "raw"), exist_ok=True)
        pdir = self.project_dir(s)
        os.makedirs(pdir, exist_ok=True)
        self._write_meta(s, "running")
        self.sessions[sid] = s
        self.active[login] = sid
        self.save(s)
        self.event("live", f"{login} is live, recording", login, sid)

    def _page_url(self, login):
        ch = self.wl.channels.get(login) or {}
        return ch.get("url") or f"https://www.twitch.tv/{login}"

    def _write_meta(self, s, status):
        T.save_json(os.path.join(self.project_dir(s), "meta.json"), {
            "id": s["project_id"], "source": self._page_url(s["login"]), "title": s["title"],
            "thumbnail": "", "uploader": s["login"], "duration": 0, "created": s["created"],
            "mode": "live", "status": status, "stream_title": s.get("stream_title", ""), "clip_count": s["clip_count"],
            "source_slug": self.wl.channels.get(s["login"], {}).get("source_slug", ""), "seconds": 0})

    def _service(self, sid, now, paused):
        s = self.sessions[sid]
        rt = self.rt.setdefault(sid, {"rec": None, "chat": None, "fails": 0, "next_try": 0})
        login, cfg = s["login"], self.wl.settings
        st = self.status_by.get(login, {})
        want = s["state"] == "live" and st.get("live")
        if rt["rec"] and not rt["rec"].alive():
            rt["rec"] = None
            if want:
                rt["fails"] += 1
                rt["next_try"] = now + min(10 * 2 ** (rt["fails"] - 1), 120)  # reconnect backoff
                self.event("retry", f"recorder for {login} stopped, retrying", login, sid)
        if want and paused:
            if rt["rec"]:
                self._stop_recorder(sid)
            s["warn"] = f"Recording paused: under {cfg['min_free_gb']:g} GB free disk"
        else:
            s["warn"] = ""
        if want and not paused and not rt["rec"] and now >= rt["next_try"] \
                and self._recording_count() < cfg["max_concurrent_recordings"]:
            self._start_recorder(s, rt, now)
        yt = self.wl.channels.get(login, {}).get("platform") == "youtube"
        if want and rt.get("chat") is None and not yt:  # Twitch IRC only; YouTube clips go without chat peaks
            rt["chat"] = self.d.start_chat(login, os.path.join(self.sdir(sid), "chat.jsonl"))
        if s["state"] == "finishing":
            self._stop_capture(sid)
        self._discover_chunks(s, rt)
        if s["state"] == "finishing" and not rt["rec"] and self._drained(s):
            self._finish(s)

    def _start_recorder(self, s, rt, now):
        s["run"] += 1
        s["runs"][str(s["run"])] = now
        s["t0"] = s["t0"] or now
        pattern = os.path.join(self.sdir(s["id"]), "raw", f"r{s['run']}_%04d.ts")
        ch = self.wl.channels[s["login"]]
        extra = {"url": ch["url"].rstrip("/") + "/live"} if ch.get("platform") == "youtube" else {}
        try:
            rt["rec"] = self.d.start_recorder(s["login"], self.wl.settings["quality"], pattern, ch["chunk_s"], **extra)
        except Exception as e:  # noqa: BLE001
            rt["rec"] = None
            rt["fails"] += 1
            rt["next_try"] = now + min(10 * 2 ** (rt["fails"] - 1), 120)
            self.event("error", f"could not start recorder: {e}", s["login"], s["id"])
            return
        s["pids"] = list(getattr(rt["rec"], "pids", []))
        self.save(s)

    def _stop_recorder(self, sid):
        rt = self.rt.get(sid) or {}
        if rt.get("rec"):
            rt["rec"].stop()
            rt["rec"] = None

    def _stop_capture(self, sid):
        self._stop_recorder(sid)
        rt = self.rt.get(sid) or {}
        if rt.get("chat"):
            rt["chat"].stop()
            rt["chat"] = None

    # ----- chunks -----
    def _discover_chunks(self, s, rt):
        raw = os.path.join(self.sdir(s["id"]), "raw")
        known = {c["name"] for c in s["chunks"]}
        found = {}
        for fn in os.listdir(raw) if os.path.isdir(raw) else []:
            m = T.CHUNK_RE.match(fn)
            if m:
                found.setdefault(int(m.group(1)), []).append((int(m.group(2)), fn))
        changed = False
        for run, items in sorted(found.items()):
            items.sort()
            running = run == s["run"] and rt.get("rec") is not None
            for pos, (idx, fn) in enumerate(items):
                if fn in known:
                    continue
                if running and pos == len(items) - 1:
                    continue  # still being written
                changed |= self._register(s, run, idx, fn)
        if changed:
            self.save(s)

    def _register(self, s, run, idx, fn):
        raw = os.path.join(self.sdir(s["id"]), "raw")
        path = os.path.join(raw, fn)
        dur = self.d.probe(path)
        prev = [c for c in s["chunks"] if c["run"] == run]
        epoch = s["runs"].get(str(run), s["created"]) + sum(c["dur"] for c in prev)
        c = {"name": fn, "run": run, "idx": idx, "epoch": epoch, "dur": dur, "status": "recorded",
             "clips": 0, "tail": ""}
        if dur < MIN_CHUNK_S:
            c["status"] = "skipped"
            self._rm(path)
        else:
            ov = self.wl.settings["overlap_s"]
            if ov > 0:
                tail = os.path.join(raw, f"tail_{fn}")
                if self.d.tail(path, tail, dur, ov):
                    c["tail"] = os.path.basename(tail)
            self.queue.push(s["login"], (s["id"], fn))
            self.event("chunk", f"chunk {fn} recorded ({dur:.0f}s)", s["login"], s["id"])
        s["chunks"].append(c)
        return True

    def _drained(self, s):
        return all(c["status"] in ("done", "failed", "skipped") for c in s["chunks"]) \
            and not self._unregistered(s)

    def _unregistered(self, s):
        raw = os.path.join(self.sdir(s["id"]), "raw")
        known = {c["name"] for c in s["chunks"]}
        return any(T.CHUNK_RE.match(f) and f not in known for f in (os.listdir(raw) if os.path.isdir(raw) else []))

    def _finish(self, s):
        s["state"] = "done"
        for c in s["chunks"]:  # leftover tails
            if c.get("tail"):
                self._rm(os.path.join(self.sdir(s["id"]), "raw", c["tail"]))
        s.pop("pids", None)
        self.save(s)
        self._write_meta(s, "done")
        self.active.pop(s["login"], None)
        self.rt.pop(s["id"], None)
        self.event("done", f"session {s['id']} finished, {s['clip_count']} clips", s["login"], s["id"])
        if s["clip_count"] and self.d.after_session:
            try:
                self.d.after_session(s["project_id"])
            except Exception as ex:  # noqa: BLE001 - extras must not break session shutdown
                self.event("error", f"after-session hook failed: {ex}", s["login"], s["id"])

    def _rm(self, p):
        try:
            os.remove(p)
        except OSError:
            pass

    def _set_chunk(self, sid, name, **kv):
        with self.lock:
            s = self.sessions[sid]
            for c in s["chunks"]:
                if c["name"] == name:
                    c.update(kv)
            self.save(s)

    # ----- processing -----
    def process_chunk(self, sid, name):
        s = self.sessions[sid]
        ch = self.wl.channels.get(s["login"]) or T.validate_channel({"login": s["login"]})[0]
        c = next(c for c in s["chunks"] if c["name"] == name)
        raw = os.path.join(self.sdir(sid), "raw")
        src, proc_epoch, made = os.path.join(raw, name), c["epoch"], []
        prev = next((p for p in s["chunks"] if p["run"] == c["run"] and p["idx"] == c["idx"] - 1), None)
        tail_dur = 0.0
        if prev and prev.get("tail") and os.path.exists(os.path.join(raw, prev["tail"])):
            comb = os.path.join(raw, f"proc_{name}")
            if self.d.concat(os.path.join(raw, prev["tail"]), src, comb):
                tail_dur = max(0.0, self.d.probe(comb) - c["dur"])
                src, proc_epoch = comb, c["epoch"] - tail_dur
                made.append(comb)
        total = c["dur"] + tail_dur
        mp4 = os.path.join(raw, f"proc_{os.path.splitext(name)[0]}.mp4")
        if self.d.remux(src, mp4):  # same time base, so clip times, spans and peaks still line up
            src = mp4
            made.append(mp4)
        peaks = T.shift_peaks(T.chat_peaks(T.read_chat(os.path.join(self.sdir(sid), "chat.jsonl")),
                                           proc_epoch, total))
        pk = os.path.join(raw, f"peaks_{name}.json")
        T.save_json(pk, peaks)
        made.append(pk)
        self._set_chunk(sid, name, status="processing")
        self.processing = {"sid": sid, "name": name}
        try:
            res = self.d.process({"input": src, "peaks": pk, "channel": ch, "login": s["login"],
                                  "chunk": name, "session": sid, **self._who(s, ch)})
        finally:
            self.processing = None
        if not res or not res.get("ok"):
            self._set_chunk(sid, name, status="failed")
            self.event("error", f"chunk {name}: pipeline failed", s["login"], sid)
            for p in made:
                self._rm(p)
            return
        added = self._merge(s, ch, c, res, proc_epoch, src)
        self._set_chunk(sid, name, status="done", clips=added)
        if prev and prev.get("tail"):
            self._rm(os.path.join(raw, prev["tail"]))
        for p in made:
            self._rm(p)
        if not self.wl.settings["keep_raw"]:
            self._rm(os.path.join(raw, name))
        if added:
            self.event("clips", f"{added} new clip{'s' if added != 1 else ''} from {s['login']}", s["login"], sid)

    def _who(self, s, ch):
        """LLM context (creator, game, live title, notes) + titles already in the session project."""
        st = self.status_by.get(s["login"], {})
        ctx = build_context(login=s["login"], game=st.get("game", ""),
                            title=st.get("title") or s.get("title", ""), notes=ch.get("notes", ""))
        titles = [e.get("title", "") for e in T.load_json(os.path.join(self.project_dir(s), "clips.json"), [])]
        return {"context": ctx, "avoid_titles": [t for t in titles if t][-30:]}

    SPAN_PAD = 90.0  # s of footage kept each side of a live clip (storylines + verdict tail need material)

    def _keep_span(self, src, pdir, e, words):
        """Save the clip's source footage (+/- SPAN_PAD s) and its words next to the clip, in the
        chunk's time base, so the editor can preview, reframe and re-render it later."""
        base = e.get("base") or os.path.splitext(e.get("file", ""))[0]
        if not base:
            return
        t0, t1 = max(0.0, float(e["start"]) - self.SPAN_PAD), float(e["end"]) + self.SPAN_PAD
        sp = {"file": base + ".span.mp4", "words": base + ".span.json", "t0": round(t0, 3), "t1": round(t1, 3)}
        try:
            ok = self.d.span(src, os.path.join(pdir, sp["file"]), t0, t1 - t0)
        except Exception:  # noqa: BLE001 - a missing span only disables editing, never loses the clip
            ok = False
        if not ok:
            self._rm(os.path.join(pdir, sp["file"]))
            return
        T.save_json(os.path.join(pdir, sp["words"]), [w for w in words if w.get("end", 0) > t0 and w.get("start", 0) < t1])
        e["span"] = sp

    def _merge(self, s, ch, c, res, proc_epoch, src=None):
        """Move a chunk job's clips into the session project; dedupe against earlier chunks."""
        pdir, jdir = self.project_dir(s), res["outdir"]
        words = (T.load_json(os.path.join(jdir, "transcript.json"), {}) or {}).get("words", []) if src else []
        clips = T.load_json(os.path.join(pdir, "clips.json"), [])
        base = proc_epoch - (s["t0"] or proc_epoch)
        new = []
        for e in res["clips"]:
            e = dict(e)
            e["abs_start"], e["abs_end"] = base + e["start"], base + e["end"]
            new.append(e)
        added, removed = T.merge_clips(clips, new, cap=ch["max_clips"])
        for r in removed:
            self._delete_clip_files(pdir, r)
            clips.remove(r)
        nxt = max([self._idx(x) for x in clips] + [0]) + 1
        link = self._page_url(s["login"])
        for e in added:
            old = self._idx(e)
            tag = f"{nxt:02d}_"
            for fn in os.listdir(jdir):
                if fn.startswith(f"{old:02d}_"):
                    shutil.move(os.path.join(jdir, fn), os.path.join(pdir, tag + fn[len(f'{old:02d}_'):]))
            for k in ("file", "srt", "base"):
                if e.get(k):
                    e[k] = tag + e[k][len(f"{old:02d}_"):]
            e["files"] = {a: tag + f[len(f"{old:02d}_"):] for a, f in (e.get("files") or {}).items()}
            e.update(chunk=c["name"], session=s["id"])
            if src:
                self._keep_span(src, pdir, e, words)
            if self.d.package:
                try:
                    e.update(self.d.package(ch, s["project_id"], pdir, e, link))
                except Exception as ex:  # noqa: BLE001 - packaging must not lose clips
                    self.event("error", f"packaging failed: {ex}", s["login"], s["id"])
            clips.append(e)
            nxt += 1
        T.save_json(os.path.join(pdir, "clips.json"), clips)
        tj = os.path.join(jdir, "transcript.json")
        if os.path.exists(tj):
            os.makedirs(os.path.join(pdir, "transcripts"), exist_ok=True)
            shutil.move(tj, os.path.join(pdir, "transcripts", c["name"] + ".json"))
        shutil.rmtree(jdir, ignore_errors=True)
        s["clip_count"] = len(clips)
        self._write_meta(s, "running" if s["state"] != "done" else "done")
        if added and self.d.after_merge:
            try:
                self.d.after_merge(s["project_id"])
            except Exception as ex:  # noqa: BLE001 - mirroring must not lose clips
                self.event("error", f"after-merge hook failed: {ex}", s["login"], s["id"])
        return len(added)

    @staticmethod
    def _idx(e):
        m = re.match(r"(\d+)_", e.get("file", ""))
        return int(m.group(1)) if m else 0

    def _delete_clip_files(self, pdir, e):
        pre = f"{self._idx(e):02d}_"
        for fn in os.listdir(pdir):
            if fn.startswith(pre):
                self._rm(os.path.join(pdir, fn))

    # ----- user actions -----
    def stop_session(self, sid):
        s = self.sessions.get(sid)
        if not s or s["state"] == "done":
            return False
        s["state"] = "finishing"
        self.suppress.add(s["login"])
        self._stop_capture(sid)
        self.save(s)
        self.event("stop", f"stopped recording {s['login']}", s["login"], sid)
        return True

    def stop_channel(self, login):
        sid = self.active.get(login)
        if sid:
            return self.stop_session(sid)
        self.suppress.add(login)
        return False

    def poll_now(self):
        for st in self.status_by.values():
            st["next_poll"] = 0

    # ----- read side -----
    def session_view(self, s):
        order = [it for _, it in self.queue.order()]
        pos = {it[1]: i + 1 for i, it in enumerate(order) if it[0] == s["id"]}
        rt = self.rt.get(s["id"]) or {}
        chat = rt.get("chat")
        chat_n = getattr(chat, "count", None)
        if chat_n is None:
            chat_n = len(T.read_chat(os.path.join(self.sdir(s["id"]), "chat.jsonl")))
        return {"id": s["id"], "login": s["login"], "project_id": s["project_id"], "state": s["state"],
                "title": s["title"], "created": s["created"], "clip_count": s["clip_count"],
                "recording": bool(rt.get("rec") and rt["rec"].alive()), "warn": s.get("warn", ""),
                "chat_messages": chat_n,
                "chunks": [{"name": c["name"], "dur": round(c["dur"], 1), "status": c["status"],
                            "clips": c["clips"], "queue_pos": pos.get(c["name"], 0)} for c in s["chunks"]]}

    def status(self):
        cfg = self.wl.settings
        chans = []
        for login, ch in self.wl.channels.items():
            st = self.status_by.get(login, {})
            sid = self.active.get(login)
            chans.append({**ch, "live": bool(st.get("live")), "viewers": st.get("viewers", 0),
                          "title": st.get("title", ""), "game": st.get("game", ""),
                          "poll_error": st.get("error", ""),
                          "suppressed": login in self.suppress,
                          "session": self.session_view(self.sessions[sid]) if sid else None})
        free = self.d.free_gb(self.base)
        return {"settings": cfg, "channels": chans,
                "queue": [{"login": k, "session": it[0], "chunk": it[1]} for k, it in self.queue.order()],
                "processing": self.processing,
                "disk": {"free_gb": round(free, 1), "paused": self.guard.paused, "min_free_gb": cfg["min_free_gb"]},
                "events": self.events[-30:]}

    def list_sessions(self):
        root = os.path.join(self.base, "sessions")
        out = []
        for sid in os.listdir(root) if os.path.isdir(root) else []:
            s = self.sessions.get(sid) or T.load_json(os.path.join(root, sid, "session.json"))
            if s:
                out.append(self.session_view(s))
        return sorted(out, key=lambda v: v["created"], reverse=True)

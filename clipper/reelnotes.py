"""Reel notes: paste TikTok / Instagram / YouTube Shorts links, Clipper watches each one locally and keeps a
short note, so one compact text block can be pasted to an AI assistant instead of full transcripts.

Public posts only: no login, no cookies. One worker thread, one link at a time, polite pause between links.
Storage: <dir>/notes.jsonl, one JSON object per reel. `Deps` is injectable (tests never touch the network)."""
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from urllib.parse import urlsplit

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
MAX_URLS = 200
CAPTION_CAP = 4000
TRANSCRIPT_CAP = 8000
KINDS = ("tool", "trick", "news", "promo", "other")
HOSTS = ("tiktok.com", "instagram.com", "youtu.be", "youtube.com")
DIGEST_KEYS = ("tool", "what", "how", "claim")


# ---------- links ----------
def normalize_url(raw):
    """Canonical https URL of an allowed reel link, or "" (tracking query strings are dropped)."""
    try:
        p = urlsplit(raw.strip().strip("<>()[]\"',;"))
        host = (p.hostname or "").lower()
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not p.path.strip("/"):
        return ""
    base = next((h for h in HOSTS if host == h or host.endswith("." + h)), None)
    if not base:
        return ""
    if base == "youtube.com" and not p.path.startswith("/shorts/"):
        return ""
    host = host[4:] if host.startswith("www.") else host
    return f"https://{host}{p.path.rstrip('/')}"


def filter_links(text, existing=(), limit=MAX_URLS):
    """Allowed links from pasted text, deduped against themselves and `existing` (already-stored URLs)."""
    seen = {normalize_url(u) for u in existing}
    out = []
    for tok in re.split(r"[\s,]+", text or ""):
        u = normalize_url(tok) if tok.lower().startswith("http") else ""
        if u and u not in seen:
            seen.add(u)
            out.append(u)
            if len(out) >= limit:
                break
    return out


# ---------- digest ----------
def _s(v, n=300):
    return re.sub(r"\s+", " ", v).strip()[:n] if isinstance(v, str) else ""


def clean_digest(raw, caption=""):
    """Whatever the LLM returned (or None) -> the five digest fields, always safe to store."""
    raw = raw if isinstance(raw, dict) else {}
    kind = _s(raw.get("kind"), 20).lower()
    teaser = raw.get("teaser")
    out = {k: _s(raw.get(k)) for k in DIGEST_KEYS}
    out["kind"] = kind if kind in KINDS else "other"
    out["teaser"] = teaser is True or (isinstance(teaser, str) and teaser.strip().lower() == "true")
    if not out["what"]:
        out["what"] = _s(caption, 160)  # caption-only fallback
    return out


def build_prompt(caption, transcript):
    return (
        "A short social video (reel). Use its caption and spoken transcript to describe it. "
        "Reply with JSON only: {\"tool\": \"product/repo/skill name, or empty\", "
        "\"what\": \"one sentence: what it does\", "
        "\"how\": \"install command, repo or link if stated, else empty\", "
        "\"claim\": \"the main claim or trick in one sentence\", "
        "\"kind\": \"tool|trick|news|promo|other\", "
        "\"teaser\": true when the reel only teases and hides the actual method (e.g. 'comment X for the link'), else false}\n\n"
        f"CAPTION:\n{caption[:1500]}\n\nTRANSCRIPT:\n{transcript[:3000]}\n")


def tool_key(tool):
    return re.sub(r"[^a-z0-9]", "", (tool or "").lower())


# ---------- merge + export ----------
def group_notes(notes):
    """Done notes grouped by tool name (case/punctuation-insensitive). No tool = its own group."""
    groups, by_key = [], {}
    for n in notes:
        if n.get("status") != "done":
            continue
        k = tool_key(n.get("tool"))
        if k and k in by_key:
            by_key[k].append(n)
        else:
            g = [n]
            groups.append(g)
            if k:
                by_key[k] = g
    return groups


def _first(g, key):
    return next((n[key] for n in g if n.get(key)), "")


def _cap(text, n):
    w = (text or "").split()
    return " ".join(w[:n]).rstrip(" .,;:-") if len(w) > n else " ".join(w).rstrip(" .")


def _words(text):
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}


def export_line(g):
    tool = _first(g, "tool")
    who = tool or _first(g, "uploader") or "unknown"
    what, claim = _first(g, "what"), _first(g, "claim")
    cw = _words(claim)
    if cw and len(cw & _words(what)) / len(cw) >= 0.6:
        claim = ""  # the claim only repeats the description
    line = f"- {who}: {_cap('; '.join(x.rstrip('. ') for x in (what, claim) if x), 18) or '(no description)'}"
    if _first(g, "how"):
        line += f" | how: {_cap(_first(g, 'how'), 12)}"
    if all(n.get("teaser") for n in g):
        line += " [teaser]"
    more = f", +{len(g) - 1} more" if len(g) > 1 else ""
    return f"{line} ({g[0]['url']}{more})"


def export_text(notes, only_new=False):
    """(text, groups_exported). Caller marks the returned groups exported."""
    groups = group_notes(notes)
    if only_new:
        groups = [g for g in groups if not all(n.get("exported") for n in g)]
    # noise: no tool name, no claim, and only promo/other kinds
    keep = [g for g in groups if tool_key(_first(g, "tool")) or _first(g, "claim")
            or any(n.get("kind") not in ("promo", "other") for n in g)]
    head = f"Reel notes: {len(keep)} notes from {sum(len(g) for g in keep)} reels ({len(groups) - len(keep)} skipped as noise)"
    return "\n".join([head] + [export_line(g) for g in keep]), keep


# ---------- storage ----------
class Store:
    def __init__(self, folder):
        self.path = os.path.join(folder, "notes.jsonl")
        self.lock = threading.RLock()

    def load(self):
        with self.lock:
            try:
                with open(self.path, encoding="utf-8") as f:
                    rows = [json.loads(x) for x in f if x.strip()]
            except FileNotFoundError:
                return []
            return [r for r in rows if isinstance(r, dict)]

    def save(self, rows):
        with self.lock:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
            os.replace(tmp, self.path)

    def add(self, urls):
        with self.lock:
            rows = self.load()
            new = filter_links(" ".join(urls), [r.get("url", "") for r in rows])
            for u in new:
                rows.append({"id": uuid.uuid4().hex[:8], "url": u, "status": "queued", "error": "", "uploader": "",
                             "likes": None, "duration": None, "caption": "", "transcript": "", "tool": "", "what": "",
                             "how": "", "claim": "", "kind": "other", "teaser": False, "exported": False,
                             "created": time.time()})
            if new:
                self.save(rows)
            return len(new)

    def update(self, nid, **fields):
        with self.lock:
            rows = self.load()
            for r in rows:
                if r.get("id") == nid:
                    r.update(fields)
            self.save(rows)

    def delete(self, nid):
        with self.lock:
            rows = self.load()
            keep = [r for r in rows if r.get("id") != nid]
            if len(keep) != len(rows):
                self.save(keep)
            return len(keep) != len(rows)

    def next_queued(self):
        return next((r for r in self.load() if r.get("status") == "queued"), None)

    def requeue_stale(self):
        with self.lock:
            rows = self.load()
            for r in rows:
                if r.get("status") == "working":
                    r["status"] = "queued"
            self.save(rows)

    def export(self, only_new):
        with self.lock:
            rows = self.load()
            text, groups = export_text(rows, only_new)
            if only_new and groups:
                ids = {n["id"] for g in groups for n in g}
                for r in rows:
                    if r.get("id") in ids:
                        r["exported"] = True
                self.save(rows)
            return text, len(groups)


# ---------- real dependencies ----------
def _ytdlp():
    exe = os.path.join(os.path.dirname(sys.executable), "yt-dlp.exe" if os.name == "nt" else "yt-dlp")
    return exe if os.path.exists(exe) else (shutil.which("yt-dlp") or "yt-dlp")


def _run(args, timeout):
    return subprocess.run([_ytdlp(), "--no-warnings", *args], capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace", creationflags=NO_WINDOW)


def fetch_meta(url):
    r = _run(["-j", "--no-playlist", url], 90)
    line = next((x for x in r.stdout.splitlines() if x.strip().startswith("{")), "")
    if not line:
        raise RuntimeError((r.stderr.strip().splitlines() or ["yt-dlp returned nothing"])[-1][:300])
    j = json.loads(line)
    likes = j.get("like_count")
    return {"uploader": _s(j.get("uploader") or j.get("channel") or j.get("uploader_id"), 80),
            "likes": likes if isinstance(likes, int) else None,
            "duration": j.get("duration"),
            "caption": (j.get("description") or j.get("title") or "")[:CAPTION_CAP]}


def make_transcriber(gpu_lock, model_size="small"):
    """Audio -> text. Always attempts the download (Instagram reports no duration even for videos);
    any failure means caption-only. Holds the app's GPU lock only while whisper runs."""
    def run(url):
        tmp = tempfile.mkdtemp(prefix="reel_")
        wav = None
        try:
            _run(["--no-playlist", "-f", "ba/b", "-x", "--audio-format", "m4a", "-o", os.path.join(tmp, "a.%(ext)s"), url], 180)
            files = [os.path.join(tmp, f) for f in os.listdir(tmp)]
            if not files:
                return ""
            from . import transcribe as T
            with gpu_lock:
                words, _dur, wav = T.transcribe(files[0], model_size, prefer_cuda=True)
            return " ".join(w["word"] for w in words)[:TRANSCRIPT_CAP]
        finally:
            if wav and os.path.exists(wav):
                os.remove(wav)
            shutil.rmtree(tmp, ignore_errors=True)
    return run


def make_digester(default_model="llama3.1:8b"):
    def run(caption, transcript):
        from . import pick as P
        return P._llm_json(build_prompt(caption, transcript), P.title_model(default_model), 0.2, num_ctx=4096)
    return run


class Deps:
    def __init__(self, gpu_lock=None):
        gpu_lock = gpu_lock or threading.Lock()
        self.meta = fetch_meta
        self.transcribe = make_transcriber(gpu_lock)
        self.digest = make_digester()
        self.pause = lambda: time.sleep(random.uniform(4, 9))  # polite gap between links
        self.ready = lambda: None  # the server swaps in a gate that waits while Ollama is down


# ---------- worker ----------
def eta(rows, pause_s=6.5, default_s=60.0):
    """Seconds until the queue is done: average time of the last 10 finished reels (plus the pause
    between links) x reels left. None when nothing is left."""
    left = sum(1 for r in rows if r.get("status") in ("queued", "working"))
    if not left:
        return None
    took = [r["finished"] - r["started"] for r in rows if r.get("finished") and r.get("started")][-10:]
    per = (sum(took) / len(took) if took else default_s) + pause_s
    return round(left * per)


def process(store, note, d):
    nid = note["id"]
    store.update(nid, status="working", error="", started=time.time())
    try:
        meta = d.meta(note["url"])
    except Exception as e:  # noqa: BLE001
        store.update(nid, status="failed", error=str(e)[:300], finished=time.time())
        return
    caption = meta.get("caption") or ""
    try:
        transcript = d.transcribe(note["url"]) or ""
    except Exception:  # noqa: BLE001
        transcript = ""
    try:
        raw = d.digest(caption, transcript)
    except Exception:  # noqa: BLE001
        raw = None
    store.update(nid, status="done", finished=time.time(), uploader=meta.get("uploader", ""), likes=meta.get("likes"),
                 duration=meta.get("duration"), caption=caption, transcript=transcript, **clean_digest(raw, caption))


class Worker:
    def __init__(self, store, deps):
        self.store, self.d = store, deps
        self.current = ""
        self._lock = threading.Lock()
        self._thread = None

    def run_pending(self):
        while True:
            note = self.store.next_queued()
            if not note:
                break
            getattr(self.d, "ready", lambda: None)()  # blocks while the LLM is down; the note stays queued
            self.current = note["url"]
            try:
                process(self.store, note, self.d)
            finally:
                self.current = ""
            if self.store.next_queued():
                self.d.pause()

    def kick(self):
        """Start the background thread if there is queued work and none is running."""
        with self._lock:
            if (self._thread and self._thread.is_alive()) or not self.store.next_queued():
                return
            self._thread = threading.Thread(target=self.run_pending, daemon=True, name="reelnotes")
            self._thread.start()

    def state(self):
        return {"running": bool(self._thread and self._thread.is_alive()), "current": self.current}

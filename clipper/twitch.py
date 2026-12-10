"""Twitch live auto-clipping, pure logic (no network, no processes): watch list,
chat-hype signal, clip dedupe across chunk overlaps, disk guard, fair queue, session store.

Read-only use of Twitch: public live status + anonymous chat read + public HLS only."""
import json
import os
import re
import tempfile
import threading
from collections import deque
from urllib.parse import unquote, urlparse

from . import layout as LAY
from .captions import CAPTION_PRESETS

LOGIN_RE = re.compile(r"^[a-z0-9_]{3,25}$")
LOCK = threading.RLock()

DEFAULT_SETTINGS = {
    "poll_s": 60, "max_concurrent_recordings": 2, "min_free_gb": 15.0,
    "keep_raw": False, "overlap_s": 30, "quality": "720p60,720p,480p,best",
}
QUALITY_RE = re.compile(r"^[A-Za-z0-9_,]{1,80}$")


def valid_login(s):
    return isinstance(s, str) and bool(LOGIN_RE.match(s))


def _num(v, lo, hi, default, label, errs, cast=int):
    if v in (None, ""):
        return default
    try:
        n = cast(v)
    except (TypeError, ValueError):
        errs.append(f"{label} must be a number")
        return default
    if not lo <= n <= hi:
        errs.append(f"{label} must be between {lo} and {hi}")
        return default
    return n


def validate_settings(data, base=None):
    errs, d = [], dict(base or DEFAULT_SETTINGS)
    data = data if isinstance(data, dict) else {}
    d["poll_s"] = _num(data.get("poll_s"), 15, 3600, d["poll_s"], "poll_s", errs)
    d["max_concurrent_recordings"] = _num(data.get("max_concurrent_recordings"), 1, 4,
                                          d["max_concurrent_recordings"], "max_concurrent_recordings", errs)
    d["min_free_gb"] = _num(data.get("min_free_gb"), 0, 10000, d["min_free_gb"], "min_free_gb", errs, float)
    d["overlap_s"] = _num(data.get("overlap_s"), 0, 120, d["overlap_s"], "overlap_s", errs)
    if "keep_raw" in data:
        d["keep_raw"] = bool(data["keep_raw"])
    q = data.get("quality", d["quality"])
    if not isinstance(q, str) or not QUALITY_RE.match(q):
        errs.append("quality is invalid")
    else:
        d["quality"] = q
    return d, errs


YT_HANDLE_RE = re.compile(r"^[\w.\-]{3,30}$")
YT_UC_RE = re.compile(r"^UC[\w-]{22}$")
YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}


def parse_youtube_channel(raw):
    """'@name', 'name' or a youtube.com channel URL -> (canonical url, channel key), else ('', '').
    The key is 'yt_' + sanitized handle (lowercase a-z0-9_, 25 chars max) so it passes valid_login."""
    raw = str(raw or "").strip()
    ident = ""
    if re.match(r"(https?://|(www\.|m\.)?youtube\.com)", raw, re.I):
        try:
            u = urlparse(raw if "//" in raw else "https://" + raw)
        except ValueError:
            return "", ""
        seg = [x for x in u.path.split("/") if x]
        if (u.hostname or "").lower() not in YT_HOSTS or not seg:
            return "", ""
        if seg[0].startswith("@"):
            ident = seg[0]
        elif seg[0] == "channel" and len(seg) > 1:
            ident = seg[1]
    else:
        ident = raw if raw.startswith("@") else "@" + raw
    if ident.startswith("@"):
        h = unquote(ident[1:])
        if not YT_HANDLE_RE.match(h):
            return "", ""
        url, name = f"https://www.youtube.com/@{h}", h
    elif YT_UC_RE.match(ident):
        url, name = f"https://www.youtube.com/channel/{ident}", ident
    else:
        return "", ""
    return url, "yt_" + re.sub(r"[^a-z0-9_]", "_", name.lower())[:22]


def validate_channel(data, base=None):
    """Return (clean_channel, errors). Unknown keys dropped, every value clamped."""
    errs = []
    if not isinstance(data, dict):
        return {}, ["body must be an object"]
    b = base or {}
    platform = data.get("platform", b.get("platform", "twitch"))
    url = ""
    if platform == "youtube":
        url, login = parse_youtube_channel(data.get("url", b.get("url", "")))
        if not url:
            errs.append("enter a YouTube @handle or channel URL")
    else:
        platform = "twitch"
        login = str(data.get("login", b.get("login", ""))).strip().lower().lstrip("@")
        if not valid_login(login):
            errs.append("login must be 3-25 characters: a-z, 0-9, _")
    asp = data.get("aspects", b.get("aspects") or ["9:16"])
    asp = [a for a in dict.fromkeys(asp if isinstance(asp, list) else []) if a in LAY.ASPECTS]
    reframe = data.get("reframe", b.get("reframe", "auto"))
    cap = data.get("caption_style", b.get("caption_style", "karaoke"))
    if reframe not in LAY.REFRAMES:
        errs.append("unknown reframe mode")
        reframe = "auto"
    if cap not in CAPTION_PRESETS:
        errs.append("unknown caption preset")
        cap = "karaoke"
    slug = data.get("source_slug", b.get("source_slug", ""))
    if slug and not re.match(r"^[a-z0-9][a-z0-9-]{0,39}$", str(slug)):
        errs.append("bad source profile")
        slug = ""
    notes = str(data.get("notes", b.get("notes", "")) or "")
    credit = str(data.get("credit", b.get("credit", "")) or "")
    if len(notes) > 1000 or len(credit) > 300:
        errs.append("notes/credit too long")
    clean = {
        "login": login,
        "platform": platform,
        "url": url,  # YouTube channel page; empty for Twitch
        "enabled": bool(data.get("enabled", b.get("enabled", True))),
        "source_slug": slug or "",
        "credit": credit[:300],
        "caption_style": cap,
        "aspects": asp or ["9:16"],
        "reframe": reframe,
        "min_score": _num(data.get("min_score", b.get("min_score")), 0, 100, 72, "min_score", errs),
        "max_clips": _num(data.get("max_clips", b.get("max_clips")), 1, 200, 20, "max_clips", errs),
        "chunk_s": _num(data.get("chunk_s", b.get("chunk_s")), 60, 3600, 600, "chunk_s", errs),
        # reminder only, never blocks recording
        "permission": bool(data.get("permission", b.get("permission", False))),
        # where this streamer's facecam overlay sits; auto reframe splits cam-on-top when it is on screen
        "cam_box": LAY.clamp_box(data.get("cam_box", b.get("cam_box"))) if data.get("cam_box", b.get("cam_box")) else None,
        "notes": notes[:1000],
        # our spoken intro + verdict: None = follow the source profile / global default
        "voice": (None if data.get("voice", b.get("voice")) is None else bool(data.get("voice", b.get("voice")))),
    }
    return clean, errs


class Watchlist:
    """watchlist.json: {"settings": {...}, "channels": [...]}, atomic writes."""

    def __init__(self, path):
        self.path = path
        self.settings = dict(DEFAULT_SETTINGS)
        self.channels = {}
        self.load()

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            return
        self.settings, _ = validate_settings(d.get("settings"), DEFAULT_SETTINGS)
        for c in d.get("channels", []):
            clean, errs = validate_channel(c)
            if not errs:
                self.channels[clean["login"]] = clean

    def save(self):
        with LOCK:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(self.path), suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"settings": self.settings, "channels": list(self.channels.values())}, f, indent=2)
            os.replace(tmp, self.path)

    def add(self, data):
        clean, errs = validate_channel(data)
        if not errs and clean["login"] in self.channels:
            errs = ["channel already in the watch list"]
        if errs:
            return None, errs
        self.channels[clean["login"]] = clean
        self.save()
        return clean, []

    def update(self, login, data):
        if login not in self.channels:
            return None, ["channel not found"]
        clean, errs = validate_channel({**data, "login": login}, self.channels[login])
        if errs:
            return None, errs
        self.channels[login] = clean
        self.save()
        return clean, []

    def remove(self, login):
        if self.channels.pop(login, None) is None:
            return False
        self.save()
        return True

    def set_settings(self, data):
        s, errs = validate_settings(data, self.settings)
        if errs:
            return None, errs
        self.settings = s
        self.save()
        return s, []


# ---------- chat hype signal ----------
HYPE_TOKENS = {
    "lul", "lulw", "kekw", "omegalul", "pog", "pogchamp", "poggers", "pogu", "pepelaugh", "w", "ww",
    "wwww", "clip", "clipit", "lmao", "lmfao", "lol", "icant", "wtf", "insane", "cracked", "gg",
    "ez", "monka", "monkas", "omg", "nooo", "noooo", "holy", "huge", "cinema", "sheesh", "ratjam",
}


def hype_weight(text):
    """1.0 per message, extra for emote/keyword bursts ('LUL', 'KEKW', 'W', 'clip it'...)."""
    low = str(text).lower()
    toks = re.findall(r"[a-z0-9_]+", low)
    w = 1.0
    if "clip it" in low or "clip that" in low:
        w += 2.0
    elif any(t in HYPE_TOKENS for t in toks):
        w += 1.0
    return w


def parse_privmsg(line):
    """Text of an IRC PRIVMSG line, else None. Username is deliberately not kept."""
    m = re.search(r" PRIVMSG #\S+ :(.*)$", line.rstrip("\r\n"))
    return m.group(1) if m else None


def chat_peaks(msgs, t0, duration, win=5, min_gap=20.0, k=2.5, min_total=6.0, max_peaks=20):
    """Find chat bursts. msgs: [(epoch, text)], t0: epoch of file second 0.
    Returns [{time (end of burst, file seconds), strength 0..1, rate (msgs/s)}], strongest first."""
    n = int(duration) + 1
    if n < win + 2:
        return []
    sec = [0.0] * n
    cnt = [0] * n
    for t, text in msgs:
        i = int(t - t0)
        if 0 <= i < n:
            sec[i] += hype_weight(text)
            cnt[i] += 1
    roll = []
    run = 0.0
    for i in range(n):  # trailing window sum: peaks at the END of a burst
        run += sec[i] - (sec[i - win] if i >= win else 0.0)
        roll.append(run)
    mean = sum(roll) / n
    std = (sum((v - mean) ** 2 for v in roll) / n) ** 0.5
    thr = max(mean + k * std, min_total)
    vmax = max(roll)
    peaks = []
    for i in sorted(range(n), key=lambda j: roll[j], reverse=True):
        v = roll[i]
        if v < thr:
            break
        if all(abs(i - p["time"]) >= min_gap for p in peaks):
            strength = 0.4 if vmax <= thr else 0.4 + 0.6 * (v - thr) / (vmax - thr)
            rate = sum(cnt[max(0, i - win + 1): i + 1]) / win
            peaks.append({"time": float(i), "strength": round(min(1.0, strength), 3), "rate": round(rate, 2)})
        if len(peaks) >= max_peaks:
            break
    return peaks


def shift_peaks(peaks, shift=8.0, before=15.0, after=3.0):
    """Chat reacts a few seconds AFTER the moment: move each peak back and give a window."""
    out = []
    for p in peaks:
        t = p["time"]
        out.append({"time": max(0.0, t - shift), "strength": p["strength"],
                    "win_start": max(0.0, t - before), "win_end": max(0.0, t - after)})
    return sorted(out, key=lambda m: m["time"])


# ---------- dedupe across chunk overlaps ----------
def overlap_ratio(a, b):
    """Overlap seconds / the shorter clip's length, on stream timeline (abs_start/abs_end)."""
    ov = min(a["abs_end"], b["abs_end"]) - max(a["abs_start"], b["abs_start"])
    short = min(a["abs_end"] - a["abs_start"], b["abs_end"] - b["abs_start"])
    return ov / short if ov > 0 and short > 0 else 0.0


def merge_clips(existing, new, cap=20, ratio=0.5):
    """Fold `new` clips into a session. Returns (added, removed_existing).
    A new clip overlapping an existing one is a duplicate: the higher score wins.
    Distinct new clips are added best-first until `cap` total (existing are never evicted for the cap)."""
    working, added, removed = list(existing), [], []
    for n in sorted(new, key=lambda c: c.get("score", 0), reverse=True):
        hits = [e for e in working if overlap_ratio(e, n) >= ratio]
        if hits:
            if n.get("score", 0) > max(h.get("score", 0) for h in hits):
                for h in hits:
                    working.remove(h)
                    if h in added:
                        added.remove(h)
                    else:
                        removed.append(h)
                working.append(n)
                added.append(n)
        elif len(working) < cap:
            working.append(n)
            added.append(n)
    return added, removed


# ---------- disk guard ----------
class DiskGuard:
    """Pause below min_free_gb, resume once there's `margin` GB of headroom (no flapping)."""

    def __init__(self, margin=1.0):
        self.paused, self.margin = False, margin

    def check(self, free_gb, min_free_gb):
        if self.paused:
            if free_gb >= min_free_gb + self.margin:
                self.paused = False
        elif free_gb < min_free_gb:
            self.paused = True
        return self.paused


# ---------- fair processing queue ----------
class FairQueue:
    """FIFO per channel; the next job comes from the channel served least recently."""

    def __init__(self):
        self.q, self.last, self.seq = {}, {}, 0
        self.lock = threading.Lock()

    def push(self, key, item):
        with self.lock:
            self.q.setdefault(key, deque()).append(item)

    def _next_key(self, q, last):
        keys = [k for k, d in q.items() if d]
        return min(keys, key=lambda k: last.get(k, 0)) if keys else None

    def pop(self):
        with self.lock:
            k = self._next_key(self.q, self.last)
            if k is None:
                return None
            self.seq += 1
            self.last[k] = self.seq
            return k, self.q[k].popleft()

    def order(self):
        """Service order of everything queued: [(key, item)]."""
        with self.lock:
            q = {k: deque(d) for k, d in self.q.items()}
            last, seq, out = dict(self.last), self.seq, []
            while (k := self._next_key(q, last)) is not None:
                seq += 1
                last[k] = seq
                out.append((k, q[k].popleft()))
            return out

    def drop(self, pred):
        with self.lock:
            for d in self.q.values():
                for it in [i for i in d if pred(i)]:
                    d.remove(it)


# ---------- session store ----------
def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def read_chat(path):
    """[(epoch, text)] from a chat.jsonl log (bad lines skipped)."""
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                    out.append((float(d["t"]), str(d["m"])))
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    return out


CHUNK_RE = re.compile(r"^r(\d+)_(\d{4})\.ts$")

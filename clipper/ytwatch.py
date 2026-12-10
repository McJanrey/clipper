"""YouTube upload watcher: poll a channel's free public Atom feed and report new normal videos
(no Shorts, nothing live or upcoming). Pure logic + thin network adapters; `Deps` is injectable.

Per-source state lives in <sources dir>/watch/<slug>.json (a subfolder, so list_profiles never sees it):
    {"seen": [video ids, last 200], "last_check": ts, "last_error": ""}"""
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

from . import twitch as T

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0.0.0 Safari/537.36")
COOKIE = "SOCS=CAI"  # skips the EU consent wall
FEED_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
WATCH_URL = "https://www.youtube.com/watch?v={}"
SEEN_KEEP = 200
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

CHANNEL_URL_RE = re.compile(r"/channel/(UC[\w-]{22})")
HTML_ID_RES = (re.compile(r'"channelId":"(UC[\w-]{22})"'),
               re.compile(r'<meta itemprop="identifier" content="(UC[\w-]{22})"'))
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}


# ---------- network adapters (thin) ----------
def http_get(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Cookie": COOKIE, "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None  # surface the 30x as an HTTPError instead of following it


SHORT_MAX_S = 180  # YouTube Shorts are at most 3 minutes


def shorts_status(video_id):
    """200 = a Short, 303 = a normal video (kept HTTP-style for the callers/tests).
    By length: /shorts/<id> answers 200 for every video now (checked 2026-12-10), so the URL test is useless."""
    out = _ytdlp_run(["--no-playlist", "--print", "duration", WATCH_URL.format(video_id)])
    try:
        return 200 if 0 < float(out.splitlines()[-1]) <= SHORT_MAX_S else 303
    except (ValueError, IndexError):
        return 303  # unknown length: treat as a normal video, the clip job decides


def _ytdlp():
    exe = os.path.join(os.path.dirname(sys.executable), "yt-dlp.exe" if os.name == "nt" else "yt-dlp")
    return exe if os.path.exists(exe) else (shutil.which("yt-dlp") or "yt-dlp")


def _ytdlp_run(args, timeout=60):
    return subprocess.run([_ytdlp(), *args], capture_output=True, text=True, timeout=timeout,
                          creationflags=NO_WINDOW).stdout.strip()


def ytdlp_channel_id(url):
    return (_ytdlp_run(["--print", "channel_id", "--playlist-items", "1", url]).splitlines() or [""])[0]


def ytdlp_live_status(video_id):
    return _ytdlp_run(["--no-playlist", "--print", "live_status", WATCH_URL.format(video_id)])


class Deps:
    """Everything that touches the outside world. Tests replace these."""
    get = staticmethod(http_get)
    shorts_status = staticmethod(shorts_status)
    ytdlp_channel_id = staticmethod(ytdlp_channel_id)
    live_status = staticmethod(ytdlp_live_status)


# ---------- pure parsing ----------
def channel_id_from_url(url):
    m = CHANNEL_URL_RE.search(url or "")
    return m.group(1) if m else ""


def channel_id_from_html(html):
    for rx in HTML_ID_RES:
        m = rx.search(html or "")
        if m:
            return m.group(1)
    return ""


def parse_feed(xml_text):
    """[{id, title, published}] in feed order (newest first). Bad XML -> ValueError."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise ValueError(f"feed is not valid XML: {e}") from e
    out = []
    for en in root.findall("a:entry", NS):
        vid = (en.findtext("yt:videoId", "", NS) or "").strip()
        if vid:
            out.append({"id": vid, "title": (en.findtext("a:title", "", NS) or "").strip(),
                        "published": (en.findtext("a:published", "", NS) or "").strip()})
    return out


def new_entries(entries, seen):
    """Unseen entries, oldest first (so clips queue in upload order)."""
    s = set(seen)
    return [e for e in reversed(entries) if e["id"] not in s]


def title_is_short(title):
    return bool(re.search(r"#shorts?\b", title or "", re.I))


# ---------- resolve + poll ----------
def resolve_channel_id(url, d=None):
    """UC id from the URL itself, else the channel page, else yt-dlp. '' if all fail."""
    d = d or Deps()
    cid = channel_id_from_url(url)
    if cid:
        return cid
    try:
        cid = channel_id_from_html(d.get(url))
    except Exception:  # noqa: BLE001 - fall through to yt-dlp
        cid = ""
    if cid:
        return cid
    try:
        cid = (d.ytdlp_channel_id(url) or "").strip()
    except Exception:  # noqa: BLE001
        cid = ""
    return cid if re.fullmatch(r"UC[\w-]{22}", cid) else ""


def poll(profile, state, can_queue=True, d=None):
    """One check. Mutates `state` (seen/last_error) and profile['channel_id'] (if just resolved).
    Returns watch URLs to clip now. The first check only seeds `seen` (no backfill of old videos).
    Raises on a feed-level failure; per-video failures leave that id unseen and go to last_error."""
    d = d or Deps()
    state["last_error"] = ""
    cid = profile.get("channel_id") or resolve_channel_id(profile.get("channel_url", ""), d)
    if not cid:
        raise ValueError("could not find the channel id for this Channel URL")
    profile["channel_id"] = cid
    entries = parse_feed(d.get(FEED_URL.format(cid)))
    if state.get("seen") is None:
        state["seen"] = [e["id"] for e in entries][-SEEN_KEEP:]
        return []
    urls = []
    if not can_queue:  # a batch for this source is still running; try again next poll
        return urls
    for e in new_entries(entries, state["seen"]):
        try:
            if not (title_is_short(e["title"]) or d.shorts_status(e["id"]) == 200):
                if d.live_status(e["id"]) in ("is_live", "is_upcoming"):
                    continue  # not mine to clip yet; stays unseen
                urls.append(WATCH_URL.format(e["id"]))
        except Exception as ex:  # noqa: BLE001 - retry this id next poll
            state["last_error"] = f"{e['id']}: {str(ex)[:100]}"
            continue
        state["seen"].append(e["id"])
    state["seen"] = state["seen"][-SEEN_KEEP:]
    return urls


# ---------- state files ----------
def state_path(sources_dir, slug):
    return os.path.join(str(sources_dir), "watch", slug + ".json")


def load_state(sources_dir, slug):
    s = T.load_json(state_path(sources_dir, slug), None)
    return s if isinstance(s, dict) else {"seen": None, "last_check": 0, "last_error": ""}


def save_state(sources_dir, slug, state):
    T.save_json(state_path(sources_dir, slug), state)


def reset_state(sources_dir, slug):
    try:
        os.remove(state_path(sources_dir, slug))
    except OSError:
        pass


def touch(state, now=None):
    state["last_check"] = now or time.time()

"""Pull Shorts stats (views, likes, subs gained) from the user's own YouTube channel into tracker.csv.

OAuth 2.0 "installed app" flow done by hand (loopback redirect + PKCE), so no google libraries.
Files live OUTSIDE the repo in %LOCALAPPDATA%/Clipper/youtube/: client_secret.json (copied in once)
and token.json (written after sign-in). Never log either.

NOTE: while the Google Cloud OAuth consent screen is in "Testing" status, refresh tokens expire
after 7 days, so a reconnect may be needed weekly until the app is published.
"""
import base64
import difflib
import hashlib
import http.server
import json
import os
import re
import secrets
import threading
import time
import webbrowser
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from . import sources as SRC

SCOPES = ["https://www.googleapis.com/auth/youtube.readonly",
          "https://www.googleapis.com/auth/yt-analytics.readonly"]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
YT = "https://www.googleapis.com/youtube/v3"
ANALYTICS = "https://youtubeanalytics.googleapis.com/v2/reports"
SHORT_MAX_S = 180
MAX_VIDEOS = 200
MATCH_MIN = 0.85
CONNECT_TIMEOUT_S = 300

YT_DIR = Path(os.environ.get("CLIPPER_YT_DIR") or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Clipper" / "youtube")
_transport = None            # tests inject an httpx.MockTransport
_state = {"connecting": False, "error": None}
_state_lock = threading.Lock()


class YTError(Exception):
    """Message is shown to the user as is."""


# ---------- config + token files ----------
def _secret_path():
    return YT_DIR / "client_secret.json"


def _token_path():
    return YT_DIR / "token.json"


def _client_cfg():
    try:
        d = json.loads(_secret_path().read_text(encoding="utf-8"))
        c = d.get("installed") or d.get("web") or {}
        return c["client_id"], c["client_secret"]
    except (OSError, ValueError, KeyError):
        raise YTError(f"No Google OAuth client found. Copy client_secret.json into {YT_DIR}") from None


def _load_token():
    try:
        return json.loads(_token_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_token(tok):
    YT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _token_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(tok), encoding="utf-8")
    os.replace(tmp, _token_path())


def _http():
    return httpx.Client(timeout=30, transport=_transport)


def _token_request(data):
    cid, secret = _client_cfg()
    with _http() as c:
        r = c.post(TOKEN_URL, data={**data, "client_id": cid, "client_secret": secret})
    j = _json(r)
    if r.status_code != 200:
        if j.get("error") == "invalid_grant":
            raise YTError("Google sign-in expired or was revoked. Click Reconnect YouTube.")
        raise YTError(f"Google sign-in failed: {j.get('error_description') or j.get('error') or r.status_code}")
    return j


def _json(r):
    try:
        j = r.json()
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def _access_token():
    tok = _load_token()
    if not tok.get("refresh_token"):
        raise YTError("YouTube is not connected. Click Connect YouTube.")
    if tok.get("access_token") and tok.get("expires_at", 0) > time.time() + 60:
        return tok["access_token"]
    j = _token_request({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
    tok.update(access_token=j["access_token"], expires_at=time.time() + int(j.get("expires_in", 3600)))
    _save_token(tok)
    return tok["access_token"]


# ---------- API calls ----------
def _get(url, params, api):
    """GET with bearer token; turn Google errors into actionable YTError. `api` names the API to enable."""
    with _http() as c:
        r = c.get(url, params=params, headers={"Authorization": f"Bearer {_access_token()}"})
    if r.status_code == 200:
        return _json(r)
    e = _json(r).get("error") or {}
    reasons = {x.get("reason") for x in (e.get("errors") or []) if isinstance(x, dict)}
    msg = e.get("message", "") if isinstance(e, dict) else str(e)
    if r.status_code == 401:
        raise YTError("Google rejected the saved sign-in. Click Reconnect YouTube.")
    if reasons & {"accessNotConfigured", "SERVICE_DISABLED"} or "has not been used" in msg:
        raise YTError(f"{api} is not enabled. Enable \"{api}\" in the Google Cloud project that owns client_secret.json, then try again.")
    if reasons & {"quotaExceeded", "rateLimitExceeded", "dailyLimitExceeded"} or r.status_code == 429:
        raise YTError("YouTube API quota exceeded. Try again tomorrow.")
    if r.status_code == 403 and ("insufficient" in msg.lower() or "insufficientPermissions" in reasons):
        raise YTError("Missing YouTube permissions. Click Reconnect YouTube and tick every box.")
    raise YTError(f"{api} error {r.status_code}: {msg or 'request failed'}")


# ---------- connect ----------
def _pkce():
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def connect(on_url=None, open_browser=True):
    """Blocking: loopback server, consent URL, wait up to 5 min for the code, save token.
    `on_url(auth_url)` is called as soon as the URL exists. Returns status()."""
    cid, _ = _client_cfg()
    got = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            if "code" in q or "error" in q:
                got.update(q)
            ok = "code" in q
            body = ("<h2>YouTube connected. You can close this tab.</h2>" if ok else "<h2>Waiting for sign-in...</h2>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    srv.timeout = 1
    redirect = f"http://127.0.0.1:{srv.server_port}/"
    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(16)
    url = AUTH_URL + "?" + urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": " ".join(SCOPES),
        "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
        "access_type": "offline", "prompt": "consent"})
    with _state_lock:
        _state.update(connecting=True, error=None)
    try:
        if on_url:
            on_url(url)
        if open_browser:
            webbrowser.open(url)
        deadline = time.time() + CONNECT_TIMEOUT_S
        while time.time() < deadline and not got:
            srv.handle_request()
        if not got:
            raise YTError("Sign-in timed out. Click Connect YouTube to try again.")
        if got.get("error") or got.get("state") != state:
            raise YTError(f"Google sign-in was cancelled or refused ({got.get('error', 'bad state')}).")
        j = _token_request({"grant_type": "authorization_code", "code": got["code"],
                            "code_verifier": verifier, "redirect_uri": redirect})
        if not j.get("refresh_token"):
            raise YTError("Google did not return a refresh token. Remove Clipper at myaccount.google.com/permissions and connect again.")
        _save_token({"access_token": j["access_token"], "refresh_token": j["refresh_token"],
                     "expires_at": time.time() + int(j.get("expires_in", 3600))})
        try:
            _remember_channel(_channel())
        except YTError:
            pass  # connected anyway; the sync reports the API problem
    except YTError as e:
        with _state_lock:
            _state["error"] = str(e)
    finally:
        srv.server_close()
        with _state_lock:
            _state["connecting"] = False
    return status()


def status():
    tok = _load_token()
    with _state_lock:
        return {"connected": bool(tok.get("refresh_token")), "channel": tok.get("channel"),
                "error": _state["error"], "connecting": _state["connecting"]}


def _remember_channel(ch):
    tok = _load_token()
    if tok:
        tok["channel"] = ch["title"]
        _save_token(tok)


# ---------- helpers ----------
def parse_duration(s):
    """ISO-8601 duration (PT1M5S, PT45S, P1DT2H) -> seconds."""
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", s or "")
    if not m:
        return 0
    d, h, mi, sec = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + sec


def normalize(t):
    """Lowercase, drop #hashtags, punctuation and emoji, collapse spaces."""
    t = re.sub(r"#\w+", " ", (t or "").lower())
    return " ".join("".join(ch if ch.isalnum() else " " for ch in t).split())


def match_titles(shorts, clips):
    """One-to-one: best score first. Returns [(short, clip, score)]. Needs ratio >= MATCH_MIN."""
    pairs = []
    for si, s in enumerate(shorts):
        ns = normalize(s["title"])
        for ci, c in enumerate(clips):
            nc = normalize(c["title"])
            if ns and nc:
                score = 1.0 if ns == nc else difflib.SequenceMatcher(None, ns, nc).ratio()
                if score >= MATCH_MIN:
                    pairs.append((score, si, ci))
    pairs.sort(key=lambda p: -p[0])
    used_s, used_c, out = set(), set(), []
    for score, si, ci in pairs:
        if si not in used_s and ci not in used_c:
            used_s.add(si)
            used_c.add(ci)
            out.append((shorts[si], clips[ci], score))
    return out


def _video_id(url):
    m = re.search(r"(?:shorts/|v=|youtu\.be/)([\w-]{11})", url or "")
    return m.group(1) if m else None


def _channel():
    items = _get(f"{YT}/channels", {"mine": "true", "part": "snippet,contentDetails"}, "YouTube Data API v3").get("items") or []
    if not items:
        raise YTError("This Google account has no YouTube channel.")
    it = items[0]
    return {"title": it["snippet"]["title"], "uploads": it["contentDetails"]["relatedPlaylists"]["uploads"]}


def _fetch_shorts(uploads):
    ids, token = [], None
    while len(ids) < MAX_VIDEOS:
        p = {"playlistId": uploads, "part": "contentDetails", "maxResults": 50}
        if token:
            p["pageToken"] = token
        j = _get(f"{YT}/playlistItems", p, "YouTube Data API v3")
        ids += [i["contentDetails"]["videoId"] for i in j.get("items", [])]
        token = j.get("nextPageToken")
        if not token:
            break
    shorts = []
    for i in range(0, len(ids[:MAX_VIDEOS]), 50):
        j = _get(f"{YT}/videos", {"id": ",".join(ids[i:i + 50]), "part": "snippet,statistics,contentDetails"}, "YouTube Data API v3")
        for v in j.get("items", []):
            if 0 < parse_duration(v["contentDetails"].get("duration")) <= SHORT_MAX_S:
                st = v.get("statistics", {})
                shorts.append({"id": v["id"], "title": v["snippet"]["title"],
                               "date": v["snippet"]["publishedAt"][:10], "at": v["snippet"]["publishedAt"],
                               "views": int(st.get("viewCount", 0)), "likes": int(st.get("likeCount", 0))})
    return shorts


def _subs_gained(ids):
    out = {}
    for i in range(0, len(ids), 200):
        j = _get(ANALYTICS, {"ids": "channel==MINE", "metrics": "subscribersGained", "dimensions": "video",
                             "filters": "video==" + ",".join(ids[i:i + 200]),
                             "startDate": "2005-01-01", "endDate": date.today().isoformat()}, "YouTube Analytics API")
        for vid, n in j.get("rows") or []:
            out[vid] = int(n)
    return out


# ---------- sync ----------
def sync(tracker_dir, clips):
    """clips: [{clip_file, title, source}]. Updates tracker.csv rows; returns a result dict."""
    ch = _channel()
    _remember_channel(ch)
    shorts = _fetch_shorts(ch["uploads"])
    subs, analytics_error = {}, None
    if shorts:
        try:
            subs = _subs_gained([s["id"] for s in shorts])
        except YTError as e:
            analytics_error = str(e)
    pairs = match_titles(shorts, clips)
    matched, conflicts = [], []
    with SRC.LOCK:
        rows = SRC.load_tracker(tracker_dir)
        for s, c, score in pairs:
            row = next((r for r in rows if r["clip_file"] == c["clip_file"]), None)
            if row and row.get("posted_url") and _video_id(row["posted_url"]) != s["id"]:
                conflicts.append({"clip_file": c["clip_file"], "id": s["id"], "title": s["title"], "posted_url": row["posted_url"]})
                continue
            if not row:
                row = {k: "" for k in SRC.TRACKER_FIELDS} | {"clip_file": c["clip_file"], "source": c.get("source") or "youtube"}
                rows.append(row)
            row.update(posted_url=f"https://youtube.com/shorts/{s['id']}", posted_date=s["date"], posted_at=s.get("at", ""),
                       views=str(s["views"]), likes=str(s["likes"]))
            if analytics_error is None:
                row["subs_gained"] = str(subs.get(s["id"], 0))
            matched.append({"clip_file": c["clip_file"], "id": s["id"], "title": s["title"], "score": round(score, 2),
                            "views": s["views"], "likes": s["likes"], "subs_gained": row["subs_gained"]})
        if matched:
            os.makedirs(tracker_dir, exist_ok=True)
            SRC._write_csv(SRC.tracker_path(tracker_dir), SRC.TRACKER_FIELDS, rows)
    done = {m["id"] for m in matched} | {x["id"] for x in conflicts}
    return {"channel": ch["title"], "shorts_seen": len(shorts), "matched": matched,
            "unmatched": [{"id": s["id"], "title": s["title"]} for s in shorts if s["id"] not in done],
            "conflicts": conflicts, "analytics_error": analytics_error}

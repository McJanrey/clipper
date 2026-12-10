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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from . import sources as SRC

UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"  # only files this app creates
SCOPES = ["https://www.googleapis.com/auth/youtube.readonly",
          "https://www.googleapis.com/auth/yt-analytics.readonly", UPLOAD_SCOPE]
# Google refuses YouTube + Drive scopes in one consent ("scopes that cannot be requested together"),
# so Drive has its own sign-in and token file.
DRIVE_SCOPES = [DRIVE_SCOPE]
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


def _token_path(kind="youtube"):
    return YT_DIR / ("drive_token.json" if kind == "drive" else "token.json")


def _client_cfg():
    try:
        d = json.loads(_secret_path().read_text(encoding="utf-8"))
        c = d.get("installed") or d.get("web") or {}
        return c["client_id"], c["client_secret"]
    except (OSError, ValueError, KeyError):
        raise YTError(f"No Google OAuth client found. Copy client_secret.json into {YT_DIR}") from None


def _load_token(kind="youtube"):
    try:
        return json.loads(_token_path(kind).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_token(tok, kind="youtube"):
    YT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _token_path(kind).with_suffix(".tmp")
    tmp.write_text(json.dumps(tok), encoding="utf-8")
    os.replace(tmp, _token_path(kind))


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


def _access_token(kind="youtube"):
    if kind == "drive" and not _load_token("drive").get("refresh_token"):
        kind = "youtube"  # older sign-ins may carry the Drive scope on the YouTube token
    tok = _load_token(kind)
    if not tok.get("refresh_token"):
        raise YTError("YouTube is not connected. Click Connect YouTube.")
    if tok.get("access_token") and tok.get("expires_at", 0) > time.time() + 60:
        return tok["access_token"]
    j = _token_request({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
    tok.update(access_token=j["access_token"], expires_at=time.time() + int(j.get("expires_in", 3600)))
    _save_token(tok, kind)
    return tok["access_token"]


# ---------- API calls ----------
def _get(url, params, api):
    """GET with bearer token; turn Google errors into actionable YTError. `api` names the API to enable."""
    with _http() as c:
        r = c.get(url, params=params, headers={"Authorization": f"Bearer {_access_token()}"})
    if r.status_code == 200:
        return _json(r)
    raise _api_error(r, api)


def _api_error(r, api, quota_extra=""):
    e = _json(r).get("error") or {}
    reasons = {x.get("reason") for x in (e.get("errors") or []) if isinstance(x, dict)}
    msg = e.get("message", "") if isinstance(e, dict) else str(e)
    if r.status_code == 401:
        return YTError("Google rejected the saved sign-in. Click Reconnect YouTube.")
    if reasons & {"accessNotConfigured", "SERVICE_DISABLED"} or "has not been used" in msg:
        return YTError(f"{api} is not enabled. Enable \"{api}\" in the Google Cloud project that owns client_secret.json, then try again.")
    if reasons & {"quotaExceeded", "rateLimitExceeded", "dailyLimitExceeded", "uploadLimitExceeded"} or r.status_code == 429:
        return YTError(f"YouTube API quota exceeded. {quota_extra}Try again tomorrow.")
    if r.status_code == 403 and ("insufficient" in msg.lower() or "insufficientPermissions" in reasons):
        return YTError("Missing YouTube permissions. Click Reconnect YouTube and tick every box.")
    return YTError(f"{api} error {r.status_code}: {msg or 'request failed'}")


# ---------- connect ----------
def _pkce():
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def connect(on_url=None, open_browser=True, kind="youtube"):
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
            body = (f"<h2>{'Google Drive' if kind == 'drive' else 'YouTube'} connected. You can close this tab.</h2>" if ok else "<h2>Waiting for sign-in...</h2>").encode()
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
        "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": " ".join(DRIVE_SCOPES if kind == "drive" else SCOPES),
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
        _save_token({"access_token": j["access_token"], "refresh_token": j["refresh_token"], "scope": j.get("scope", ""),
                     "expires_at": time.time() + int(j.get("expires_in", 3600))}, kind)
        if kind == "youtube":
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
        granted = str(tok.get("scope", "")).split() + str(_load_token("drive").get("scope", "")).split()
        return {"connected": bool(tok.get("refresh_token")), "channel": tok.get("channel"),
                "can_upload": UPLOAD_SCOPE in granted, "can_drive": DRIVE_SCOPE in granted,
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


def search_recent(q, now=None, hours=48):
    """Short videos matching q published in the last `hours` h: [{title, description, channel}].
    search.list costs 100 quota units a call, so callers cap how many they make."""
    now = now or datetime.now(timezone.utc)
    j = _get(f"{YT}/search", {"part": "snippet", "type": "video", "videoDuration": "short", "q": q, "maxResults": 10,
                              "publishedAfter": _iso(now - timedelta(hours=hours))}, "YouTube Data API v3")
    return [{"title": sn.get("title", ""), "description": sn.get("description", ""), "channel": sn.get("channelTitle", "")}
            for sn in (it.get("snippet") or {} for it in j.get("items") or [])]


def _subs_gained(ids):
    out = {}
    for i in range(0, len(ids), 200):
        j = _get(ANALYTICS, {"ids": "channel==MINE", "metrics": "subscribersGained", "dimensions": "video",
                             "filters": "video==" + ",".join(ids[i:i + 200]),
                             "startDate": "2005-01-01", "endDate": date.today().isoformat()}, "YouTube Analytics API")
        for vid, n in j.get("rows") or []:
            out[vid] = int(n)
    return out


def _retention(ids):
    """{video id: average % of the Short watched}; same Analytics call pattern as _subs_gained."""
    out = {}
    for i in range(0, len(ids), 200):
        j = _get(ANALYTICS, {"ids": "channel==MINE", "metrics": "averageViewPercentage", "dimensions": "video",
                             "filters": "video==" + ",".join(ids[i:i + 200]), "sort": "-averageViewPercentage",
                             "maxResults": 200, "startDate": "2005-01-01", "endDate": date.today().isoformat()},
                   "YouTube Analytics API")
        for vid, pct in j.get("rows") or []:
            out[vid] = round(float(pct), 1)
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
    by_id = {s["id"]: s for s in shorts}
    with SRC.LOCK:
        rows = SRC.load_tracker(tracker_dir)
        # rows that already know their Short update by video id, even when the clip file is gone
        for row in rows:
            v = by_id.get(_video_id(row.get("posted_url")))
            if v:
                row.update(views=str(v["views"]), likes=str(v["likes"]))
                # a scheduled Short reports its upload time until it goes public; keep the later (real) time
                if v.get("at") and v["at"] > (row.get("posted_at") or ""):
                    row.update(posted_at=v["at"], posted_date=v["date"])
                if analytics_error is None:
                    row["subs_gained"] = str(subs.get(v["id"], 0))
                matched.append({"clip_file": row["clip_file"], "id": v["id"], "title": v["title"], "score": 1.0,
                                "views": v["views"], "likes": v["likes"], "subs_gained": row.get("subs_gained", "")})
        known = {m["id"] for m in matched}
        for s, c, score in pairs:
            if s["id"] in known:
                continue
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


# ---------- schedule a Short (resumable upload, private + publishAt) ----------
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
CHUNK = 8 * 1024 * 1024
MIN_LEAD_MIN = 15
UPLOAD_RETRIES = 3
QUOTA_NOTE = "An upload costs 1,600 of the 10,000 daily units (about 6 a day). "
LOCK_WARNING = ("YouTube kept this video private and did not keep the scheduled time. Your Google Cloud project "
                "probably needs the YouTube API audit; until then publish it from YouTube Studio.")


def parse_publish_at(v, now=None):
    """UTC ISO ('...Z' / offset) or naive US Eastern 'YYYY-MM-DDTHH:MM' -> aware UTC datetime,
    at least MIN_LEAD_MIN minutes ahead."""
    now = now or datetime.now(timezone.utc)
    try:
        t = datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
    except ValueError:
        raise YTError("Pick a valid date and time.") from None
    t = t.astimezone(timezone.utc) if t.tzinfo else SRC.from_eastern(t).replace(tzinfo=timezone.utc)
    if t < now + timedelta(minutes=MIN_LEAD_MIN):
        raise YTError(f"The scheduled time must be at least {MIN_LEAD_MIN} minutes from now.")
    return t.replace(microsecond=0)


def _iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def permission_error(meta, channels):
    """Live (Twitch) clips need the channel's permission flag; anything else is allowed."""
    if (meta or {}).get("mode") != "live":
        return None
    login = meta.get("uploader") or ""
    if not (channels.get(login) or {}).get("permission"):
        return f"Clipping permission is not confirmed for {login}. Tick it on the Live page first."
    return None


def _upload_chunks(c, loc, path, total, progress, err=None, label="YouTube"):
    """PUT the file in CHUNK pieces. 308 = continue; 5xx/network error = ask the server where it stopped, up to UPLOAD_RETRIES."""
    hdr = {"Authorization": f"Bearer {_access_token()}"}
    pos, fails = 0, 0
    with open(path, "rb") as f:
        while True:
            try:
                if fails:
                    r = c.put(loc, content=b"", headers={**hdr, "Content-Range": f"bytes */{total}"})
                else:
                    f.seek(pos)
                    data = f.read(CHUNK)
                    r = c.put(loc, content=data, headers={**hdr, "Content-Type": "video/mp4",
                                                          "Content-Range": f"bytes {pos}-{pos + len(data) - 1}/{total}"})
            except httpx.TransportError:
                r = None
            if r is not None and r.status_code in (200, 201):
                progress(total)
                return _json(r)
            if r is not None and r.status_code == 308:
                m = re.search(r"bytes=0-(\d+)", r.headers.get("Range", ""))
                pos = int(m.group(1)) + 1 if m else 0
                fails = 0
                progress(pos)
                continue
            if r is not None and r.status_code < 500:
                raise err(r) if err else _api_error(r, "YouTube Data API v3", QUOTA_NOTE)
            fails += 1
            if fails > UPLOAD_RETRIES:
                raise YTError(f"{label} upload kept failing. Try again in a few minutes.")
            time.sleep(0 if _transport else min(2 ** fails, 10))


def schedule_short(path, title, description, publish_at_utc, tags=None, progress=None, now=None):
    """Upload `path` as a private video that YouTube publishes at `publish_at_utc` (aware datetime or str).
    Returns {video_id, publish_at, privacy, publish_at_kept, warning}. publish_at_kept False means YouTube
    dropped the schedule (unaudited API project)."""
    now = now or datetime.now(timezone.utc)
    when = publish_at_utc if isinstance(publish_at_utc, datetime) else parse_publish_at(publish_at_utc, now)
    if when < now + timedelta(minutes=MIN_LEAD_MIN):
        raise YTError(f"The scheduled time must be at least {MIN_LEAD_MIN} minutes from now.")
    from .pick import has_profanity  # MJ's rule: no swearing in titles
    if has_profanity(title):
        raise YTError("The title has a swear word. Remove it and schedule again.")
    if not status()["can_upload"]:
        raise YTError("Reconnect YouTube to allow scheduling.")
    total = os.path.getsize(path)
    if not total:
        raise YTError("The clip file is empty.")
    progress = progress or (lambda pct: None)
    meta = {"snippet": {"title": re.sub(r"[<>]", "", title or "").strip()[:100] or "Clip",
                        "description": re.sub(r"[<>]", "", description or "")[:5000],
                        "categoryId": "20", "tags": [re.sub(r"[<>]", "", t) for t in (tags or [])][:30]},
            "status": {"privacyStatus": "private", "publishAt": _iso(when), "selfDeclaredMadeForKids": False}}
    tok = _access_token()
    with httpx.Client(timeout=120, transport=_transport) as c:
        r = c.post(UPLOAD_URL, params={"uploadType": "resumable", "part": "snippet,status"}, json=meta,
                   headers={"Authorization": f"Bearer {tok}", "X-Upload-Content-Length": str(total),
                            "X-Upload-Content-Type": "video/mp4"})
        if r.status_code != 200 or not r.headers.get("Location"):
            raise _api_error(r, "YouTube Data API v3", QUOTA_NOTE)
        res = _upload_chunks(c, r.headers["Location"], path, total, lambda n: progress(int(n / total * 95)))
    vid = res.get("id")
    if not vid:
        raise YTError("YouTube did not return a video id. Check YouTube Studio before trying again.")
    out = {"video_id": vid, "publish_at": _iso(when), "privacy": "private", "publish_at_kept": None, "warning": ""}
    try:
        st = (_get(f"{YT}/videos", {"id": vid, "part": "status"}, "YouTube Data API v3").get("items") or [{}])[0].get("status", {})
        out["privacy"] = st.get("privacyStatus", "private")
        out["publish_at_kept"] = bool(st.get("publishAt"))
        if not out["publish_at_kept"]:
            out["warning"] = LOCK_WARNING
    except YTError as e:
        out["warning"] = f"Uploaded, but the scheduled time could not be confirmed ({e}) Check YouTube Studio."
    progress(100)
    return out


# ---------- record it ----------
def schedule_path(d):
    return os.path.join(d, "schedule.json")


def load_schedule(d):
    try:
        with open(schedule_path(d), encoding="utf-8") as f:
            j = json.load(f)
        return j if isinstance(j, list) else []
    except (OSError, ValueError):
        return []


def record_schedule(d, clip_file, source, title, res, now=None):
    """Tracker row (posted_url/date/at; predicted_score kept) + schedule.json entry."""
    when = res["publish_at"]
    with SRC.LOCK:
        os.makedirs(d, exist_ok=True)
        rows = SRC.load_tracker(d)
        row = next((r for r in rows if r["clip_file"] == clip_file), None)
        if not row:
            row = {k: "" for k in SRC.TRACKER_FIELDS} | {"clip_file": clip_file, "source": source or "youtube"}
            rows.append(row)
        row.update(posted_url=f"https://youtube.com/shorts/{res['video_id']}", posted_date=when[:10], posted_at=when)
        SRC._write_csv(SRC.tracker_path(d), SRC.TRACKER_FIELDS, rows)
        items = load_schedule(d)
        items.append({"clip_file": clip_file, "video_id": res["video_id"], "title": title, "publish_at": when,
                      "created": _iso(now or datetime.now(timezone.utc)), "publish_at_kept": res["publish_at_kept"]})
        tmp = schedule_path(d) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f, indent=2)
        os.replace(tmp, schedule_path(d))


def scheduled(d, now=None):
    """Upcoming scheduled Shorts, newest first, each with an ET label and link."""
    cut = _iso(now or datetime.now(timezone.utc))
    out = [dict(i, label=SRC.et_label(SRC.to_eastern(i["publish_at"])), url=f"https://youtube.com/shorts/{i['video_id']}")
           for i in load_schedule(d) if i.get("publish_at", "") > cut]
    return sorted(out, key=lambda i: i.get("created", ""), reverse=True)


# ---------- suggested time ----------
def next_slot(now_utc, rows):
    """Next occurrence of the learned best slot (else Friday 4 PM ET), at least 1 h from now.
    Returns {publish_at (UTC ISO), et (naive ET 'YYYY-MM-DDTHH:MM' for inputs), label, learned}."""
    best = SRC.post_times(rows).get("best_slot")
    day, hour = (best["day"], best["hour"]) if best else (4, 16)
    earliest = SRC.to_eastern(_iso(now_utc.astimezone(timezone.utc))) + timedelta(hours=1)
    for n in range(8):
        cand = (earliest + timedelta(days=n)).replace(hour=hour, minute=0, second=0, microsecond=0)
        if cand.weekday() == day and cand >= earliest:
            break
    return {"publish_at": _iso(SRC.from_eastern(cand).replace(tzinfo=timezone.utc)), "et": cand.strftime("%Y-%m-%dT%H:%M"),
            "label": SRC.et_label(cand), "learned": bool(best)}

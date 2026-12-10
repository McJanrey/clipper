"""YouTube Shorts "sources": profiles, packaging (title/description), tracker.

Pure stdlib + file IO so it can be unit-tested without ffmpeg/whisper.
Everything lives under one dir (default clips/sources):
    <slug>.json              source profile
    <slug>/upload_sheet.csv  one row per packaged clip
    tracker.csv              growth tracker (one row per clip)
"""
import csv
import json
import os
import re
import threading
from urllib.parse import urlparse

from .captions import CAPTION_PRESETS

SHORTS_HARD_CAP = 179          # Shorts up to 3 min; stay under it
TITLE_MAX = 100
DESC_MAX = 5000
SHORTS_TAG = " #Shorts"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
RESERVED = {"tracker", "web", "schedule", "drive", "autopost", "watch"}  # schedule/drive/autopost.json live beside the profiles; watch/ holds upload-watcher state
CHANNEL_ID_RE = re.compile(r"^UC[\w-]{22}$")
LOCK = threading.RLock()

DEFAULT_CREDIT = "Clip from {name}, full video: {link}"
DEFAULT_DESC = "{title}\n\n{credit}\n\n{hashtags}"

# predicted_score is last so older tracker.csv files (without it) still load and keep their order
TRACKER_FIELDS = ["clip_file", "source", "posted_url", "posted_date", "views", "likes", "subs_gained",
                  "predicted_score", "posted_at"]  # posted_at = YouTube publishedAt (UTC ISO), set by sync
SHEET_FIELDS = ["job_id", "clip_file", "title", "description", "source_video",
                "start", "end", "duration", "score"]


# ---------- validation ----------
def valid_url(u, maxlen=500):
    if not isinstance(u, str) or not u or len(u) > maxlen or re.search(r"\s", u):
        return False
    try:
        p = urlparse(u)
    except ValueError:
        return False
    return p.scheme in ("http", "https") and bool(p.netloc) and p.netloc[0] != "."


def slugify(name):
    s = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")[:40].strip("-")
    return s or "source"


def valid_slug(slug):
    return isinstance(slug, str) and bool(SLUG_RE.match(slug)) and slug not in RESERVED


def _int(v, lo, hi, default, label, errs):
    if v in (None, ""):
        return default
    try:
        n = int(v)
    except (TypeError, ValueError):
        errs.append(f"{label} must be a whole number")
        return default
    if not lo <= n <= hi:
        errs.append(f"{label} must be between {lo} and {hi}")
        return default
    return n


def _text(v, maxlen, label, errs, default=""):
    v = default if v is None else v
    if not isinstance(v, str):
        errs.append(f"{label} must be text")
        return default
    v = v.replace("\r\n", "\n").strip()
    if len(v) > maxlen:
        errs.append(f"{label} is too long (max {maxlen})")
        return v[:maxlen]
    return v


def _split(v):
    if isinstance(v, str):
        return [x for x in re.split(r"[\s,]+", v) if x]
    return [str(x).strip() for x in (v or []) if str(x).strip()]


def validate_profile(data):
    """Return (clean_profile_without_slug, errors)."""
    errs = []
    if not isinstance(data, dict):
        return {}, ["body must be an object"]
    name = _text(data.get("name"), 80, "Name", errs)
    if not name:
        errs.append("Name is required")
    channel = _text(data.get("channel_url"), 300, "Channel URL", errs)
    if channel and not valid_url(channel, 300):
        errs.append("Channel URL must be a valid http/https link")

    raw_links = data.get("links") or []
    if isinstance(raw_links, str):
        raw_links = raw_links.splitlines()
    links = []
    for l in raw_links:
        l = str(l).strip()
        if not l or l in links:
            continue
        if not valid_url(l):
            errs.append(f"Not a valid http/https link: {l[:60]}")
            continue
        links.append(l)
    if len(links) > 200:
        errs.append("Too many links (max 200)")
        links = links[:200]

    tags = []
    for t in _split(data.get("hashtags")):
        t = t.lstrip("#")
        if not re.fullmatch(r"\w{1,30}", t):
            errs.append(f"Bad hashtag: {t[:30]}")
        elif t.lower() not in [x.lower() for x in tags]:
            tags.append(t)
    if len(tags) > 15:
        errs.append("Too many hashtags (max 15)")
        tags = tags[:15]

    min_s = _int(data.get("min_s"), 3, SHORTS_HARD_CAP, 15, "Min length", errs)
    max_s = _int(data.get("max_s"), 3, SHORTS_HARD_CAP, 59, "Max length", errs)
    if max_s < min_s:
        errs.append("Max length must be at least Min length")
        max_s = min_s
    cap = data.get("caption_style") or "karaoke"
    if cap not in CAPTION_PRESETS:
        errs.append("Unknown caption preset")
        cap = "karaoke"

    watch = bool(data.get("watch"))
    if watch and not channel:
        errs.append("Channel URL is required to auto-clip new uploads")
    channel_id = _text(data.get("channel_id"), 40, "Channel id", errs)
    if channel_id and not CHANNEL_ID_RE.match(channel_id):
        errs.append("Channel id is not a YouTube channel id")
        channel_id = ""

    clean = {
        "name": name,
        "channel_url": channel,
        "watch": watch,
        "channel_id": channel_id,
        "links": links,
        "credit_template": _text(data.get("credit_template"), 300, "Credit line", errs, DEFAULT_CREDIT) or DEFAULT_CREDIT,
        "hashtags": tags,
        "description_template": _text(data.get("description_template"), 2000, "Description template", errs, DEFAULT_DESC) or DEFAULT_DESC,
        "min_s": min_s, "max_s": max_s,
        "min_score": _int(data.get("min_score"), 0, 100, 72, "Min score", errs),
        "caption_style": cap,
        "prompt": _text(data.get("prompt"), 500, "Steering prompt", errs),
        "notes": _text(data.get("notes"), 2000, "Notes", errs),
        "policy": _text(data.get("policy"), 1000, "Permission notes (who said yes, link)", errs),
        # same gate as live channels: uploads are not scheduled until the owner ticks "clipping is allowed"
        "permission": bool(data.get("permission")),
        "reframe": data.get("reframe") if data.get("reframe") in ("auto", "center", "split") else "auto",
        "cam_box": _box(data.get("cam_box")),
        "time_spent_min": _int(data.get("time_spent_min"), 0, 10_000_000, 0, "Time spent", errs),
        # our spoken intro + verdict: None = global default
        "voice": None if data.get("voice") is None else bool(data.get("voice")),
    }
    return clean, errs


# ---------- profile storage ----------
def _path(d, slug):
    if not valid_slug(slug):
        raise ValueError("bad slug")
    return os.path.join(d, slug + ".json")


def list_profiles(d):
    out = []
    if not os.path.isdir(d):
        return out
    for fn in sorted(os.listdir(d)):
        if fn.endswith(".json") and valid_slug(fn[:-5]):
            p = get_profile(d, fn[:-5])
            if p:
                out.append(p)
    return out


def _box(v):
    """Normalised facecam box {x,y,w,h} (0-1) or None."""
    from .layout import clamp_box
    if not isinstance(v, dict):
        return None
    try:
        return clamp_box({k: float(v[k]) for k in ("x", "y", "w", "h")})
    except (KeyError, TypeError, ValueError):
        return None


def get_profile(d, slug):
    if not valid_slug(slug):
        return None
    try:
        with open(_path(d, slug), encoding="utf-8") as f:
            p = json.load(f)
        if not isinstance(p, dict):  # some other .json in the folder, not a profile
            return None
        p["slug"] = slug
        # profiles saved before the permission switch: a written permission note counts as ticked
        p.setdefault("permission", bool((p.get("policy") or "").strip()))
        p.setdefault("reframe", "auto")
        p.setdefault("cam_box", None)
        p.setdefault("watch", False)
        p.setdefault("channel_id", "")
        return p
    except (OSError, ValueError):
        return None


def save_profile(d, slug, clean):
    with LOCK:
        os.makedirs(d, exist_ok=True)
        with open(_path(d, slug), "w", encoding="utf-8") as f:
            json.dump(clean, f, indent=2)
    return {**clean, "slug": slug}


def create_profile(d, data):
    clean, errs = validate_profile(data)
    if errs:
        return None, errs
    with LOCK:
        base = slugify(clean["name"])
        if base in RESERVED:
            base += "-src"
        slug, n = base, 2
        while os.path.exists(_path(d, slug)):
            slug = f"{base[:36]}-{n}"
            n += 1
        return save_profile(d, slug, clean), []


def update_profile(d, slug, data):
    old = get_profile(d, slug)
    if not old:
        return None, ["source not found"]
    if isinstance(data, dict):
        # the resolved channel id is ours to keep, never the client's; a new channel URL means a new id
        same = str(data.get("channel_url") or "").strip() == old.get("channel_url", "")
        data = {**data, "channel_id": old.get("channel_id", "") if same else ""}
        if "voice" not in data:  # a save that does not mention the flag keeps it
            data["voice"] = old.get("voice")
    clean, errs = validate_profile(data)
    if errs:
        return None, errs
    return save_profile(d, slug, clean), []


def delete_profile(d, slug):
    if not get_profile(d, slug):
        return False
    with LOCK:
        os.remove(_path(d, slug))
    return True


# ---------- packaging ----------
def render_template(tpl, mapping):
    """Single-pass {key} substitution; unknown keys are left as-is."""
    return re.sub(r"\{(\w+)\}", lambda m: str(mapping.get(m.group(1), m.group(0))), tpl)


def _clean(s):
    return re.sub(r"[<>]", "", s)  # YouTube rejects < and > in titles/descriptions


def shorts_title(title):
    t = re.sub(r"\s+", " ", _clean(title or "")).strip() or "Clip"
    if re.search(r"#shorts\b", t, re.I):
        return t[:TITLE_MAX].rstrip()
    if len(t) + len(SHORTS_TAG) <= TITLE_MAX:
        return t + SHORTS_TAG
    if len(t) <= TITLE_MAX:
        return t
    cut = t[:TITLE_MAX]
    if " " in cut[60:]:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip()


def upload_title(c):
    """The YouTube title of a clip entry. One source of truth: the burned-in hook title (`title`),
    so a stored yt_title that fell behind a title edit can never be uploaded."""
    return shorts_title(c["title"]) if (c.get("title") or "").strip() else (c.get("yt_title") or "")


def shorts_description(profile, title, source_url):
    credit = render_template(profile.get("credit_template") or DEFAULT_CREDIT,
                             {"name": profile.get("name", ""), "link": source_url,
                              "channel": profile.get("channel_url", "")})
    tags = " ".join("#" + t for t in profile.get("hashtags", []))
    desc = render_template(profile.get("description_template") or DEFAULT_DESC,
                           {"title": title, "hashtags": tags, "credit": credit})
    desc = re.sub(r"\n{3,}", "\n\n", _clean(desc)).strip()
    return desc[:DESC_MAX]


def cap_clips(clips, cap):
    """Hard-cap every clip's length (never above SHORTS_HARD_CAP)."""
    cap = max(1, min(int(cap), SHORTS_HARD_CAP))
    for c in clips:
        if c["end"] - c["start"] > cap:
            c["end"] = c["start"] + cap
    return clips


def csv_safe(v):
    """Neutralise spreadsheet formula injection in text cells."""
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


def package_clip(d, profile, job_id, outdir, clip, source_url):
    """Write <clip>.youtube.txt, upsert upload sheet + tracker rows. Returns clip fields."""
    title = shorts_title(clip.get("title"))
    desc = shorts_description(profile, clip.get("title") or "", source_url)
    base = os.path.splitext(clip["file"])[0]
    with open(os.path.join(outdir, base + ".youtube.txt"), "w", encoding="utf-8") as f:
        f.write(f"TITLE\n{title}\n\nDESCRIPTION\n{desc}\n")
    row = {
        "job_id": job_id, "clip_file": clip["file"], "title": csv_safe(title),
        "description": csv_safe(desc), "source_video": csv_safe(source_url),
        "start": round(clip["start"], 2), "end": round(clip["end"], 2),
        "duration": round(clip["end"] - clip["start"], 2), "score": clip.get("score", 0),
    }
    slug = profile["slug"]
    with LOCK:
        sheet = os.path.join(d, slug, "upload_sheet.csv")
        os.makedirs(os.path.dirname(sheet), exist_ok=True)
        rows = [r for r in _read_csv(sheet)
                if not (r["job_id"] == job_id and r["clip_file"] == clip["file"])]
        rows.append({k: str(v) for k, v in row.items()})
        _write_csv(sheet, SHEET_FIELDS, rows)
        _ensure_tracker_row(d, f"{job_id}/{clip['file']}", slug, clip.get("score"))
    return {"yt_title": title, "yt_description": desc}


# ---------- csv + tracker ----------
def _read_csv(path):
    try:
        with open(path, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


def _write_csv(path, fields, rows):
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def tracker_path(d):
    return os.path.join(d, "tracker.csv")


def load_tracker(d):
    rows = _read_csv(tracker_path(d))
    for r in rows:
        r.setdefault("predicted_score", "")  # CSVs written before the column existed
        r.setdefault("posted_at", "")
    return rows


def _ensure_tracker_row(d, clip_file, slug, predicted=None):
    with LOCK:
        os.makedirs(d, exist_ok=True)
        rows = load_tracker(d)
        if not any(r["clip_file"] == clip_file and r["source"] == slug for r in rows):
            row = {k: "" for k in TRACKER_FIELDS} | {"clip_file": clip_file, "source": slug}
            if predicted is not None:
                row["predicted_score"] = str(predicted)
            rows.append(row)
            _write_csv(tracker_path(d), TRACKER_FIELDS, rows)


def update_tracker_row(d, data):
    """Validate + update one row (matched by clip_file+source). Returns (row, errors)."""
    errs = []
    if not isinstance(data, dict):
        return None, ["body must be an object"]
    key = (str(data.get("clip_file", "")), str(data.get("source", "")))
    url = str(data.get("posted_url") or "").strip()
    if url and not valid_url(url):
        errs.append("Posted URL must be a valid http/https link")
    date = str(data.get("posted_date") or "").strip()
    if date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        errs.append("Posted date must be YYYY-MM-DD")
    nums = {}
    for f in ("views", "likes", "subs_gained"):
        v = data.get(f)
        if v in (None, ""):
            nums[f] = ""
            continue
        try:
            n = int(v)
            if not 0 <= n <= 10**10:
                raise ValueError
            nums[f] = str(n)
        except (TypeError, ValueError):
            errs.append(f"{f} must be a whole number >= 0")
    if errs:
        return None, errs
    with LOCK:
        rows = load_tracker(d)
        for r in rows:
            if (r["clip_file"], r["source"]) == key:
                r.update(posted_url=url, posted_date=date, **nums)
                _write_csv(tracker_path(d), TRACKER_FIELDS, rows)
                return r, []
    return None, ["tracker row not found"]


def _n(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def tracker_stats(rows, profiles):
    """Per-source totals + best performers. profiles: {slug: profile}."""
    per = {}
    for r in rows:
        s = per.setdefault(r["source"], {"clips": 0, "posted": 0, "views": 0, "likes": 0, "subs": 0})
        s["clips"] += 1
        if r.get("posted_url") or r.get("posted_date"):
            s["posted"] += 1
        s["views"] += _n(r.get("views"))
        s["likes"] += _n(r.get("likes"))
        s["subs"] += _n(r.get("subs_gained"))
    for slug, s in per.items():
        p = profiles.get(slug) or {}
        mins = p.get("time_spent_min", 0) or 0
        s["name"] = p.get("name", slug)
        s["time_spent_min"] = mins
        s["avg_views"] = round(s["views"] / s["posted"], 1) if s["posted"] else 0
        s["views_per_hour"] = round(s["views"] / (mins / 60), 1) if mins else None
    best = sorted((r for r in rows if _n(r.get("views")) > 0),
                  key=lambda r: _n(r["views"]), reverse=True)
    return {"per_source": per, "best": best[:10]}


# ---------- calibration: did higher predicted scores really get more views? ----------
# Next step (once >= 20 Shorts are posted): auto-adjust the scores from this report. Not done yet on purpose.
CAL_BANDS = (("90+", 90, 101), ("75-89", 75, 90), ("60-74", 60, 75), ("<60", -1, 60))
CAL_MIN_POSTED = 10   # fewer than this: no verdict
CAL_MIN_RHO = 5       # Spearman needs at least this many posted rows


def _num(v):
    try:
        return float(v) if str(v).strip() != "" else None
    except (TypeError, ValueError):
        return None


def _ranks(xs):
    """1-based ranks, ties share the average rank."""
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    out, i = [0.0] * len(xs), 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return out


def spearman(xs, ys):
    """Spearman rank correlation (ties handled); None if undefined (too short or no variation)."""
    if len(xs) != len(ys) or len(xs) < 2:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    sxx = sum((a - mx) ** 2 for a in rx)
    syy = sum((b - my) ** 2 for b in ry)
    if sxx == 0 or syy == 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(rx, ry)) / (sxx * syy) ** 0.5


def calibration(rows):
    """Posted Shorts with a numeric view count vs the score we predicted for them."""
    pts = []
    for r in rows:
        v, sc = _num(r.get("views")), _num(r.get("predicted_score"))
        if r.get("posted_url") and v is not None and sc is not None:
            pts.append((sc, v))
    bands = []
    for name, lo, hi in CAL_BANDS:
        vs = sorted(v for sc, v in pts if lo <= sc < hi)
        mid = len(vs) // 2
        median = None if not vs else (vs[mid] if len(vs) % 2 else (vs[mid - 1] + vs[mid]) / 2)
        bands.append({"band": name, "count": len(vs), "median_views": median,
                      "mean_views": round(sum(vs) / len(vs), 1) if vs else None})
    n = len(pts)
    rho = spearman([p[0] for p in pts], [p[1] for p in pts]) if n >= CAL_MIN_RHO else None
    rho = None if rho is None else round(rho, 2)
    if n < CAL_MIN_POSTED:
        verdict = f"Too few posted Shorts to judge yet ({n} of {CAL_MIN_POSTED} needed)."
    elif rho is None:
        verdict = "Scores and views show no pattern yet (all scores or all views are identical)."
    elif rho >= 0.3:
        verdict = f"Higher scores did get more views (rank correlation {rho})."
    elif rho > 0.1:
        verdict = f"Higher scores got slightly more views, a weak signal (rank correlation {rho})."
    elif rho > -0.1:
        verdict = f"Scores do not predict views yet (rank correlation {rho})."
    else:
        verdict = f"Higher scores got fewer views, the scoring is backwards so far (rank correlation {rho})."
    return {"posted": n, "needed": CAL_MIN_POSTED, "bands": bands, "rho": rho, "verdict": verdict,
            "post_times": post_times(rows)}


# ---------- best time to post (tier-1 audience = US Eastern) ----------
# Until enough of MJ's own Shorts are posted, fall back to published studies
# (SocialPilot 301k videos, PostEverywhere 6.5k Shorts, CoSchedule): Friday late afternoon
# is the most consistent Shorts window. Times are US Eastern, the largest T1 audience.
POST_TIME_DEFAULT = ("Friday 4 to 7 PM ET, or weekdays 2 to 4 PM ET (from published studies; "
                     "your own Shorts will replace this once enough are posted).")
POST_MIN_POSTED = 10
POST_BLOCK_H = 3
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _nth_sunday(year, month, n):
    from datetime import date, timedelta
    d = date(year, month, 1)
    d += timedelta(days=(6 - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def to_eastern(utc_iso):
    """UTC ISO timestamp -> naive US Eastern datetime. DST: 2nd Sunday of March 2 AM
    to 1st Sunday of November 2 AM (fixed US rule; avoids needing tzdata on Windows)."""
    from datetime import datetime, timedelta
    t = datetime.fromisoformat(utc_iso.replace("Z", "+00:00")).replace(tzinfo=None)
    start = datetime.combine(_nth_sunday(t.year, 3, 2), datetime.min.time()) + timedelta(hours=7)   # 2 AM EST = 07 UTC
    end = datetime.combine(_nth_sunday(t.year, 11, 1), datetime.min.time()) + timedelta(hours=6)    # 2 AM EDT = 06 UTC
    return t - timedelta(hours=4 if start <= t < end else 5)


def from_eastern(et):
    """Naive US Eastern datetime -> naive UTC (inverse of to_eastern; a skipped spring-forward hour maps as EST)."""
    from datetime import timedelta
    for off in (4, 5):
        if to_eastern((et + timedelta(hours=off)).isoformat()) == et:
            return et + timedelta(hours=off)
    return et + timedelta(hours=5)


MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def et_label(et):
    """Naive ET datetime -> 'Friday, Dec 4, 4:00 PM ET'."""
    return f"{DAYS[et.weekday()]}, {MONTHS[et.month - 1]} {et.day}, {(et.hour % 12) or 12}:{et.minute:02d} {'AM' if et.hour < 12 else 'PM'} ET"


def _hour_label(h):
    return f"{(h % 12) or 12} {'AM' if h < 12 else 'PM'}"


def post_times(rows):
    """Median views per (weekday, 3-hour ET block) of posted Shorts; best block once enough data."""
    pts = []
    for r in rows:
        v = _num(r.get("views"))
        if r.get("posted_url") and r.get("posted_at") and v is not None:
            try:
                pts.append((to_eastern(r["posted_at"]), v))
            except ValueError:
                continue
    buckets = {}
    for t, v in pts:
        key = (t.weekday(), t.hour // POST_BLOCK_H * POST_BLOCK_H)
        buckets.setdefault(key, []).append(v)
    slots = []
    for (d, hr), vs in buckets.items():
        vs.sort()
        m = len(vs) // 2
        med = vs[m] if len(vs) % 2 else (vs[m - 1] + vs[m]) / 2
        slots.append({"slot": f"{DAYS[d]} {_hour_label(hr)} to {_hour_label((hr + POST_BLOCK_H) % 24)} ET",
                      "posts": len(vs), "median_views": med, "day": d, "hour": hr})
    slots.sort(key=lambda s: (s["posts"] >= 2, s["median_views"]), reverse=True)
    known = len(pts) >= POST_MIN_POSTED and bool(slots) and slots[0]["posts"] >= 2
    if not known:
        best = f"Not enough of your own data yet ({len(pts)} of {POST_MIN_POSTED} Shorts). Start with {POST_TIME_DEFAULT}"
    else:
        best = f"Your best slot so far: {slots[0]['slot']} (median {round(slots[0]['median_views'])} views over {slots[0]['posts']} Shorts)."
    return {"posted_with_time": len(pts), "needed": POST_MIN_POSTED, "best": best, "slots": slots[:6],
            "best_slot": {"day": slots[0]["day"], "hour": slots[0]["hour"]} if known else None}

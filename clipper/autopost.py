"""Auto-post: keep the YouTube Shorts queue filled with N a day, on rotating time slots so the
tracker learns which hour works best (MJ 2026-11-30: trial 3 a day, no approval per batch).

Uploads go out private with a publish time, through the same path as the editor's Schedule
button. YouTube's default API quota (10,000 units a day, 1,600 per upload) allows about 6
uploads a day; we stop at DAILY_UPLOADS to leave room for stats sync. The quota resets at
midnight Pacific. Planning is pure (unit-tested); the app runs it on an hourly timer."""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

from . import sources as SRC

DEFAULTS = {"enabled": False, "per_day": 3, "days_ahead": 2, "min_score": 80,
            "since": 0, "exclude": []}  # exclude: channel logins never auto-posted (e.g. campaign clips for another account)  # epoch: only projects created after this (keeps old test runs out); set on first enable
# hours (ET) rotate by day so every slot gets posts. Audience is ~87% US/CA/GB/AU (2026-12-10), so the
# hours sit in tier-1 peaks: US lunch 11-13, after school/work 15-18 (UK evening), US prime time 19-21.
SLOT_SETS = ((12, 16, 20), (11, 15, 19), (13, 17, 21), (12, 18, 21))
DAILY_UPLOADS = 5
_FAMILY = re.compile(r"^\d+_score\d+_(.+?)(?:_v\d+)?(?:\.mp4)?$")


def family_key(name):
    """Clip file/base -> the clip every version descends from ('05_score92_x_v3' -> 'x').
    By name, not parent link: a re-render of a re-render points at a parent that may be deleted."""
    m = _FAMILY.match(name)
    return m.group(1) if m else name
LEAD = timedelta(minutes=30)      # never schedule closer than this to now
GAP = timedelta(minutes=90)       # keep posts on one day apart
FAST_WINDOW = timedelta(hours=3)  # a live clip this fresh may jump the slot rotation
FAST_HOURS = (10, 23)             # ET hours a fast post may land on (inclusive); else next 11:00


def path(d):
    return os.path.join(d, "autopost.json")


def load(d):
    try:
        with open(path(d), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    return {**DEFAULTS, **{k: v for k, v in st.items()}}


def save(d, st):
    os.makedirs(d, exist_ok=True)
    tmp = path(d) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2)
    os.replace(tmp, path(d))


def clean(body, cur):
    """Validate a settings update (enabled, per_day 1-3, min_score 0-100)."""
    out = dict(cur)
    if "enabled" in body:
        out["enabled"] = bool(body["enabled"])
        if out["enabled"] and not out.get("since"):
            out["since"] = int(time.time()) - 86400  # today's runs count, older ones don't
    if "per_day" in body:
        out["per_day"] = max(1, min(3, int(body["per_day"])))
    if "min_score" in body:
        out["min_score"] = max(0, min(100, int(body["min_score"])))
    if "exclude" in body:
        out["exclude"] = sorted({str(x).strip().lower() for x in (body["exclude"] or []) if str(x).strip()})[:50]
    return out


def slots_for(day, per_day):
    """ET hours for a calendar day (rotating set), first `per_day` of them."""
    return SLOT_SETS[day.toordinal() % len(SLOT_SETS)][:per_day]


def open_slots(now_et, per_day, days_ahead, taken_et):
    """Naive-ET datetimes still free from today to today+days_ahead. A day that already has
    `per_day` posts is full; a slot within GAP of a taken post is skipped."""
    out = []
    for n in range(days_ahead + 1):
        day = (now_et + timedelta(days=n)).date()
        have = [t for t in taken_et if t.date() == day]
        room = per_day - len(have)
        for hour in slots_for(day, per_day):
            if room <= 0:
                break
            t = datetime(day.year, day.month, day.day, hour)
            if t < now_et + LEAD or any(abs(t - x) < GAP for x in have):
                continue
            out.append(t)
            room -= 1
    return out


def fast_slot(now_et, per_day, taken_et):
    """Next whole ET hour >= now + LEAD inside FAST_HOURS (else 11:00 the next morning), skipping days
    already at `per_day` posts and hours within GAP of another post. None if nothing fits in 3 days."""
    t = now_et + LEAD
    top = t.replace(minute=0, second=0, microsecond=0)
    t = top if t == top else top + timedelta(hours=1)
    for _ in range(96):
        if t.hour < FAST_HOURS[0]:
            t = t.replace(hour=11)
        elif t.hour > FAST_HOURS[1]:
            t = (t + timedelta(days=1)).replace(hour=11)
        have = [x for x in taken_et if x.date() == t.date()]
        if len(have) < per_day and not any(abs(t - x) < GAP for x in have):
            return t
        t += timedelta(hours=1)
    return None


def uploads_today(items, now_utc):
    """Schedule entries created since midnight Pacific (ET - 3 h; the quota day)."""
    pt = lambda iso: SRC.to_eastern(iso) - timedelta(hours=3)  # noqa: E731
    today = pt(_iso(now_utc)).date()
    return sum(1 for i in items if i.get("created") and pt(i["created"]).date() == today)


def learn_weights(shorts, creator_of, now_utc, min_n=3, min_age_h=48):
    """Creator weights from real results: avg views of each creator's Shorts (48 h+ old) over the
    channel's avg, clamped 0.5-1.5. shorts: [{id, views, at}], creator_of: {video_id: creator}."""
    by = {}
    for s in shorts:
        who = (creator_of.get(s["id"]) or "").lower()
        t = datetime.fromisoformat(str(s.get("at", "")).replace("Z", "+00:00")) if s.get("at") else None
        if who and t and (now_utc - t).total_seconds() >= min_age_h * 3600:
            by.setdefault(who, []).append(s["views"])
    allv = [v for vs in by.values() for v in vs]
    if not allv or not sum(allv):
        return {}
    avg = sum(allv) / len(allv)
    return {w: round(min(1.5, max(0.5, (sum(vs) / len(vs)) / avg)), 2) for w, vs in by.items() if len(vs) >= min_n}


def pick(clips, posted, min_score, since=0, weights=None):
    """Best clips not posted yet: score >= min_score, highest first (newer project wins a tie).
    A clip, its editor versions and its storyline are one "family": only the best version is a candidate
    (a storyline wins over the plain clip), and nothing from a family that already has a posted version."""
    fam = lambda c: c.get("family") or c["clip_file"]  # noqa: E731
    rank = lambda c: (bool(c.get("storyline")), c.get("version") or 1)  # noqa: E731 - a storyline beats its plain sibling
    done = {fam(c) for c in clips if c["clip_file"] in posted}
    best = {}
    for c in clips:
        f = fam(c)
        if f not in done and (f not in best or rank(c) > rank(best[f])):
            best[f] = c
    left = [c for c in best.values() if (c.get("score") or 0) >= min_score and (c.get("created") or 0) >= since]
    w = lambda c: (weights or {}).get((c.get("uploader") or "").lower(), 1.0)  # noqa: E731
    return sorted(left, key=lambda c: (-(c.get("score") or 0) * w(c), -(c.get("created") or 0), c["clip_file"]))


def source_key(src):
    """Same video whether it came from a URL or a local copy: YouTube id, else file name stem."""
    m = re.search(r"(?:v=|youtu\.be/|shorts/|live/)([\w-]{11})", src or "")
    return m.group(1) if m else os.path.splitext(os.path.basename(str(src or "")))[0]  # ids are case-sensitive


def plan(st, now_utc, items, clips, preview=False):
    """[(clip, slot_et)] to upload now. items = schedule.json entries, clips = candidates.
    preview=True ignores on/off and today's quota (what the next run would queue)."""
    if not (st.get("enabled") or preview):
        return []
    budget = DAILY_UPLOADS - (0 if preview else uploads_today(items, now_utc))
    if budget <= 0:
        return []
    now_et = SRC.to_eastern(_iso(now_utc))
    taken = [SRC.to_eastern(i["publish_at"]) for i in items if i.get("publish_at")]
    posted = {i.get("clip_file") for i in items}
    ranked = pick(clips, posted, st["min_score"], st.get("since") or 0, st.get("weights"))
    fast, used = [], set(st.get("fast_sessions") or [])
    for c in ranked:  # post first: a fresh live clip takes the next whole hour, max one per session
        sid = c.get("session")
        if (len(fast) < budget and sid and sid not in used and c.get("live_at")
                and 0 <= now_utc.timestamp() - c["live_at"] <= FAST_WINDOW.total_seconds()):
            slot = fast_slot(now_et, st["per_day"], taken)
            if slot:
                fast.append(({**c, "fast": True}, slot))
                taken.append(slot)
                used.add(sid)
    slots = open_slots(now_et, st["per_day"], st["days_ahead"], taken)
    fast_files = {c["clip_file"] for c, _ in fast}
    rest = [c for c in ranked if c["clip_file"] not in fast_files]
    return (fast + list(zip(rest, slots)))[:budget]


def description(uploader):
    who = (uploader or "").strip()
    return (f"Clip from {who}. Full video on their channel." if who else "Full video on the creator's channel.") + " #Shorts"


def _iso(t):
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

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

DEFAULTS = {"enabled": False, "per_day": 3, "days_ahead": 2, "min_score": 80, "creator_tags": {},  # uploader (lower) -> hashtags, for clips with no source profile (Twitch)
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


HOUR_BUCKETS = (("11-13", 11, 13), ("15-18", 15, 18), ("19-21", 19, 21))


def hour_bucket(hour):
    return next((n for n, lo, hi in HOUR_BUCKETS if lo <= hour <= hi), "other")


def slots_for(day, per_day, hw=None):
    """ET hours for a calendar day (rotating set), first `per_day` of them. With learned hour weights
    {bucket: weight} the better buckets come first (stable, so equal weights keep the rotation)."""
    hours = SLOT_SETS[day.toordinal() % len(SLOT_SETS)]
    if hw:
        hours = tuple(sorted(hours, key=lambda h: -hw.get(hour_bucket(h), 1.0)))
    return hours[:per_day]


def open_slots(now_et, per_day, days_ahead, taken_et, hw=None):
    """Naive-ET datetimes still free from today to today+days_ahead. A day that already has
    `per_day` posts is full; a slot within GAP of a taken post is skipped."""
    out = []
    for n in range(days_ahead + 1):
        day = (now_et + timedelta(days=n)).date()
        have = [t for t in taken_et if t.date() == day]
        room = per_day - len(have)
        for hour in slots_for(day, per_day, hw):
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


def _old(shorts, now_utc, min_age_h=48):
    """Shorts published at least min_age_h ago, as (utc datetime, short)."""
    out = []
    for s in shorts:
        t = datetime.fromisoformat(str(s["at"]).replace("Z", "+00:00")) if s.get("at") else None
        if t and (now_utc - t).total_seconds() >= min_age_h * 3600:
            out.append((t, s))
    return out


def learn_hour_weights(shorts, now_utc, min_n=60, min_age_h=48):
    """{bucket: avg views / channel avg} per ET publish hour bucket (11-13, 15-18, 19-21, other), only once
    the channel has min_n Shorts old enough to judge; {} before that (slot order stays as is)."""
    old = _old(shorts, now_utc, min_age_h)
    if len(old) < min_n:
        return {}
    by = {}
    for t, s in old:
        by.setdefault(hour_bucket(SRC.to_eastern(_iso(t)).hour), []).append(s["views"])
    avg = sum(s["views"] for _, s in old) / len(old)
    return {b: round(sum(v) / len(v) / avg, 2) for b, v in by.items()} if avg else {}


def title_examples(shorts, now_utc, n=5, min_age_h=48):
    """Titles of the n best and n worst Shorts by views (48 h+ old); {} until there are 2n to tell apart."""
    old = sorted((s for _, s in _old(shorts, now_utc, min_age_h)), key=lambda s: -s["views"])
    if len(old) < 2 * n:
        return {}
    return {"good": [s["title"] for s in old[:n]], "bad": [s["title"] for s in old[-n:]]}


# ---------- duplicate check (YouTube cut reach on clips other clippers already posted) ----------
DUP_CAP = 8  # search.list is 100 quota units each; 8 a day leaves room for 5 uploads (8,000) + stats
_DUP_STOP = frozenset("about because before being could doing every going gonna really right should still "
                      "thing things think their there these they those through wanna where which while would "
                      "yeah years youre".split())


def dup_keywords(text, n=4):
    """Distinctive words of a clip: the longest unique non-filler words (4 by default; 3-5 is fine)."""
    seen = []
    for w in re.findall(r"[a-z]{5,}", (text or "").lower()):
        if w not in _DUP_STOP and w not in seen:
            seen.append(w)
    return sorted(seen, key=lambda w: -len(w))[:n]


def dup_verdict(results, creator, words, own_channel="", min_hits=3):
    """results: [{title, description, channel}]. A hit = another channel's video that names the creator and
    shares at least 2 of the key words. >= min_hits hits means the moment is already out there."""
    who, own = (creator or "").lower(), (own_channel or "").lower()
    hits = 0
    for r in results:
        txt = f"{r.get('title', '')} {r.get('description', '')}".lower()
        if (r.get("channel") or "").lower() != own and who in txt and sum(w in txt for w in words) >= 2:
            hits += 1
    return {"hits": hits, "verdict": "duplicate" if hits >= min_hits else "ok"}


def _quota_day(now_utc):
    return (SRC.to_eastern(_iso(now_utc)) - timedelta(hours=3)).date().isoformat()  # Pacific, like uploads_today


def dup_left(st, now_utc):
    d = st.get("dup_searches") or {}
    return DUP_CAP - (d.get("n", 0) if d.get("day") == _quota_day(now_utc) else 0)


def dup_spend(st, now_utc):
    st["dup_searches"] = {"day": _quota_day(now_utc), "n": DUP_CAP - dup_left(st, now_utc) + 1}


# ---------- 48 h review (data for tuning; nothing here changes rules) ----------
def reviews_path(d):
    return os.path.join(d, "reviews.jsonl")


def load_reviews(d, n=None):
    rows = []
    try:
        with open(reviews_path(d), encoding="utf-8") as f:
            for line in f:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return rows[-n:] if n else rows


def append_reviews(d, rows):
    if rows:
        os.makedirs(d, exist_ok=True)
        with open(reviews_path(d), "a", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)


def review_due(items, shorts, done, now_utc, min_age_h=48):
    """[(schedule item, short)] public for 48 h+ and not reviewed yet, plus the channel's median views
    over all Shorts that old. A Short still scheduled reports its upload time, so publish_at must be old too."""
    cut = _iso(now_utc - timedelta(hours=min_age_h))
    old = {s["id"]: s for _, s in _old(shorts, now_utc, min_age_h)}
    views = sorted(s["views"] for s in old.values())
    med = (views[len(views) // 2] + views[(len(views) - 1) // 2]) / 2 if views else 0
    due = [(i, old[i["video_id"]]) for i in items
           if i.get("video_id") in old and i["video_id"] not in done and (i.get("publish_at") or "9") <= cut]
    return due, med


def build_reviews(due, med, retention, subs, creator_of, facts_of, now_utc):
    """One row per due Short: views, % watched, subs, worked/flopped vs the channel median, plus clip facts."""
    return [{"video_id": s["id"], "title": s["title"], "creator": creator_of.get(s["id"], ""), "views": s["views"],
             "avg_view_pct": retention.get(s["id"]), "subs": subs.get(s["id"]),
             "verdict": "worked" if s["views"] >= med else "flopped", "median_views": med,
             "reviewed": _iso(now_utc), **facts_of.get(i.get("clip_file"), {})} for i, s in due]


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


def effective_weights(st):
    """Learned creator weight x manual boost (autopost.json "boost", e.g. {"caleb hammer": 1.3})."""
    w, boost = st.get("weights") or {}, st.get("boost") or {}
    return {k: round(w.get(k, 1.0) * boost.get(k, 1.0), 3) for k in set(w) | set(boost)}


def explore_first(ranked, learned, explored_on, today):
    """Once a day, the best clip from a creator with no learned weight yet (too few Shorts to judge)
    goes first, so new creators get tried instead of being buried under proven ones forever."""
    if explored_on == today:
        return ranked
    for i, c in enumerate(ranked):
        if c.get("uploader") and c["uploader"].lower() not in learned:  # unknown creator is not a new one
            return [{**c, "explore": True}] + ranked[:i] + ranked[i + 1:]
    return ranked


def series_title(title, series):
    """'Title #Shorts' -> 'Title | Series #Shorts' when it fits YouTube's 100 chars; else unchanged."""
    if not series or series.lower() in (title or "").lower():
        return title
    base, tag = (title[:-len(SRC.SHORTS_TAG)], SRC.SHORTS_TAG) if title.endswith(SRC.SHORTS_TAG) else (title, "")
    new = f"{base} | {series}{tag}"
    return new if len(new) <= SRC.TITLE_MAX else title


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
    learned = st.get("weights") or {}
    ranked = pick(clips, posted, st["min_score"], st.get("since") or 0, effective_weights(st))
    ranked = explore_first(ranked, learned, st.get("explored_on"), now_et.date().isoformat())
    ranked = [{**c, "title": series_title(c["title"], (st.get("series") or {}).get((c.get("uploader") or "").lower()))}
              for c in ranked]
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
    slots = open_slots(now_et, st["per_day"], st["days_ahead"], taken, st.get("hour_weights"))
    fast_files = {c["clip_file"] for c, _ in fast}
    rest = [c for c in ranked if c["clip_file"] not in fast_files]
    return (fast + list(zip(rest, slots)))[:budget]


_CREDITS = ("Clip from {who}. Full video on their channel.", "From {who}'s channel, go watch the full thing.",
            "Credit: {who}. The full video is on their channel.", "{who} said it best. Full video on their channel.",
            "Taken from a {who} video. Catch the whole thing on their channel.")
_TAGS = ("#Shorts", "#shorts #clips", "#Shorts #podcast", "#shorts #viral", "#Shorts #reaction")


def _quote(said, n=140):
    """First full sentence of what is said in the clip (or the first n chars, cut on a word)."""
    s = re.sub(r"\s+", " ", said or "").strip()
    m = re.match(r"(.{25,%d}?[.!?])(\s|$)" % n, s)
    q = m.group(1) if m else s[:n].rsplit(" ", 1)[0]
    return f'"{q}"' if len(q) >= 25 else ""


def description(uploader, said="", key="", tags=()):
    """Per-clip description so uploads don't share one template line (MJ 2026-12-12: reach stalled,
    identical text reads as reused content). Picks are stable per clip (seeded by `key`)."""
    who = (uploader or "").strip()
    h = sum(map(ord, key or who or said[:40]))
    credit = _CREDITS[h % len(_CREDITS)].format(who=who) if who else "Full video on the creator's channel."
    base = _TAGS[(h // 7) % len(_TAGS)].split()
    seen, out = set(), []
    for t in base + ["#" + str(t).lstrip("#") for t in tags or ()]:  # creator profile hashtags last
        if t.lower() not in seen:
            seen.add(t.lower()); out.append(t)
    return "\n\n".join(x for x in (_quote(said), credit, " ".join(out)) if x)


def _iso(t):
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

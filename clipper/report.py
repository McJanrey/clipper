"""Daily report built from data Clipper already has: schedule.json, autopost weights, project metas and
the channel's own Shorts stats. `build` is pure (tests feed it fake rows); `to_markdown` renders it."""
from datetime import datetime, timedelta, timezone


def _t(iso):
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None


def _short(s, ret):
    return {"id": s["id"], "title": s["title"], "views": s["views"], "likes": s["likes"],
            "retention": ret.get(s["id"]), "posted": s.get("date", "")}


def build(now, schedule, shorts, retention, weights, projects, yt_error=""):
    """now: aware datetime. schedule: schedule.json rows. shorts: ytstats._fetch_shorts rows.
    retention: {video id: avg % watched}. projects: projects.list_projects rows."""
    day, week = now - timedelta(hours=24), now - timedelta(days=7)
    uploads = [{"title": i.get("title", ""), "publish_at": i.get("publish_at", "")} for i in schedule
               if (t := _t(i.get("created"))) and t >= day]
    wk = [_short(s, retention) for s in shorts if (t := _t(s.get("at"))) and t >= week]
    wk.sort(key=lambda s: s["views"], reverse=True)
    recent = [p for p in projects if (p.get("created") or 0) >= day.timestamp()]
    return {"date": now.astimezone().strftime("%Y-%m-%d"), "uploads_24h": uploads, "shorts_week": wk,
            "best": wk[0] if wk else None, "worst": wk[-1] if len(wk) > 1 else None,
            "weights": dict(weights or {}),
            "clips_made": sum(p.get("clip_count", 0) for p in recent if p.get("status") == "done"),
            "failed": [p.get("title", p["id"]) for p in recent if p.get("status") == "failed"],
            "yt_error": yt_error}


def _line(s):
    r = f", {s['retention']}% watched" if s.get("retention") is not None else ""
    return f"{s['title']} ({s['views']:,} views{r})"


def to_markdown(r):
    out = [f"# Clipper daily report {r['date']}", ""]
    out += [f"## Uploads, last 24 h ({len(r['uploads_24h'])})"] + [f"- {u['title']} (goes live {u['publish_at']})" for u in r["uploads_24h"]]
    out += ["", f"## Shorts posted in the last 7 days ({len(r['shorts_week'])})"]
    if r["yt_error"]:
        out.append(f"- YouTube stats unavailable: {r['yt_error']}")
    out += [f"- {_line(s)}" for s in r["shorts_week"]]
    if r["best"]:
        out += ["", f"Best: {_line(r['best'])}"]
    if r["worst"]:
        out.append(f"Worst: {_line(r['worst'])}")
    out += ["", "## Creator weights"] + [f"- {k}: {v}" for k, v in sorted(r["weights"].items())]
    out += ["", f"Clips made in the last 24 h: {r['clips_made']}", f"Failed projects in the last 24 h: {len(r['failed'])}"]
    out += [f"- {t}" for t in r["failed"]]
    return "\n".join(out) + "\n"

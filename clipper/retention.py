"""Disk retention (MJ 2026-12-10).
- A finished ("done") project is deleted KEEP_DAYS after it finished, whether its clips were used or not.
- Exception: a clip scheduled on YouTube that is not public yet is kept until it goes public.
- The moment a scheduled Short is public, its local files are deleted.
The schedule log and tracker rows (the stats) are never touched, and source videos are never deleted.
`plan` is pure (unit-tested); `apply` does the deleting."""
import json
import os
import time
from datetime import datetime

from . import projects as PRJ

KEEP_DAYS = 30
DAY = 86400


def _epoch(iso):
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def plan(projects, schedule, now):
    """projects: [{id, status, done_at, clips: [file, ...]}]; schedule: rows {clip_file, publish_at}.
    Returns {"clips": [(pid, file)], "projects": [pid], "kept": [(pid, file)]}: what to delete and the
    scheduled-not-yet-public clips that hold a project back."""
    pub = {}
    for r in schedule:
        t = _epoch(r.get("publish_at"))
        if r.get("clip_file") and t is not None:
            pub[r["clip_file"]] = t
    out = {"clips": [], "projects": [], "kept": []}
    for p in projects:
        if p.get("status") != "done":
            continue
        expired = p.get("done_at") is not None and now - p["done_at"] >= KEEP_DAYS * DAY
        kept = []
        for f in p.get("clips") or []:
            t = pub.get(f"{p['id']}/{f}")
            if t is not None and t <= now:
                out["clips"].append((p["id"], f))       # public on YouTube: local copy no longer needed
            elif t is not None:
                kept.append(f)                          # scheduled, not public yet
            elif expired:
                out["clips"].append((p["id"], f))
        out["kept"] += [(p["id"], f) for f in kept]
        if expired and not kept:
            out["projects"].append(p["id"])
    out["clips"] = [c for c in out["clips"] if c[0] not in set(out["projects"])]  # whole folder goes anyway
    return out


def days_left(done_at, now):
    """Whole days until a done project is deleted (0 = due), or None if unknown."""
    if done_at is None:
        return None
    return max(0, int((done_at + KEEP_DAYS * DAY - now) // DAY))


def done_at(pdir, meta):
    """When the project finished. Stamped into meta.json the first time it is seen done, from the file's
    last write (the pipeline writes meta when it finishes), so later renames don't reset the clock."""
    if meta.get("done_at"):
        return float(meta["done_at"])
    if meta.get("status") != "done":
        return None
    path = os.path.join(pdir, "meta.json")
    t = os.path.getmtime(path)
    meta["done_at"] = t
    with open(path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1)
    return t


def collect(jobs_dir):
    """[{id, status, done_at, clips}] for every project on disk."""
    out = []
    for pid in sorted(os.listdir(jobs_dir)):
        pdir = os.path.join(jobs_dir, pid)
        mp = os.path.join(pdir, "meta.json")
        if not os.path.isfile(mp):
            continue
        try:
            meta = json.load(open(mp, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"id": pid, "status": meta.get("status"), "done_at": done_at(pdir, meta),
                    "clips": [c["file"] for c in PRJ.load_clips(pdir) if c.get("file")]})
    return out


def apply(jobs_dir, schedule, now=None, log=None):
    """Run the plan. Returns the plan with what was actually deleted."""
    now = now or time.time()
    p = plan(collect(jobs_dir), schedule, now)
    done = {"clips": [], "projects": []}
    for pid, f in p["clips"]:
        _, err = PRJ.delete_clip(os.path.join(jobs_dir, pid), f)
        if not err:
            done["clips"].append(f"{pid}/{f}")
    for pid in p["projects"]:
        ok, err, _ = PRJ.delete_project(jobs_dir, pid, True)
        if ok:
            done["projects"].append(pid)
    if log and (done["clips"] or done["projects"]):
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"t": int(now), **done}) + "\n")
    return done

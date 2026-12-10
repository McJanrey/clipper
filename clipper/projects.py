"""Projects = one run each, stored as <jobs_dir>/<id>/ (meta.json, clips.json, mp4s...).

Safety: every path is resolved under jobs_dir; deletes only ever remove a project's own
folder (never the source video, which lives outside the app folders) and only with an
explicit confirm=True."""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SIDE_EXT = (".mp4", ".jpg", ".srt", ".youtube.txt", ".edit.json")


def valid_id(pid):
    return isinstance(pid, str) and bool(ID_RE.match(pid))


def project_dir(base, pid):
    """Resolved project dir if pid is a real project directly under base, else None."""
    if not valid_id(pid):
        return None
    root = os.path.realpath(base)
    p = os.path.join(root, pid)
    if os.path.islink(p):
        return None
    rp = os.path.realpath(p)
    if os.path.dirname(rp) != root or not os.path.isfile(os.path.join(rp, "meta.json")):
        return None
    return rp


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def load_clips(pdir):
    c = _read(os.path.join(pdir, "clips.json"), [])
    return c if isinstance(c, list) else []


def save_clips(pdir, clips):
    with open(os.path.join(pdir, "clips.json"), "w", encoding="utf-8") as f:
        json.dump(clips, f, indent=2)


def summary(base, pid):
    pdir = project_dir(base, pid)
    if not pdir:
        return None
    m = _read(os.path.join(pdir, "meta.json"), {})
    clips = load_clips(pdir)
    thumb = m.get("thumbnail") or ""
    if not thumb and clips:
        f = clips[0].get("file", "")
        thumb = f"/clips/{pid}/{os.path.splitext(f)[0]}.jpg" if f else ""
    if not thumb:  # failed/running YouTube jobs have no clips yet: use the video's own thumbnail
        yt = re.search(r"(?:youtube\.com/(?:watch\?v=|shorts/|live/)|youtu\.be/)([\w-]{11})", m.get("source", ""))
        thumb = f"https://i.ytimg.com/vi/{yt.group(1)}/hqdefault.jpg" if yt else ""
    return {"id": pid, "title": m.get("title") or pid, "source": m.get("source", ""),
            "thumbnail": thumb, "duration": m.get("duration", 0), "created": m.get("created", 0),
            "status": m.get("status", "unknown"), "clip_count": len(clips) or m.get("clip_count", 0),
            "mode": m.get("mode", ""), "source_slug": m.get("source_slug", ""),
            # finish time for the 30-day cleanup; retention.py stamps it, meta's last write until then
            "done_at": m.get("done_at") or (os.path.getmtime(os.path.join(pdir, "meta.json"))
                                            if m.get("status") == "done" else None)}


def list_projects(base):
    out = []
    if not os.path.isdir(base):
        return out
    for pid in os.listdir(base):
        s = summary(base, pid)
        if s:
            out.append(s)
    out.sort(key=lambda m: m.get("created", 0), reverse=True)
    return out


def unnamed(title):
    """True for a title that is really a URL, a query string or a bare video id."""
    t = str(title or "").strip()
    return not t or t.startswith(("http://", "https://", "www.")) or "watch?v=" in t or (
        bool(re.fullmatch(r"[A-Za-z0-9_-]{11}", t)) and not t.isalpha())


def backfill_titles(base, run=subprocess.run, timeout=30):
    """One-off, idempotent: name old projects after what the video/stream was called (meta "title_fixed").
    URL projects with an unnamed title ask yt-dlp (failures ignored, retried next start); live projects
    use meta "stream_title" when present. Returns the number of projects renamed."""
    n = 0
    if not os.path.isdir(base):
        return 0
    for pid in sorted(os.listdir(base)):
        pdir = project_dir(base, pid)
        if not pdir:
            continue
        mp = os.path.join(pdir, "meta.json")
        m = _read(mp, {})
        if not isinstance(m, dict) or m.get("title_fixed"):
            continue
        t = ""
        if m.get("mode") == "live":
            st = " ".join(str(m.get("stream_title") or "").split())
            if st:
                day = time.strftime("%Y-%m-%d", time.localtime(m.get("created") or 0))
                t = f"{st[:100]} ({m.get('uploader', '')}, {day})"
        elif str(m.get("source", "")).lower().startswith(("http://", "https://")) and unnamed(m.get("title")):
            try:
                r = run([sys.executable, "-m", "yt_dlp", "--no-warnings", "--no-playlist", "--skip-download",
                         "--print", "title", m["source"]], capture_output=True, text=True, timeout=timeout,
                        creationflags=0x08000000 if os.name == "nt" else 0)
                t = " ".join((r.stdout or "").split())[:120] if r.returncode == 0 else ""
            except (OSError, subprocess.SubprocessError):
                t = ""
        if t:
            m["title"], m["title_fixed"] = t, True
            with open(mp, "w", encoding="utf-8") as f:
                json.dump(m, f)
            n += 1
    return n


def rename(base, pid, title):
    """Returns (summary, error)."""
    pdir = project_dir(base, pid)
    if not pdir:
        return None, "project not found"
    t = " ".join(str(title or "").split())[:120]
    if not t:
        return None, "title required"
    mp = os.path.join(pdir, "meta.json")
    m = _read(mp, {})
    m["title"] = t
    with open(mp, "w", encoding="utf-8") as f:
        json.dump(m, f)
    return summary(base, pid), None


def delete_project(base, pid, confirm, running=False):
    """Returns (ok, error, http_status). Needs confirm is True; refuses running jobs."""
    pdir = project_dir(base, pid)
    if not pdir:
        return False, "project not found", 404
    if confirm is not True:
        return False, "confirm=true required to delete a project and its files", 400
    if running:
        return False, "project is still running", 409
    shutil.rmtree(pdir)
    return True, None, 200


def _inside(pdir, name):
    n = os.path.basename(str(name or ""))
    if not n or n in (".", "..") or n != name:
        return None
    p = os.path.join(pdir, n)
    # compare real paths on both sides: a short 8.3 name (C:\Users\RUNNER~1) must still match
    return p if os.path.dirname(os.path.realpath(p)) == os.path.realpath(pdir) else None


def clip_files(pdir, entry):
    """All on-disk files belonging to one clip entry (all aspects, posters, srt, txt, spec)."""
    names = set()
    for f in list((entry.get("files") or {}).values()) + [entry.get("file")]:
        if f:
            stem = os.path.splitext(f)[0]
            names |= {f, stem + ".jpg"}
    base = entry.get("base") or (os.path.splitext(entry["file"])[0] if entry.get("file") else "")
    if base:
        names |= {base + ".srt", base + ".youtube.txt", base + ".edit.json", base + ".src.mp4", base + ".src.mp4.key"}
        # live clips keep their source span; re-rendered versions point at the original's span and must not delete it
        names |= {f for f in (entry.get("span") or {}).values() if isinstance(f, str) and f.startswith(base + ".")}
    return [p for p in (_inside(pdir, n) for n in sorted(names)) if p and os.path.isfile(p)]


def find_clip(clips, fname):
    for i, c in enumerate(clips):
        if fname == c.get("file") or fname in (c.get("files") or {}).values():
            return i
    return -1


def delete_clip(pdir, fname):
    """Remove one clip (all its files) from a project. Returns (entry, error)."""
    clips = load_clips(pdir)
    i = find_clip(clips, fname)
    if i < 0:
        return None, "clip not found"
    entry = clips.pop(i)
    # newer versions of a live clip re-render from the ORIGINAL's kept span: never delete one still in use
    used = {os.path.basename(str((c.get("span") or {}).get(k, ""))) for c in clips for k in ("file", "words")} - {""}
    for p in clip_files(pdir, entry):
        if os.path.basename(p) not in used:
            os.remove(p)
    save_clips(pdir, clips)
    return entry, None


def default_youtube_txt(entry):
    return f"TITLE\n{(entry.get('title') or 'Clip')[:100]}\n\nDESCRIPTION\n{entry.get('reason', '')}\n"


def build_zip(pdir, dest):
    """Write every clip's mp4s + .srt + .youtube.txt to a zip at `dest`. Returns file count."""
    n = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_STORED) as z:
        for e in load_clips(pdir):
            for p in clip_files(pdir, e):
                if p.endswith((".edit.json", ".jpg", ".src.mp4", ".key", ".span.mp4", ".span.json")):
                    continue
                z.write(p, os.path.basename(p))
                n += 1
            base = e.get("base") or os.path.splitext(e.get("file", "clip"))[0]
            if not os.path.isfile(os.path.join(pdir, base + ".youtube.txt")):
                z.writestr(base + ".youtube.txt", default_youtube_txt(e))
                n += 1
    return n

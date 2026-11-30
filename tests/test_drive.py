"""Google Drive mirror: all HTTP is a mocked httpx transport, nothing touches the network."""
import json
import os
import re
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import drive as D  # noqa: E402
from clipper import sources as S  # noqa: E402
from clipper import ytstats as Y  # noqa: E402

UTC = timezone.utc
FOLDER = D.DEFAULT_FOLDER
SUNDAY = datetime(2026, 11, 29, 15, 0, tzinfo=UTC)      # 10 AM Eastern on a Sunday
MONDAY = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeDrive:
    def __init__(self):
        self.files, self.calls, self.puts = {}, [], []
        self.fail_puts = 0          # next N chunk PUTs answer 503
        self.error = None           # (status, reason, message) for every request
        self.init_body = None
        self.n = 0
        self.folders = {FOLDER}

    def add(self, name, props, created, fid=None):
        self.n += 1
        fid = fid or f"f{self.n}"
        self.files[fid] = {"id": fid, "name": name, "createdTime": created, "appProperties": dict(props)}
        return fid

    def __call__(self, req):
        u, m = str(req.url), req.method
        self.calls.append((m, u))
        if self.error:
            st, reason, msg = self.error
            return httpx.Response(st, json={"error": {"message": msg, "errors": [{"reason": reason}]}})
        if m == "POST" and "upload/drive/v3/files" in u:
            self.init_body = json.loads(req.content)
            return httpx.Response(200, headers={"Location": "https://upload.example/session1"})
        if m == "PUT":
            self.puts.append(req.headers["Content-Range"])
            if self.fail_puts:
                self.fail_puts -= 1
                return httpx.Response(503)
            if req.headers["Content-Range"].startswith("bytes */"):
                last = self.puts_ok_to
                return httpx.Response(308, headers={"Range": f"bytes=0-{last}"} if last >= 0 else {})
            a, b, total = (int(x) for x in re.match(r"bytes (\d+)-(\d+)/(\d+)", req.headers["Content-Range"]).groups())
            self.puts_ok_to = b
            if b + 1 < total:
                return httpx.Response(308, headers={"Range": f"bytes=0-{b}"})
            fid = self.add(self.init_body["name"], self.init_body["appProperties"], iso(datetime.now(UTC)))
            return httpx.Response(200, json={"id": fid})
        if m == "GET" and u.startswith(D.API + "/files/"):  # folder access check
            fid = u.split("/files/")[1].split("?")[0]
            return httpx.Response(200, json={"id": fid}) if fid in self.folders else httpx.Response(404, json={"error": {"message": "nf"}})
        if m == "POST" and u.startswith(D.API + "/files"):  # create folder
            self.n += 1
            self.folders.add(f"dir{self.n}")
            self.created_folder = json.loads(req.content)
            return httpx.Response(200, json={"id": f"dir{self.n}"})
        if m == "GET" and u.startswith(D.API + "/files"):
            q = req.url.params["q"]
            hit = re.search(r"key='clip_file' and value='((?:[^'\\]|\\.)*)'", q)
            out = [f for f in self.files.values()
                   if (not hit or f["appProperties"].get("clip_file") == hit.group(1).replace("\\'", "'"))
                   and f["appProperties"].get("clipper") == ("1" if "key='clipper'" in q else f["appProperties"].get("clipper"))]
            return httpx.Response(200, json={"files": out})
        if m == "PATCH":
            fid = u.split("/files/")[1].split("?")[0]
            self.files[fid]["appProperties"].update(json.loads(req.content)["appProperties"])
            return httpx.Response(200, json={"id": fid})
        if m == "DELETE":
            fid = u.split("/files/")[1]
            if fid not in self.files:
                return httpx.Response(404, json={"error": {"message": "nf"}})
            del self.files[fid]
            return httpx.Response(204)
        return httpx.Response(404)

    puts_ok_to = -1


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.old = (Y.YT_DIR, Y._transport, Y.CHUNK, D.DIR, dict(D._q), dict(D._state))
        Y.YT_DIR = self.t / "yt"
        Y.YT_DIR.mkdir()
        Y.CHUNK = 4
        D.DIR = self.t / "src"
        D._q.clear()
        D._ok_folders.clear()
        D._state["error"] = None
        self.old_kick, D.kick = D.kick, lambda: None   # tests drive run_pass by hand, no worker thread
        (Y.YT_DIR / "client_secret.json").write_text(json.dumps({"installed": {"client_id": "c", "client_secret": "s"}}))
        self.token(" ".join(Y.SCOPES + Y.DRIVE_SCOPES))
        self.jobs = self.t / "jobs"
        self.mp4 = self.t / "clip.mp4"
        self.mp4.write_bytes(b"0123456789")
        self.fake = FakeDrive()
        Y._transport = httpx.MockTransport(self.fake)

    def token(self, scope):
        (Y.YT_DIR / "token.json").write_text(json.dumps(
            {"access_token": "tok", "refresh_token": "ref", "expires_at": time.time() + 3000, "scope": scope}))

    def tearDown(self):
        Y.YT_DIR, Y._transport, Y.CHUNK, D.DIR = self.old[:4]
        D.kick = self.old_kick
        D._q.clear()
        D._q.update(self.old[4])
        D._state.update(self.old[5])
        self.tmp.cleanup()

    def project(self, pid="job1", clips=(("01_a", "Big play", 91),), uploader="caseoh_"):
        p = self.jobs / pid
        p.mkdir(parents=True, exist_ok=True)
        (p / "meta.json").write_text(json.dumps({"id": pid, "uploader": uploader}))
        out = []
        for base, title, score in clips:
            for fn in (base + ".mp4", base + "_1x1.mp4"):
                (p / fn).write_bytes(b"0123456789")
            out.append({"file": base + ".mp4", "files": {"9:16": base + ".mp4", "1:1": base + "_1x1.mp4"},
                        "title": title, "score": score})
        (p / "clips.json").write_text(json.dumps(out))
        return pid


class Upload(Base):
    def test_resumable_happy_path_and_chunk_resume(self):
        r = D.upload_clip(str(self.mp4), "91 - Big (x).mp4", FOLDER,
                          {"clipper": "1", "clip_file": "j/a.mp4", "project": "j", "score": 91, "scheduled_at": ""})
        self.assertFalse(r["existed"])
        self.assertEqual(self.fake.puts, ["bytes 0-3/10", "bytes 4-7/10", "bytes 8-9/10"])
        b = self.fake.init_body
        self.assertEqual((b["name"], b["parents"]), ("91 - Big (x).mp4", [FOLDER]))
        self.assertEqual(b["appProperties"], {"clipper": "1", "clip_file": "j/a.mp4", "project": "j", "score": "91"})
        self.assertEqual(self.fake.files[r["id"]]["appProperties"]["clip_file"], "j/a.mp4")

    def test_retries_5xx_then_resumes_from_server_offset(self):
        self.fake.fail_puts = 0
        orig, state = self.fake.__call__, {"n": 0}

        def flaky(req):
            if req.method == "PUT" and req.headers["Content-Range"].startswith("bytes 4-") and state["n"] == 0:
                state["n"] = 1
                return httpx.Response(503)
            return orig(req)
        Y._transport = httpx.MockTransport(flaky)
        D.upload_clip(str(self.mp4), "n.mp4", FOLDER, {"clipper": "1", "clip_file": "j/a.mp4"})
        self.assertEqual(self.fake.puts[:3], ["bytes 0-3/10", "bytes */10", "bytes 4-7/10"])
        self.assertEqual(self.fake.puts[-1], "bytes 8-9/10")
        self.assertEqual(len(self.fake.files), 1)

    def test_gives_up_after_three_retries(self):
        self.fake.fail_puts = 99
        with self.assertRaises(Y.YTError) as cm:
            D.upload_clip(str(self.mp4), "n.mp4", FOLDER, {"clipper": "1", "clip_file": "j/a.mp4"})
        self.assertIn("kept failing", str(cm.exception))

    def test_skips_when_already_uploaded(self):
        fid = self.fake.add("old.mp4", {"clipper": "1", "clip_file": "j/a.mp4"}, iso(SUNDAY))
        r = D.upload_clip(str(self.mp4), "n.mp4", FOLDER, {"clipper": "1", "clip_file": "j/a.mp4"})
        self.assertEqual(r, {"id": fid, "existed": True})
        self.assertEqual(self.fake.puts, [])
        self.assertEqual([c for c in self.fake.calls if c[0] == "POST"], [])

    def test_scheduled_at_updates_existing_file(self):
        fid = self.fake.add("old.mp4", {"clipper": "1", "clip_file": "j/a.mp4"}, iso(SUNDAY))
        D.upload_clip(str(self.mp4), "n.mp4", FOLDER, {"clipper": "1", "clip_file": "j/a.mp4", "scheduled_at": "2026-12-05T21:00:00Z"})
        self.assertEqual(self.fake.files[fid]["appProperties"]["scheduled_at"], "2026-12-05T21:00:00Z")
        self.assertEqual(self.fake.puts, [])

    def test_quote_in_clip_file_is_escaped_in_query(self):
        D.find_existing(httpx.Client(transport=Y._transport), FOLDER, "j/it's.mp4")
        q = httpx.URL(self.fake.calls[-1][1]).params["q"]
        self.assertIn(r"value='j/it\'s.mp4'", q)
        self.assertIn("trashed=false", q)
        self.assertTrue(q.startswith(f"'{FOLDER}' in parents and appProperties has {{ key='clip_file'"))

    def test_name(self):
        n = D.clip_name(91.4, 'Wow: "a/b" <c>?', "case:oh")
        self.assertEqual(n, "91 - Wow a b c (case oh).mp4")
        long = D.clip_name(5, "x" * 300, "creator")
        self.assertEqual(len(long), D.NAME_MAX)
        self.assertTrue(long.endswith(" (creator).mp4"))


class Errors(Base):
    def check(self, status, reason, msg, expect):
        self.fake.error = (status, reason, msg)
        with self.assertRaises(Y.YTError) as cm:
            D.upload_clip(str(self.mp4), "n.mp4", FOLDER, {"clipper": "1", "clip_file": "j/a.mp4"})
        self.assertIn(expect, str(cm.exception))

    def test_mapping(self):
        self.check(403, "accessNotConfigured", "Drive API has not been used", "Enable the Google Drive API in the Google Cloud project that owns client_secret.json")
        self.check(403, "storageQuotaExceeded", "full", "Google Drive is full. Run the cleanup or free space.")
        self.check(404, "notFound", "File not found", "The Drive folder was not found or Clipper can't add files to it.")
        self.check(403, "insufficientPermissions", "Insufficient Permission", "Reconnect YouTube to allow Drive backup")
        self.check(401, "authError", "bad", "Reconnect YouTube")


class Queue(Base):
    def test_hooks_queue_only_the_916_mp4_and_upload_in_order(self):
        pid = self.project(clips=(("01_a", "First", 90), ("02_b", "Second", 80)))
        self.assertEqual(D.queue_project(self.jobs, pid), 2)
        self.assertEqual(list(D._q), [f"{pid}/01_a.mp4", f"{pid}/02_b.mp4"])
        self.assertEqual(D.run_pass(), 2)
        names = [f["name"] for f in self.fake.files.values()]
        self.assertEqual(names, ["90 - First (caseoh_).mp4", "80 - Second (caseoh_).mp4"])
        led = json.load(open(D._path()))["files"]
        self.assertEqual(set(led), {f"{pid}/01_a.mp4", f"{pid}/02_b.mp4"})
        self.assertTrue(led[f"{pid}/01_a.mp4"]["drive_id"] and led[f"{pid}/01_a.mp4"]["uploaded_at"])
        self.assertEqual(D.queue_project(self.jobs, pid), 0)   # ledger: never queued twice
        self.assertEqual(D.status()["uploaded_count"], 2)

    def test_hand_made_folder_falls_back_to_own_folder(self):
        self.fake.folders = set()  # drive.file cannot see the folder MJ made by hand: 404
        pid = self.project()
        D.queue_project(self.jobs, pid)
        self.assertEqual(D.run_pass(), 1)
        own = D.settings()["folder_id"]
        self.assertTrue(own.startswith("dir"))
        self.assertEqual(self.fake.created_folder, {"name": "Clipper clips", "mimeType": "application/vnd.google-apps.folder"})
        self.assertEqual(self.fake.init_body["parents"], [own])
        pid2 = self.project("job2")
        D.queue_project(self.jobs, pid2)
        D.run_pass()
        self.assertEqual(sum(1 for m, u in self.fake.calls if m == "POST" and "upload" not in u), 1)  # made once

    def test_background_worker_uploads(self):
        D.kick = self.old_kick
        pid = self.project()
        D.queue_project(self.jobs, pid)
        for _ in range(100):
            if not D._q and self.fake.files:
                break
            time.sleep(0.05)
        self.assertEqual(len(self.fake.files), 1)

    def test_failure_keeps_item_and_next_pass_retries_in_order(self):
        pid = self.project(clips=(("01_a", "First", 90), ("02_b", "Second", 80)))
        D.queue_project(self.jobs, pid)
        self.fake.error = (500, "backendError", "boom")
        self.assertEqual(D.run_pass(), 0)
        self.assertEqual(len(D._q), 2)
        self.assertIn("boom", D.status()["last_error"] or "")
        self.fake.error = None
        self.assertEqual(D.run_pass(), 2)
        self.assertEqual(len(D._q), 0)
        self.assertIsNone(D.status()["last_error"])
        self.assertEqual([f["name"][:2] for f in self.fake.files.values()], ["90", "80"])

    def test_scheduled_uploads_if_missing_with_publish_time(self):
        pid = self.project()
        D.queue_scheduled(self.jobs, pid, "01_a.mp4", "2026-12-05T21:00:00Z")
        D.run_pass()
        f = next(iter(self.fake.files.values()))
        self.assertEqual(f["appProperties"]["scheduled_at"], "2026-12-05T21:00:00Z")
        self.assertEqual(json.load(open(D._path()))["files"][f"{pid}/01_a.mp4"]["scheduled_at"], "2026-12-05T21:00:00Z")

    def test_scheduled_updates_property_when_already_uploaded(self):
        pid = self.project()
        D.queue_project(self.jobs, pid)
        D.run_pass()
        n_puts = len(self.fake.puts)
        D.queue_scheduled(self.jobs, pid, "01_a.mp4", "2026-12-05T21:00:00Z")
        D.run_pass()
        self.assertEqual(len(self.fake.puts), n_puts)
        self.assertEqual(len(self.fake.files), 1)
        self.assertEqual(next(iter(self.fake.files.values()))["appProperties"]["scheduled_at"], "2026-12-05T21:00:00Z")

    def test_off_or_missing_scope_queues_nothing(self):
        pid = self.project()
        D.save_settings({"enabled": False})
        self.assertEqual(D.queue_project(self.jobs, pid), 0)
        D.save_settings({"enabled": True})
        self.token("https://www.googleapis.com/auth/youtube.upload")
        self.assertEqual(D.queue_project(self.jobs, pid), 0)
        self.assertIn("Reconnect YouTube to allow Drive backup", D.status()["last_error"])
        with self.assertRaises(Y.YTError):
            D.sync_all(self.jobs)

    def test_sync_all_backfills_only_missing(self):
        a, b = self.project("jobA"), self.project("jobB")
        D.queue_project(self.jobs, a)
        D.run_pass()
        self.assertEqual(D.sync_all(self.jobs), {"queued": 1})
        self.assertEqual(list(D._q), [f"{b}/01_a.mp4"])

    def test_missing_file_is_dropped(self):
        pid = self.project()
        D.queue_project(self.jobs, pid)
        os.remove(self.jobs / pid / "01_a.mp4")
        self.assertEqual(D.run_pass(), 0)
        self.assertEqual(len(D._q), 0)

    def test_status_shape_and_settings(self):
        st = D.status()
        self.assertEqual(set(st), {"enabled", "can_drive", "folder_id", "queued", "uploaded_count", "last_cleanup", "last_error"})
        self.assertEqual((st["enabled"], st["can_drive"], st["folder_id"]), (True, True, FOLDER))
        s, errs = D.save_settings({"enabled": False, "folder_id": "abcDEF1234567"})
        self.assertEqual((errs, s["folder_id"], s["enabled"]), ([], "abcDEF1234567", False))
        self.assertEqual(D.status()["folder_id"], "abcDEF1234567")
        self.assertTrue(D.save_settings({"folder_id": "bad id!"})[1])
        self.assertEqual(D.save_settings({"folder_id": ""})[0]["folder_id"], FOLDER)
        self.token(Y.UPLOAD_SCOPE)
        self.assertFalse(D.status()["can_drive"])
        self.assertFalse(Y.DRIVE_SCOPE in Y.SCOPES)  # Google refuses YouTube + Drive in one consent
        (Y.YT_DIR / "drive_token.json").write_text(json.dumps(
            {"access_token": "dtok", "refresh_token": "dref", "expires_at": time.time() + 3000, "scope": Y.DRIVE_SCOPE}))
        self.assertTrue(D.status()["can_drive"])  # separate Drive sign-in
        self.assertEqual(Y._access_token("drive"), "dtok")
        self.assertEqual(Y._access_token(), "tok")


class Cleanup(Base):
    def seed(self):
        old = iso(SUNDAY - timedelta(days=8))
        new = iso(SUNDAY - timedelta(days=2))
        p = {"clipper": "1"}
        ids = {
            "old": self.fake.add("old", p, old),
            "recent": self.fake.add("recent", p, new),
            "old_future": self.fake.add("oldfuture", {**p, "scheduled_at": iso(SUNDAY + timedelta(days=2))}, old),
            "old_past": self.fake.add("oldpast", {**p, "scheduled_at": iso(SUNDAY - timedelta(days=3))}, old),
            "foreign": self.fake.add("foreign", {}, old),
        }
        return ids

    def test_dry_run_deletes_nothing_and_lists(self):
        ids = self.seed()
        r = D.cleanup(dry_run=True, now=SUNDAY)
        self.assertEqual(sorted(f["name"] for f in r["files"]), ["old", "oldpast"])
        self.assertEqual((r["kept_scheduled"], r["kept_recent"]), (1, 1))
        self.assertEqual(len(self.fake.files), 5)
        self.assertFalse([c for c in self.fake.calls if c[0] == "DELETE"])
        self.assertIn(ids["foreign"], self.fake.files)

    def test_real_run_deletes_only_old_unscheduled_clipper_files(self):
        ids = self.seed()
        r = D.cleanup(dry_run=False, now=SUNDAY)
        self.assertEqual(sorted(f["name"] for f in r["files"]), ["old", "oldpast"])
        self.assertEqual(set(self.fake.files), {ids["recent"], ids["old_future"], ids["foreign"]})
        led = json.load(open(D._path()))
        self.assertEqual(sorted(d["name"] for d in led["deleted"]), ["old", "oldpast"])
        for c in self.fake.calls:   # the folder + clipper property are always in the query
            if c[0] == "GET":
                q = httpx.URL(c[1]).params["q"]
                self.assertIn(f"'{FOLDER}' in parents", q)
                self.assertIn("appProperties has { key='clipper' and value='1' }", q)

    def test_deleted_clip_is_not_reuploaded_by_sync(self):
        pid = self.project()
        D.queue_project(self.jobs, pid)
        D.run_pass()
        for f in self.fake.files.values():
            f["createdTime"] = iso(SUNDAY - timedelta(days=9))
        D.cleanup(dry_run=False, now=SUNDAY)
        self.assertEqual(len(self.fake.files), 0)
        self.assertEqual(D.sync_all(self.jobs), {"queued": 0})
        self.assertEqual(D.status()["uploaded_count"], 0)
        D.queue_scheduled(self.jobs, pid, "01_a.mp4", "2026-12-20T21:00:00Z")   # scheduling later re-uploads it
        D.run_pass()
        self.assertEqual(len(self.fake.files), 1)

    def test_only_sundays_eastern_and_once_per_sunday(self):
        self.seed()
        self.assertIsNone(D.tick(MONDAY))
        self.assertEqual(len(self.fake.files), 5)
        # 03:00 UTC Sunday is still Saturday night in Eastern
        self.assertIsNone(D.tick(datetime(2026, 11, 29, 3, 0, tzinfo=UTC)))
        self.assertEqual(len(self.fake.files), 5)
        r = D.tick(SUNDAY)
        self.assertEqual(len(r["files"]), 2)
        self.assertEqual(D.status()["last_cleanup"], "2026-11-29")
        self.fake.add("another old", {"clipper": "1"}, iso(SUNDAY - timedelta(days=30)))
        n = len(self.fake.files)
        self.assertIsNone(D.tick(SUNDAY + timedelta(hours=3)))   # same Sunday: no second run
        self.assertEqual(len(self.fake.files), n)
        nxt = SUNDAY + timedelta(days=7)
        self.assertTrue(D.cleanup_due(nxt))
        self.assertIn("another old", [f["name"] for f in D.tick(nxt)["files"]])

    def test_tick_does_nothing_when_off_or_not_connected_for_drive(self):
        self.seed()
        D.save_settings({"enabled": False})
        self.assertIsNone(D.tick(SUNDAY))
        D.save_settings({"enabled": True})
        self.token(Y.UPLOAD_SCOPE)
        self.assertIsNone(D.tick(SUNDAY))
        self.assertEqual(len(self.fake.files), 5)


class Reserved(unittest.TestCase):
    def test_list_profiles_ignores_drive_json(self):
        with tempfile.TemporaryDirectory() as d:
            json.dump({"files": {}, "deleted": []}, open(os.path.join(d, "drive.json"), "w"))
            self.assertIn("drive", S.RESERVED)
            self.assertFalse(S.valid_slug("drive"))
            self.assertEqual(S.list_profiles(d), [])


if __name__ == "__main__":
    unittest.main()

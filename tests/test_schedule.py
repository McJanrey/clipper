"""Schedule on YouTube: resumable upload (mock transport, no network), recording, gate, suggested slot."""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402
from clipper import sources as S  # noqa: E402
from clipper import ytstats as Y  # noqa: E402
from web import server  # noqa: E402

VID = "abcdefghijk"
LOC = "https://upload.test/session1"
UTC = timezone.utc


class Fake:
    """Init -> Location; PUT chunks answer 308 until the last one; videos.list read-back."""
    def __init__(self, keep=True, init=None, put_script=None, size=10):
        self.keep, self.init, self.size = keep, init, size
        self.put_script = list(put_script or [])     # optional leading overrides for PUT responses
        self.init_body, self.puts, self.gets = None, [], []

    def __call__(self, req):
        u = str(req.url)
        if u.startswith(Y.UPLOAD_URL):
            self.init_body = json.loads(req.content)
            self.init_req = req
            return self.init or httpx.Response(200, headers={"Location": LOC})
        if u == LOC:
            cr = req.headers["Content-Range"]
            self.puts.append(cr)
            if self.put_script:
                return self.put_script.pop(0)
            if cr.startswith("bytes */"):
                return httpx.Response(308, headers={"Range": "bytes=0-3"})
            end = int(cr.split("-")[1].split("/")[0])
            if end + 1 >= self.size:
                return httpx.Response(200, json={"id": VID})
            return httpx.Response(308, headers={"Range": f"bytes=0-{end}"})
        if u.startswith(Y.YT + "/videos"):
            self.gets.append(u)
            st = {"privacyStatus": "private"}
            if self.keep:
                st["publishAt"] = "2026-12-04T21:00:00Z"
            return httpx.Response(200, json={"items": [{"id": VID, "status": st}]})
        return httpx.Response(404)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.old = (Y.YT_DIR, Y._transport, Y.CHUNK)
        Y.YT_DIR = self.t / "yt"
        Y.YT_DIR.mkdir()
        Y.CHUNK = 4
        (Y.YT_DIR / "client_secret.json").write_text(json.dumps({"installed": {"client_id": "c", "client_secret": "s"}}))
        self.token(Y.UPLOAD_SCOPE + " https://www.googleapis.com/auth/youtube.readonly")
        self.mp4 = self.t / "clip.mp4"
        self.mp4.write_bytes(b"0123456789")
        self.d = str(self.t / "src")
        self.now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
        self.when = self.now + timedelta(days=3)

    def token(self, scope):
        (Y.YT_DIR / "token.json").write_text(json.dumps(
            {"access_token": "tok", "refresh_token": "ref", "expires_at": time.time() + 3000, "scope": scope}))

    def tearDown(self):
        Y.YT_DIR, Y._transport, Y.CHUNK = self.old
        self.tmp.cleanup()

    def use(self, fake):
        Y._transport = httpx.MockTransport(fake)
        return fake


class Upload(Base):
    def test_happy_path(self):
        f = self.use(Fake())
        pcts = []
        r = Y.schedule_short(str(self.mp4), "Big <win>", "desc", self.when, tags=["a"], progress=pcts.append, now=self.now)
        self.assertEqual(f.puts, ["bytes 0-3/10", "bytes 4-7/10", "bytes 8-9/10"])
        self.assertEqual((r["video_id"], r["publish_at"], r["privacy"], r["publish_at_kept"], r["warning"]),
                         (VID, "2026-12-04T12:00:00Z", "private", True, ""))
        self.assertEqual(pcts[-1], 100)
        self.assertEqual(pcts, sorted(pcts))
        m = f.init_body
        self.assertEqual(m["snippet"]["title"], "Big win")
        self.assertEqual((m["snippet"]["categoryId"], m["snippet"]["tags"]), ("20", ["a"]))
        self.assertEqual(m["status"], {"privacyStatus": "private", "publishAt": "2026-12-04T12:00:00Z", "selfDeclaredMadeForKids": False})
        q = f.init_req.url.params
        self.assertEqual((q["uploadType"], q["part"]), ("resumable", "snippet,status"))
        self.assertEqual(f.init_req.headers["X-Upload-Content-Length"], "10")
        self.assertTrue(any("part=status" in g for g in f.gets))

    def test_title_and_description_limits(self):
        f = self.use(Fake())
        Y.schedule_short(str(self.mp4), "x" * 150, "d" * 6000, self.when, now=self.now)
        self.assertEqual((len(f.init_body["snippet"]["title"]), len(f.init_body["snippet"]["description"])), (100, 5000))

    def test_past_or_too_soon_rejected(self):
        f = self.use(Fake())
        for bad in (self.now - timedelta(hours=1), self.now + timedelta(minutes=10)):
            with self.assertRaisesRegex(Y.YTError, "15 minutes"):
                Y.schedule_short(str(self.mp4), "t", "d", bad, now=self.now)
        self.assertIsNone(f.init_body)  # nothing sent
        Y.schedule_short(str(self.mp4), "t", "d", self.now + timedelta(minutes=16), now=self.now)

    def test_readback_without_publish_at_warns(self):
        self.use(Fake(keep=False))
        r = Y.schedule_short(str(self.mp4), "t", "d", self.when, now=self.now)
        self.assertIs(r["publish_at_kept"], False)
        self.assertIn("YouTube API audit", r["warning"])
        self.assertIn("did not keep the scheduled time", r["warning"])

    def test_quota_error(self):
        err = httpx.Response(403, json={"error": {"message": "q", "errors": [{"reason": "quotaExceeded"}]}})
        self.use(Fake(init=err))
        with self.assertRaisesRegex(Y.YTError, "quota exceeded.*1,600.*tomorrow"):
            Y.schedule_short(str(self.mp4), "t", "d", self.when, now=self.now)

    def test_auth_error(self):
        self.use(Fake(init=httpx.Response(401, json={"error": {"message": "x"}})))
        with self.assertRaisesRegex(Y.YTError, "Reconnect YouTube"):
            Y.schedule_short(str(self.mp4), "t", "d", self.when, now=self.now)

    def test_retry_5xx_then_resume(self):
        f = self.use(Fake(put_script=[httpx.Response(503)]))
        r = Y.schedule_short(str(self.mp4), "t", "d", self.when, now=self.now)
        self.assertEqual(r["video_id"], VID)
        self.assertEqual(f.puts[:2], ["bytes 0-3/10", "bytes */10"])   # status query after the 503, then resume

    def test_gives_up_after_three_failures(self):
        f = self.use(Fake(put_script=[httpx.Response(503)] * 10))
        with self.assertRaisesRegex(Y.YTError, "kept failing"):
            Y.schedule_short(str(self.mp4), "t", "d", self.when, now=self.now)
        self.assertEqual(len(f.puts), 4)  # first try + 3 retries

    def test_missing_upload_scope(self):
        self.token("https://www.googleapis.com/auth/youtube.readonly")
        f = self.use(Fake())
        with self.assertRaisesRegex(Y.YTError, "Reconnect YouTube to allow scheduling"):
            Y.schedule_short(str(self.mp4), "t", "d", self.when, now=self.now)
        self.assertIsNone(f.init_body)


class Status(Base):
    def test_can_upload_from_scope(self):
        self.assertTrue(Y.status()["can_upload"])
        self.token("https://www.googleapis.com/auth/youtube.readonly https://www.googleapis.com/auth/yt-analytics.readonly")
        self.assertFalse(Y.status()["can_upload"])
        self.token("")
        self.assertFalse(Y.status()["can_upload"])
        self.assertIn(Y.UPLOAD_SCOPE, Y.SCOPES)


class Record(Base):
    def test_tracker_and_schedule_json(self):
        S._ensure_tracker_row(self.d, "j1/01.mp4", "creator", predicted=88)
        res = {"video_id": VID, "publish_at": "2026-12-04T21:00:00Z", "publish_at_kept": True}
        Y.record_schedule(self.d, "j1/01.mp4", "creator", "My title", res, now=self.now)
        Y.record_schedule(self.d, "j1/02.mp4", "", "New", dict(res, video_id="zzzzzzzzzzz", publish_at_kept=False), now=self.now + timedelta(hours=1))
        rows = {r["clip_file"]: r for r in S.load_tracker(self.d)}
        a = rows["j1/01.mp4"]
        self.assertEqual((a["posted_url"], a["posted_date"], a["posted_at"], a["predicted_score"]),
                         (f"https://youtube.com/shorts/{VID}", "2026-12-04", "2026-12-04T21:00:00Z", "88"))
        self.assertEqual(rows["j1/02.mp4"]["source"], "youtube")
        items = json.loads(Path(self.d, "schedule.json").read_text())
        self.assertEqual(set(items[0]), {"clip_file", "video_id", "title", "publish_at", "created", "publish_at_kept"})
        up = Y.scheduled(self.d, now=self.now)
        self.assertEqual([i["video_id"] for i in up], ["zzzzzzzzzzz", VID])    # newest first
        self.assertEqual(up[1]["label"], "Friday, Dec 4, 4:00 PM ET")
        self.assertEqual(Y.scheduled(self.d, now=self.now + timedelta(days=5)), [])  # past ones drop off


class Slot(unittest.TestCase):
    def test_default_friday_winter(self):
        r = Y.next_slot(datetime(2026, 12, 1, 12, 0, tzinfo=UTC), [])
        self.assertEqual((r["publish_at"], r["et"], r["learned"]), ("2026-12-04T21:00:00Z", "2026-12-04T16:00", False))
        self.assertEqual(r["label"], "Friday, Dec 4, 4:00 PM ET")

    def test_default_friday_summer(self):
        r = Y.next_slot(datetime(2026, 6, 30, 12, 0, tzinfo=UTC), [])
        self.assertEqual((r["publish_at"], r["label"]), ("2026-07-03T20:00:00Z", "Friday, Jul 3, 4:00 PM ET"))

    def test_at_least_one_hour_ahead(self):
        r = Y.next_slot(datetime(2026, 12, 4, 19, 30, tzinfo=UTC), [])      # Fri 2:30 PM ET -> still today
        self.assertEqual(r["publish_at"], "2026-12-04T21:00:00Z")
        r = Y.next_slot(datetime(2026, 12, 4, 20, 30, tzinfo=UTC), [])      # Fri 3:30 PM ET -> only 30 min left, next week
        self.assertEqual(r["publish_at"], "2026-12-11T21:00:00Z")

    def test_learned_slot(self):
        row = lambda at, v: {"posted_url": "u", "posted_at": at, "views": str(v)}  # noqa: E731
        rows = [row("2026-12-01T13:00:00Z", 1000 + i) for i in range(4)] + [row("2026-12-04T21:30:00Z", 100 + i) for i in range(6)]
        r = Y.next_slot(datetime(2026, 12, 2, 12, 0, tzinfo=UTC), rows)    # Tue 8 AM ET block starts 6 AM
        self.assertTrue(r["learned"])
        self.assertEqual((r["publish_at"], r["label"]), ("2026-12-08T11:00:00Z", "Tuesday, Dec 8, 6:00 AM ET"))


class Endpoints(Base):
    def setUp(self):
        super().setUp()
        self.old_srv = (server.JOBS_DIR, server.SOURCES_DIR, server.live)
        server.JOBS_DIR, server.SOURCES_DIR = self.t / "jobs", self.t / "sources"
        server.JOBS_DIR.mkdir()
        self.channels = {}
        server.live = lambda: type("L", (), {"wl": type("W", (), {"channels": self.channels})()})()
        self.add("abcd1234", {"mode": "file"})
        self.add("live-ninja-20261201-120000", {"mode": "live", "uploader": "ninja", "source_slug": "ninja-src"})
        self.c = TestClient(server.app)

    def add(self, pid, meta):
        d = server.JOBS_DIR / pid
        d.mkdir()
        (d / "meta.json").write_text(json.dumps({"id": pid, "title": "T", "created": 1, "status": "done", **meta}))
        (d / "01_a.mp4").write_bytes(b"0123456789")
        (d / "clips.json").write_text(json.dumps([{"file": "01_a.mp4", "base": "01_a", "title": "A", "score": 80}]))

    def tearDown(self):
        server.JOBS_DIR, server.SOURCES_DIR, server.live = self.old_srv
        super().tearDown()

    def post(self, pid, **kw):
        body = {"pid": pid, "file": "01_a.mp4", "title": "A title", "description": "desc",
                "publish_at": (datetime.now(UTC) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"), **kw}
        return self.c.post("/api/youtube/schedule", json=body)

    def wait(self, job):
        for _ in range(100):
            j = self.c.get(f"/api/youtube/schedule/{job}").json()
            if j["status"] != "running":
                return j
            time.sleep(0.05)
        self.fail("job did not finish")

    def test_permission_gate(self):
        f = self.use(Fake())
        r = self.post("live-ninja-20261201-120000")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["errors"], ["Clipping permission is not confirmed for ninja. Tick it on the Live page first."])
        self.assertIsNone(f.init_body)
        self.assertIn("not confirmed", self.c.get("/api/youtube/next-slot?pid=live-ninja-20261201-120000").json()["blocked"])
        self.channels["ninja"] = {"permission": True}
        r = self.post("live-ninja-20261201-120000")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.wait(r.json()["job"])["status"], "done")  # also releases the file before cleanup

    def test_local_clip_scheduled_and_recorded(self):
        f = self.use(Fake())
        r = self.post("abcd1234")
        self.assertEqual(r.status_code, 200)
        j = self.wait(r.json()["job"])
        self.assertEqual((j["status"], j["pct"], j["result"]["video_id"]), ("done", 100, VID))
        self.assertIn(" ET", j["result"]["label"])
        row = S.load_tracker(str(server.SOURCES_DIR))[0]
        self.assertEqual((row["clip_file"], row["posted_url"]), ("abcd1234/01_a.mp4", f"https://youtube.com/shorts/{VID}"))
        up = self.c.get("/api/youtube/scheduled").json()
        self.assertEqual([i["clip_file"] for i in up], ["abcd1234/01_a.mp4"])
        self.assertEqual(f.init_body["snippet"]["title"], "A title")

    def test_et_input_and_bad_input(self):
        self.use(Fake())
        self.assertEqual(self.post("abcd1234", publish_at="2020-01-01T10:00").status_code, 400)
        self.assertEqual(self.post("abcd1234", publish_at="nope").status_code, 400)
        self.assertEqual(self.post("nothere").status_code, 404)
        self.token(Y.SCOPES[0])
        r = self.post("abcd1234")
        self.assertEqual((r.status_code, r.json()["errors"]), (400, ["Reconnect YouTube to allow scheduling."]))
        self.token(Y.UPLOAD_SCOPE)
        # naive text is US Eastern: Dec 2030 10:00 ET = 15:00Z
        self.assertEqual(Y.parse_publish_at("2030-12-04T10:00", self.now).strftime("%H:%M"), "15:00")

    def test_next_slot_endpoint(self):
        j = self.c.get("/api/youtube/next-slot").json()
        self.assertEqual((j["learned"], j["blocked"]), (False, None))
        self.assertTrue(j["label"].startswith("Friday") and j["label"].endswith("4:00 PM ET"))


if __name__ == "__main__":
    unittest.main()


def test_schedule_json_is_not_a_source_profile(tmp_path):
    """schedule.json sits beside the profiles; listing sources must not choke on it."""
    import json as _json
    from clipper import sources as S
    (tmp_path / "schedule.json").write_text(_json.dumps([{"clip_file": "a/b.mp4"}]), encoding="utf-8")
    (tmp_path / "other.json").write_text("[1, 2]", encoding="utf-8")
    assert S.list_profiles(str(tmp_path)) == []
    assert not S.valid_slug("schedule")

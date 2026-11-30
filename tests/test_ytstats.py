import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import sources as S  # noqa: E402
from clipper import ytstats as Y  # noqa: E402


def vid(n):
    return f"vid{n:08d}"  # 11 chars


def video(i, title, dur="PT30S", views=100, likes=5):
    return {"id": vid(i), "snippet": {"title": title, "publishedAt": "2026-11-20T10:00:00Z"},
            "contentDetails": {"duration": dur}, "statistics": {"viewCount": str(views), "likeCount": str(likes)}}


class Fake:
    """Routes google URLs to canned JSON; records calls."""
    def __init__(self, videos, analytics=None, analytics_status=200):
        self.videos, self.analytics, self.astatus = videos, analytics or {}, analytics_status
        self.calls, self.token_posts = [], 0

    def __call__(self, req):
        u = str(req.url)
        self.calls.append(u)
        if "oauth2.googleapis.com/token" in u:
            self.token_posts += 1
            return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})
        if u.startswith(Y.YT + "/channels"):
            return httpx.Response(200, json={"items": [{"snippet": {"title": "Chan"},
                                                        "contentDetails": {"relatedPlaylists": {"uploads": "UP"}}}]})
        if u.startswith(Y.YT + "/playlistItems"):
            return httpx.Response(200, json={"items": [{"contentDetails": {"videoId": v["id"]}} for v in self.videos]})
        if u.startswith(Y.YT + "/videos"):
            ids = req.url.params["id"].split(",")
            return httpx.Response(200, json={"items": [v for v in self.videos if v["id"] in ids]})
        if u.startswith(Y.ANALYTICS):
            if self.astatus != 200:
                return httpx.Response(self.astatus, json={"error": {"message": "x", "errors": [{"reason": "accessNotConfigured"}]}})
            return httpx.Response(200, json={"rows": [[k, v] for k, v in self.analytics.items()]})
        return httpx.Response(404)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.old = (Y.YT_DIR, Y._transport)
        Y.YT_DIR = t / "yt"
        Y.YT_DIR.mkdir()
        (Y.YT_DIR / "client_secret.json").write_text(json.dumps({"installed": {"client_id": "cid", "client_secret": "sec"}}))
        (Y.YT_DIR / "token.json").write_text(json.dumps({"access_token": "tok", "refresh_token": "ref", "expires_at": time.time() + 3000}))
        self.d = str(t / "src")

    def tearDown(self):
        Y.YT_DIR, Y._transport = self.old
        self.tmp.cleanup()

    def use(self, fake):
        Y._transport = httpx.MockTransport(fake)
        return fake


class Pure(unittest.TestCase):
    def test_duration(self):
        self.assertEqual(Y.parse_duration("PT45S"), 45)
        self.assertEqual(Y.parse_duration("PT1M5S"), 65)
        self.assertEqual(Y.parse_duration("PT1H"), 3600)
        self.assertEqual(Y.parse_duration("junk"), 0)

    def test_normalize(self):
        self.assertEqual(Y.normalize("  He SAID: \"Wow!!\" \U0001F525 #Shorts #fun "), "he said wow")

    def test_match_threshold_and_one_to_one(self):
        shorts = [{"id": "a", "title": "Insane clutch play"}, {"id": "b", "title": "Insane clutch play!!"},
                  {"id": "c", "title": "Totally different"}]
        clips = [{"clip_file": "j/1.mp4", "title": "insane clutch play #Shorts"},
                 {"clip_file": "j/2.mp4", "title": "Insane clutch plays"}]
        m = Y.match_titles(shorts, clips)
        self.assertEqual(len(m), 2)
        self.assertEqual(len({s["id"] for s, _, _ in m}), 2)       # one short per clip
        self.assertEqual(len({c["clip_file"] for _, c, _ in m}), 2)
        self.assertNotIn("c", {s["id"] for s, _, _ in m})          # below 0.85
        # exact normalized match wins the contested clip
        self.assertEqual({s["id"] for s, c, _ in m if c["clip_file"] == "j/1.mp4"}, {"a"})
        self.assertEqual(Y.match_titles([{"id": "x", "title": "abc"}], [{"clip_file": "q", "title": "xyz"}]), [])


class Sync(Base):
    def clips(self):
        return [{"clip_file": "j1/01.mp4", "title": "Big Win", "source": "creator"},
                {"clip_file": "j1/02.mp4", "title": "Other thing", "source": ""}]

    def test_filter_update_and_unmatched(self):
        S._ensure_tracker_row(self.d, "j1/01.mp4", "creator")
        f = self.use(Fake([video(1, "Big Win #Shorts", views=900, likes=40), video(2, "Long one", dur="PT10M"),
                           video(3, "Unrelated", dur="PT20S")], analytics={vid(1): 7}))
        r = Y.sync(self.d, self.clips())
        self.assertEqual((r["channel"], r["shorts_seen"]), ("Chan", 2))
        self.assertEqual([m["clip_file"] for m in r["matched"]], ["j1/01.mp4"])
        self.assertEqual([u["title"] for u in r["unmatched"]], ["Unrelated"])
        row = S.load_tracker(self.d)[0]
        self.assertEqual((row["views"], row["likes"], row["subs_gained"], row["posted_date"]), ("900", "40", "7", "2026-11-20"))
        self.assertEqual(row["posted_url"], f"https://youtube.com/shorts/{vid(1)}")
        self.assertFalse(any(vid(2) in c and "analytics" in c for c in f.calls))

    def test_creates_row_with_source_or_youtube(self):
        self.use(Fake([video(1, "Big Win"), video(2, "Other thing")]))
        Y.sync(self.d, self.clips())
        rows = {r["clip_file"]: r["source"] for r in S.load_tracker(self.d)}
        self.assertEqual(rows, {"j1/01.mp4": "creator", "j1/02.mp4": "youtube"})

    def test_conflict_keeps_row(self):
        S._ensure_tracker_row(self.d, "j1/01.mp4", "creator")
        S.update_tracker_row(self.d, {"clip_file": "j1/01.mp4", "source": "creator",
                                      "posted_url": "https://youtube.com/shorts/ZZZZZZZZZZZ", "views": "5"})
        self.use(Fake([video(1, "Big Win", views=900)]))
        r = Y.sync(self.d, self.clips())
        self.assertEqual(len(r["conflicts"]), 1)
        self.assertEqual(r["matched"], [])
        self.assertEqual(S.load_tracker(self.d)[0]["views"], "5")

    def test_same_video_url_is_not_conflict(self):
        S._ensure_tracker_row(self.d, "j1/01.mp4", "creator")
        S.update_tracker_row(self.d, {"clip_file": "j1/01.mp4", "source": "creator",
                                      "posted_url": f"https://youtu.be/{vid(1)}"})
        self.use(Fake([video(1, "Big Win", views=900)]))
        self.assertEqual(len(Y.sync(self.d, self.clips())["matched"]), 1)

    def test_posted_row_updates_by_id_when_clip_is_deleted(self):
        S._ensure_tracker_row(self.d, "gone/01.mp4", "twitch-x")
        S.update_tracker_row(self.d, {"clip_file": "gone/01.mp4", "source": "twitch-x",
                                      "posted_url": f"https://youtube.com/shorts/{vid(1)}", "views": "0"})
        self.use(Fake([video(1, "Renamed On YouTube", views=62, likes=3)]))
        r = Y.sync(self.d, [])  # the clip file no longer exists, so no title match is possible
        self.assertEqual([m["clip_file"] for m in r["matched"]], ["gone/01.mp4"])
        self.assertEqual(S.load_tracker(self.d)[0]["views"], "62")

    def test_posted_time_moves_to_publish_time_not_back(self):
        S._ensure_tracker_row(self.d, "j1/01.mp4", "creator")
        S.update_tracker_row(self.d, {"clip_file": "j1/01.mp4", "source": "creator",
                                      "posted_url": f"https://youtube.com/shorts/{vid(1)}", "posted_at": "2026-11-01T00:00:00Z"})
        self.use(Fake([video(1, "Big Win", views=5)]))
        Y.sync(self.d, [])
        at = S.load_tracker(self.d)[0]["posted_at"]
        self.assertGreater(at, "2026-11-01T00:00:00Z")  # moved forward to YouTube's publish time

    def test_analytics_failure_keeps_views_and_likes(self):
        S._ensure_tracker_row(self.d, "j1/01.mp4", "creator")
        S.update_tracker_row(self.d, {"clip_file": "j1/01.mp4", "source": "creator", "subs_gained": "3"})
        self.use(Fake([video(1, "Big Win", views=900, likes=40)], analytics_status=403))
        r = Y.sync(self.d, self.clips())
        self.assertIn("YouTube Analytics API", r["analytics_error"])
        row = S.load_tracker(self.d)[0]
        self.assertEqual((row["views"], row["likes"], row["subs_gained"]), ("900", "40", "3"))


class Auth(Base):
    def test_refresh_when_expired(self):
        (Y.YT_DIR / "token.json").write_text(json.dumps({"refresh_token": "ref", "access_token": "old", "expires_at": 1}))
        f = self.use(Fake([]))
        self.assertEqual(Y._access_token(), "new")
        self.assertEqual(f.token_posts, 1)
        self.assertEqual(json.loads((Y.YT_DIR / "token.json").read_text())["refresh_token"], "ref")
        Y._access_token()
        self.assertEqual(f.token_posts, 1)  # cached now

    def test_revoked_says_reconnect(self):
        (Y.YT_DIR / "token.json").write_text(json.dumps({"refresh_token": "ref", "expires_at": 1}))
        Y._transport = httpx.MockTransport(lambda r: httpx.Response(400, json={"error": "invalid_grant"}))
        with self.assertRaisesRegex(Y.YTError, "Reconnect YouTube"):
            Y._access_token()

    def test_not_connected(self):
        (Y.YT_DIR / "token.json").unlink()
        self.assertFalse(Y.status()["connected"])
        with self.assertRaisesRegex(Y.YTError, "not connected"):
            Y.sync(self.d, [])

    def test_missing_client_secret(self):
        (Y.YT_DIR / "client_secret.json").unlink()
        with self.assertRaisesRegex(Y.YTError, "client_secret.json"):
            Y.connect(open_browser=False)

    def test_api_not_enabled_names_api(self):
        Y._transport = httpx.MockTransport(lambda r: httpx.Response(403, json={"error": {"message": "x", "errors": [{"reason": "accessNotConfigured"}]}}))
        with self.assertRaisesRegex(Y.YTError, "YouTube Data API v3"):
            Y._channel()

    def test_quota(self):
        Y._transport = httpx.MockTransport(lambda r: httpx.Response(403, json={"error": {"message": "x", "errors": [{"reason": "quotaExceeded"}]}}))
        with self.assertRaisesRegex(Y.YTError, "quota"):
            Y._channel()


if __name__ == "__main__":
    unittest.main()

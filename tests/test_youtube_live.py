import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import twitch as T  # noqa: E402
from clipper import livewatch as LW  # noqa: E402

CANON = '<link rel="canonical" href="https://www.youtube.com/watch?v=abcdefghijk">'
OG = '<meta property="og:title" content="Late night &amp; chill">'
UC = "UCabcdefghijklmnopqrstuv"


class LivePage(unittest.TestCase):
    def test_live(self):
        r = LW.parse_yt_live(f'{OG}{CANON}..."isLiveNow":true...')
        self.assertEqual(r, {"viewers": 0, "title": "Late night & chill", "game": ""})

    def test_live_via_islive_needs_canonical(self):
        self.assertIsNotNone(LW.parse_yt_live(f'{OG}{CANON}"isLive":true'))
        self.assertIsNone(LW.parse_yt_live(f'{OG}"isLive":true'))  # channel page, no watch redirect

    def test_upcoming_is_not_live(self):
        self.assertIsNone(LW.parse_yt_live(f'{OG}{CANON}"isLiveNow":true,"isUpcoming":true'))

    def test_offline(self):
        self.assertIsNone(LW.parse_yt_live(f'{OG}{CANON}"isLiveNow":false'))
        self.assertIsNone(LW.parse_yt_live("<html></html>"))

    def test_yt_live_fetches_live_page(self):
        seen = []
        orig = LW.YW.http_get
        LW.YW.http_get = lambda u: seen.append(u) or f"{OG}{CANON}\"isLiveNow\":true"
        try:
            self.assertTrue(LW.yt_live("https://www.youtube.com/@foo/"))
        finally:
            LW.YW.http_get = orig
        self.assertEqual(seen, ["https://www.youtube.com/@foo/live"])


class Validation(unittest.TestCase):
    def test_handle_forms(self):
        for raw in ("@Foo.Bar", "Foo.Bar", "https://www.youtube.com/@Foo.Bar", "youtube.com/@Foo.Bar/live",
                    "https://m.youtube.com/@Foo.Bar/streams"):
            c, e = T.validate_channel({"platform": "youtube", "url": raw})
            self.assertEqual(e, [], raw)
            self.assertEqual(c["url"], "https://www.youtube.com/@Foo.Bar")
            self.assertEqual((c["login"], c["platform"]), ("yt_foo_bar", "youtube"))
            self.assertTrue(T.valid_login(c["login"]))

    def test_channel_url(self):
        c, e = T.validate_channel({"platform": "youtube", "url": f"https://www.youtube.com/channel/{UC}"})
        self.assertEqual(e, [])
        self.assertEqual(c["url"], f"https://www.youtube.com/channel/{UC}")
        self.assertTrue(T.valid_login(c["login"]) and c["login"].startswith("yt_"))

    def test_key_capped_at_25(self):
        c, e = T.validate_channel({"platform": "youtube", "url": "@" + "a" * 30})
        self.assertEqual(e, [])
        self.assertEqual(len(c["login"]), 25)

    def test_bad_youtube_input(self):
        for raw in ("", "@", "@a b", "https://evil.com/@foo", "https://www.youtube.com/watch?v=x", "@a/../b"):
            self.assertTrue(T.validate_channel({"platform": "youtube", "url": raw})[1], raw)

    def test_twitch_unchanged(self):
        c, e = T.validate_channel({"login": "@Foo_1"})
        self.assertEqual((e, c["login"], c["platform"], c["url"]), ([], "foo_1", "twitch", ""))
        self.assertTrue(T.validate_channel({"login": "ab"})[1])
        self.assertTrue(T.validate_channel({"login": "a.b"})[1])
        # an unknown platform falls back to twitch rules
        self.assertTrue(T.validate_channel({"platform": "x", "url": "@foo"})[1])

    def test_update_and_reload_keep_key(self):
        with tempfile.TemporaryDirectory() as d:
            wl = T.Watchlist(os.path.join(d, "w.json"))
            ch, errs = wl.add({"platform": "youtube", "url": "@Foo"})
            self.assertEqual(errs, [])
            self.assertTrue(wl.update(ch["login"], {"min_score": 80})[0])
            self.assertEqual(wl.add({"platform": "youtube", "url": "https://youtube.com/@foo"})[1],
                             ["channel already in the watch list"])
            wl2 = T.Watchlist(os.path.join(d, "w.json"))
            self.assertEqual(wl2.channels[ch["login"]]["url"], "https://www.youtube.com/@Foo")
            self.assertEqual(wl2.channels[ch["login"]]["min_score"], 80)


class FakeRec:
    up = True
    pids = []

    def alive(self):
        return self.up

    def stop(self):
        self.up = False


class ManagerDispatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now, self.calls, self.rec_calls, self.chats = 1_000_000.0, [], [], []
        d = LW.Deps()
        d.live_check = lambda login: self.calls.append(("twitch", login)) or {"viewers": 1, "title": "t", "game": "g"}
        d.yt_live_check = lambda url: self.calls.append(("youtube", url)) or {"viewers": 0, "title": "yt", "game": ""}
        d.start_recorder = lambda *a, **k: self.rec_calls.append((a, k)) or FakeRec()
        d.start_chat = lambda login, path: self.chats.append(login) or FakeRec()
        d.free_gb = lambda p: 100.0
        d.probe = lambda p: 100.0
        self.m = LW.Manager(os.path.join(self.tmp.name, "tw"), os.path.join(self.tmp.name, "jobs"), d,
                            clock=lambda: self.now)
        os.makedirs(self.m.jobs_dir, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_poll_dispatches_by_platform(self):
        self.m.wl.add({"login": "foo"})
        yt, _ = self.m.wl.add({"platform": "youtube", "url": "@bar"})
        self.m.tick(self.now)
        self.assertIn(("twitch", "foo"), self.calls)
        self.assertIn(("youtube", "https://www.youtube.com/@bar"), self.calls)
        self.assertEqual(self.m.status_by[yt["login"]]["title"], "yt")
        self.assertTrue(self.m.status_by[yt["login"]]["live"])

    def test_youtube_records_live_url_and_skips_chat(self):
        self.m.wl.add({"login": "foo"})
        yt, _ = self.m.wl.add({"platform": "youtube", "url": "@bar"})
        self.m.tick(self.now)
        self.m.tick(self.now + 1)
        urls = {k.get("url") for a, k in self.rec_calls if a[0] == yt["login"]}
        self.assertEqual(urls, {"https://www.youtube.com/@bar/live"})
        self.assertTrue(all(not k for a, k in self.rec_calls if a[0] == "foo"))  # twitch call shape unchanged
        self.assertEqual(self.chats, ["foo"])  # no IRC reader for YouTube
        sid = self.m.active[yt["login"]]
        self.assertEqual(self.m._page_url(yt["login"]), "https://www.youtube.com/@bar")
        self.assertEqual(self.m.session_view(self.m.sessions[sid])["chat_messages"], 0)


if __name__ == "__main__":
    unittest.main()

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import sources as SRC  # noqa: E402
from clipper import ytwatch as YW  # noqa: E402

UC = "UCabcdefghijklmnopqrstuv"  # UC + 22 chars
assert len(UC) == 24


def feed(*vids):
    """vids: (id, title) newest first."""
    ents = "".join(
        f"<entry><id>yt:video:{v}</id><yt:videoId>{v}</yt:videoId><title>{t}</title>"
        f"<published>2026-12-01T10:00:00+00:00</published></entry>" for v, t in vids)
    return ('<?xml version="1.0" encoding="UTF-8"?><feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" '
            f'xmlns="http://www.w3.org/2005/Atom"><title>Chan</title>{ents}</feed>')


class FakeDeps:
    def __init__(self, xml, shorts=(), status=None):
        self.xml, self.shorts, self.status = xml, set(shorts), status or {}
        self.pages = {}
        self.ytdlp_calls = 0

    def get(self, url):
        if url.startswith("https://www.youtube.com/feeds/"):
            return self.xml
        if url in self.pages:
            return self.pages[url]
        raise OSError("no network")

    def shorts_status(self, vid):
        return 200 if vid in self.shorts else 303

    def live_status(self, vid):
        return self.status.get(vid, "not_live")

    def ytdlp_channel_id(self, url):
        self.ytdlp_calls += 1
        return UC


class FeedParsing(unittest.TestCase):
    def test_parse_feed(self):
        e = YW.parse_feed(feed(("aaaaaaaaaaa", "One"), ("bbbbbbbbbbb", "Two &amp; more")))
        self.assertEqual([x["id"] for x in e], ["aaaaaaaaaaa", "bbbbbbbbbbb"])
        self.assertEqual(e[1]["title"], "Two & more")
        self.assertTrue(e[0]["published"].startswith("2026-12-01"))

    def test_bad_xml(self):
        with self.assertRaises(ValueError):
            YW.parse_feed("<html>not a feed")

    def test_new_entries_oldest_first(self):
        e = YW.parse_feed(feed(("c", "3"), ("b", "2"), ("a", "1")))
        self.assertEqual([x["id"] for x in YW.new_entries(e, ["a"])], ["b", "c"])

    def test_title_filter(self):
        self.assertTrue(YW.title_is_short("Funny moment #shorts"))
        self.assertTrue(YW.title_is_short("x #Short"))
        self.assertFalse(YW.title_is_short("Full stream VOD"))


class ChannelId(unittest.TestCase):
    def test_from_url(self):
        self.assertEqual(YW.channel_id_from_url(f"https://www.youtube.com/channel/{UC}/videos"), UC)
        self.assertEqual(YW.channel_id_from_url("https://www.youtube.com/@name"), "")

    def test_from_html(self):
        self.assertEqual(YW.channel_id_from_html(f'x{{"channelId":"{UC}","a":1}}'), UC)
        self.assertEqual(YW.channel_id_from_html(f'<meta itemprop="identifier" content="{UC}">'), UC)
        self.assertEqual(YW.channel_id_from_html("<html></html>"), "")

    def test_resolve_order(self):
        d = FakeDeps("")
        self.assertEqual(YW.resolve_channel_id(f"https://youtube.com/channel/{UC}", d), UC)
        d.pages["https://www.youtube.com/@n"] = f'..."channelId":"{UC}"...'
        self.assertEqual(YW.resolve_channel_id("https://www.youtube.com/@n", d), UC)
        self.assertEqual(d.ytdlp_calls, 0)  # page was enough
        self.assertEqual(YW.resolve_channel_id("https://www.youtube.com/@other", d), UC)  # page fails -> yt-dlp
        self.assertEqual(d.ytdlp_calls, 1)


class Poll(unittest.TestCase):
    prof = {"channel_id": UC, "channel_url": "https://www.youtube.com/@n"}

    def test_first_check_seeds_no_backfill(self):
        d = FakeDeps(feed(("c" * 11, "new"), ("b" * 11, "old")))
        st = {"seen": None}
        self.assertEqual(YW.poll(dict(self.prof), st, d=d), [])
        self.assertEqual(set(st["seen"]), {"c" * 11, "b" * 11})

    def test_new_video_queued_once(self):
        st = {"seen": ["b" * 11]}
        d = FakeDeps(feed(("c" * 11, "new"), ("b" * 11, "old")))
        self.assertEqual(YW.poll(dict(self.prof), st, d=d), ["https://www.youtube.com/watch?v=" + "c" * 11])
        self.assertEqual(YW.poll(dict(self.prof), st, d=d), [])

    def test_shorts_skipped_but_marked_seen(self):
        st = {"seen": []}
        d = FakeDeps(feed(("s" * 11, "plain"), ("t" * 11, "title #shorts"), ("n" * 11, "normal")), shorts={"s" * 11})
        self.assertEqual(YW.poll(dict(self.prof), st, d=d), ["https://www.youtube.com/watch?v=" + "n" * 11])
        self.assertEqual(set(st["seen"]), {"s" * 11, "t" * 11, "n" * 11})

    def test_live_and_upcoming_retry_later(self):
        st = {"seen": []}
        d = FakeDeps(feed(("l" * 11, "live"), ("u" * 11, "soon"), ("w" * 11, "was live")),
                     status={"l" * 11: "is_live", "u" * 11: "is_upcoming", "w" * 11: "was_live"})
        self.assertEqual(YW.poll(dict(self.prof), st, d=d), ["https://www.youtube.com/watch?v=" + "w" * 11])
        self.assertEqual(st["seen"], ["w" * 11])  # live/upcoming stay unseen
        d.status = {}
        self.assertEqual(len(YW.poll(dict(self.prof), st, d=d)), 2)

    def test_busy_source_leaves_ids_unseen(self):
        st = {"seen": []}
        d = FakeDeps(feed(("c" * 11, "new")))
        self.assertEqual(YW.poll(dict(self.prof), st, can_queue=False, d=d), [])
        self.assertEqual(st["seen"], [])

    def test_per_video_error_keeps_id_unseen(self):
        st = {"seen": []}
        d = FakeDeps(feed(("c" * 11, "new")))
        d.live_status = lambda v: (_ for _ in ()).throw(OSError("boom"))
        self.assertEqual(YW.poll(dict(self.prof), st, d=d), [])
        self.assertEqual(st["seen"], [])
        self.assertIn("boom", st["last_error"])

    def test_resolves_and_keeps_channel_id(self):
        p = {"channel_id": "", "channel_url": f"https://www.youtube.com/channel/{UC}"}
        YW.poll(p, {"seen": []}, d=FakeDeps(feed()))
        self.assertEqual(p["channel_id"], UC)

    def test_unresolvable_raises(self):
        d = FakeDeps(feed())
        d.ytdlp_channel_id = lambda u: ""
        with self.assertRaises(ValueError):
            YW.poll({"channel_id": "", "channel_url": "https://www.youtube.com/@zz"}, {"seen": []}, d=d)

    def test_seen_capped(self):
        st = {"seen": [f"{i:011d}" for i in range(300)]}
        YW.poll(dict(self.prof), st, d=FakeDeps(feed()))
        self.assertEqual(len(st["seen"]), YW.SEEN_KEEP)


class ProfileAndState(unittest.TestCase):
    def test_validate_watch_needs_channel_url(self):
        _, errs = SRC.validate_profile({"name": "A", "watch": True})
        self.assertTrue(any("Channel URL" in e for e in errs))
        c, errs = SRC.validate_profile({"name": "A", "watch": True, "channel_url": "https://youtube.com/@a"})
        self.assertEqual(errs, [])
        self.assertTrue(c["watch"])
        self.assertTrue(SRC.validate_profile({"name": "A", "channel_id": "nope"})[1])

    def test_old_profile_defaults_and_state_hidden_from_list(self):
        with tempfile.TemporaryDirectory() as d:
            SRC.save_profile(d, "a", {"name": "A", "channel_url": "", "links": []})
            p = SRC.list_profiles(d)
            self.assertEqual((p[0]["watch"], p[0]["channel_id"]), (False, ""))
            YW.save_state(d, "a", {"seen": ["x"], "last_check": 1, "last_error": ""})
            self.assertEqual(len(SRC.list_profiles(d)), 1)
            self.assertEqual(YW.load_state(d, "a")["seen"], ["x"])
            YW.reset_state(d, "a")
            self.assertIsNone(YW.load_state(d, "a")["seen"])

    def test_update_keeps_id_unless_url_changes(self):
        with tempfile.TemporaryDirectory() as d:
            p, _ = SRC.create_profile(d, {"name": "A", "channel_url": "https://youtube.com/@a"})
            SRC.save_profile(d, p["slug"], {**{k: v for k, v in p.items() if k != "slug"}, "channel_id": UC})
            body = {"name": "A", "channel_url": "https://youtube.com/@a"}
            self.assertEqual(SRC.update_profile(d, p["slug"], body)[0]["channel_id"], UC)
            body["channel_url"] = "https://youtube.com/@b"
            self.assertEqual(SRC.update_profile(d, p["slug"], body)[0]["channel_id"], "")


if __name__ == "__main__":
    unittest.main()

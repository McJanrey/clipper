import csv
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import sources as S  # noqa: E402

GOOD = {"name": "Cool Creator", "links": ["https://youtu.be/abc", "https://example.com/v.mp4"],
        "hashtags": "#gaming, funny", "min_s": 15, "max_s": 59}


class Validation(unittest.TestCase):
    def test_ok_defaults(self):
        c, e = S.validate_profile(GOOD)
        self.assertEqual(e, [])
        self.assertEqual((c["min_s"], c["max_s"], c["min_score"]), (15, 59, 72))
        self.assertEqual(c["hashtags"], ["gaming", "funny"])

    def test_bad_urls_rejected(self):
        for bad in ("javascript:alert(1)", "file:///c:/x.mp4", "ftp://x/y", "http://", "https://a b.com", "C:/x.mp4"):
            _, e = S.validate_profile({**GOOD, "links": [bad]})
            self.assertTrue(e, bad)
        _, e = S.validate_profile({**GOOD, "channel_url": "ftp://x"})
        self.assertTrue(e)

    def test_limits(self):
        self.assertTrue(S.validate_profile({**GOOD, "name": ""})[1])
        self.assertTrue(S.validate_profile({**GOOD, "name": "x" * 81})[1])
        self.assertTrue(S.validate_profile({**GOOD, "max_s": 200})[1])
        self.assertTrue(S.validate_profile({**GOOD, "min_s": 40, "max_s": 20})[1])
        self.assertTrue(S.validate_profile({**GOOD, "min_score": 101})[1])
        self.assertTrue(S.validate_profile({**GOOD, "caption_style": "nope"})[1])
        self.assertTrue(S.validate_profile({**GOOD, "hashtags": ["bad tag!"]})[1])
        self.assertTrue(S.validate_profile({**GOOD, "notes": "x" * 2001})[1])

    def test_slug(self):
        self.assertEqual(S.slugify("Cool Creator!!"), "cool-creator")
        for bad in ("../x", "a/b", "", "Tracker", "tracker", "x" * 41, "-a"):
            self.assertFalse(S.valid_slug(bad), bad)


class Packaging(unittest.TestCase):
    def test_title_suffix_and_limits(self):
        self.assertEqual(S.shorts_title("Wild clutch"), "Wild clutch #Shorts")
        self.assertEqual(S.shorts_title("Already #shorts"), "Already #shorts")
        t = S.shorts_title("a" * 95)  # suffix would exceed 100
        self.assertEqual(t, "a" * 95)
        long = S.shorts_title("word " * 60)
        self.assertLessEqual(len(long), 100)
        self.assertLessEqual(len(S.shorts_title("x" * 92)), 100)
        self.assertEqual(len(S.shorts_title("x" * 92)), 100)  # 92 + 8 fits exactly
        self.assertNotIn("<", S.shorts_title("a <b> c"))
        self.assertEqual(S.shorts_title(""), "Clip #Shorts")

    def test_description(self):
        p = {**S.validate_profile(GOOD)[0], "slug": "cool"}
        d = S.shorts_description(p, "Big moment", "https://youtu.be/abc")
        self.assertIn("Big moment", d)
        self.assertIn("Clip from Cool Creator, full video: https://youtu.be/abc", d)
        self.assertIn("#gaming #funny", d)
        p["description_template"] = "x" * 2000 + "{credit}" * 10
        self.assertLessEqual(len(S.shorts_description(p, "t", "https://a.b/" + "c" * 400)), S.DESC_MAX)

    def test_template_single_pass(self):
        # a title containing "{credit}" must not be re-expanded
        self.assertEqual(S.render_template("{title}", {"title": "{credit}", "credit": "BAD"}), "{credit}")

    def test_duration_cap(self):
        clips = [{"start": 10, "end": 400}, {"start": 0, "end": 30}]
        S.cap_clips(clips, 59)
        self.assertEqual(clips[0]["end"] - clips[0]["start"], 59)
        self.assertEqual(clips[1]["end"], 30)
        c2 = S.cap_clips([{"start": 0, "end": 1000}], 5000)  # never above hard cap
        self.assertEqual(c2[0]["end"], S.SHORTS_HARD_CAP)

    def test_csv_safe(self):
        self.assertEqual(S.csv_safe("=1+1"), "'=1+1")
        self.assertEqual(S.csv_safe("ok"), "ok")


class Tracker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.p, _ = S.create_profile(self.d, GOOD)
        out = os.path.join(self.d, "job1")
        os.makedirs(out)
        for i in (1, 2, 3):
            S.package_clip(self.d, self.p, "job1", out,
                           {"file": f"0{i}_x.mp4", "title": "T", "start": 0, "end": 30, "score": 80},
                           "https://youtu.be/abc")

    def tearDown(self):
        self.tmp.cleanup()

    def test_files_and_slug_collision(self):
        self.assertEqual(self.p["slug"], "cool-creator")
        p2, _ = S.create_profile(self.d, GOOD)
        self.assertEqual(p2["slug"], "cool-creator-2")
        self.assertTrue(os.path.isfile(os.path.join(self.d, "job1", "01_x.youtube.txt")))
        with open(os.path.join(self.d, "cool-creator", "upload_sheet.csv"), newline="") as f:
            self.assertEqual(len(list(csv.DictReader(f))), 3)
        # repackaging is idempotent
        S.package_clip(self.d, self.p, "job1", os.path.join(self.d, "job1"),
                       {"file": "01_x.mp4", "title": "T2", "start": 0, "end": 30}, "https://youtu.be/abc")
        self.assertEqual(len(S.load_tracker(self.d)), 3)

    def test_math(self):
        for f, v, l, s in (("01_x.mp4", 1000, 50, 4), ("02_x.mp4", 300, 10, ""), ("03_x.mp4", "", "", "")):
            r, e = S.update_tracker_row(self.d, {
                "clip_file": "job1/" + f, "source": "cool-creator",
                "posted_url": "https://youtube.com/shorts/q" if v != "" else "",
                "posted_date": "2026-11-01" if v != "" else "", "views": v, "likes": l, "subs_gained": s})
            self.assertEqual(e, [])
        S.save_profile(self.d, "cool-creator", {**{k: v for k, v in self.p.items() if k != "slug"}, "time_spent_min": 120})
        profiles = {p["slug"]: p for p in S.list_profiles(self.d)}
        st = S.tracker_stats(S.load_tracker(self.d), profiles)
        s = st["per_source"]["cool-creator"]
        self.assertEqual((s["clips"], s["posted"], s["views"], s["likes"], s["subs"]), (3, 2, 1300, 60, 4))
        self.assertEqual(s["avg_views"], 650.0)
        self.assertEqual(s["views_per_hour"], 650.0)  # 1300 views / 2h
        self.assertEqual([r["clip_file"] for r in st["best"]], ["job1/01_x.mp4", "job1/02_x.mp4"])

    def test_no_time_no_division(self):
        st = S.tracker_stats(S.load_tracker(self.d), {"cool-creator": self.p})
        s = st["per_source"]["cool-creator"]
        self.assertIsNone(s["views_per_hour"])
        self.assertEqual(s["avg_views"], 0)

    def test_row_validation(self):
        base = {"clip_file": "job1/01_x.mp4", "source": "cool-creator"}
        for bad in ({"views": "-1"}, {"views": "abc"}, {"posted_url": "javascript:x"}, {"posted_date": "11/01/2026"}):
            self.assertTrue(S.update_tracker_row(self.d, {**base, **bad})[1], bad)
        self.assertTrue(S.update_tracker_row(self.d, {"clip_file": "nope", "source": "cool-creator"})[1])

    def test_delete(self):
        self.assertTrue(S.delete_profile(self.d, "cool-creator"))
        self.assertIsNone(S.get_profile(self.d, "cool-creator"))
        self.assertIsNone(S.get_profile(self.d, "../cool-creator"))


if __name__ == "__main__":
    unittest.main()

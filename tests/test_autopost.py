import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import autopost as AP  # noqa: E402

ON = {**AP.DEFAULTS, "enabled": True}
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)  # Tue Dec 1, 10:00 AM ET / 7:00 AM PT


def clip(n, score, pid="p"):
    return {"clip_file": f"{pid}/{n:02d}.mp4", "title": f"T{n}", "score": score, "created": 0}


class Slots(unittest.TestCase):
    def test_full_day_is_skipped_and_past_slots_dropped(self):
        now = datetime(2026, 12, 1, 10, 0)  # ET
        taken = [datetime(2026, 12, 1, 9), datetime(2026, 12, 1, 14), datetime(2026, 12, 1, 19)]
        s = AP.open_slots(now, 3, 2, taken)
        self.assertTrue(all(t.date() > now.date() for t in s))        # today already has 3
        self.assertEqual(len(s), 6)                                    # 2 more days x 3
        self.assertEqual(len({t.hour for t in s}), 6)                  # hours rotate day to day

    def test_partial_day_fills_only_the_gap(self):
        now = datetime(2026, 12, 1, 6, 0)
        day = AP.slots_for(now.date(), 3)
        s = AP.open_slots(now, 3, 0, [datetime(2026, 12, 1, day[0])])
        self.assertEqual([t.hour for t in s], list(day[1:]))


class Plan(unittest.TestCase):
    def test_off_does_nothing(self):
        self.assertEqual(AP.plan(AP.DEFAULTS, NOW, [], [clip(1, 95)]), [])

    def test_best_unposted_clips_above_min_score(self):
        items = [{"clip_file": "p/01.mp4", "publish_at": "2026-11-30T23:00:00Z", "created": "2026-11-30T20:00:00Z"}]
        got = AP.plan(ON, NOW, items, [clip(1, 99), clip(2, 70), clip(3, 85), clip(4, 92)])
        self.assertEqual([c["clip_file"] for c, _ in got][:2], ["p/04.mp4", "p/03.mp4"])  # 01 posted, 02 too low
        self.assertEqual(len(got), 2)

    def test_daily_quota_caps_uploads(self):
        made_today = [{"clip_file": f"x/{i}", "publish_at": "2026-12-05T14:00:00Z", "created": "2026-12-01T14:30:00Z"}
                      for i in range(AP.DAILY_UPLOADS - 1)]  # created after midnight PT
        got = AP.plan(ON, NOW, made_today, [clip(n, 90) for n in range(10)])
        self.assertEqual(len(got), 1)

    def test_yesterdays_uploads_do_not_count(self):
        old = [{"clip_file": f"x/{i}", "publish_at": "2026-11-29T14:00:00Z", "created": "2026-12-01T06:00:00Z"}
               for i in range(6)]  # 06:00 UTC Dec 1 = Nov 30 10 PM PT: yesterday's quota
        self.assertEqual(AP.uploads_today(old, NOW), 0)


class Settings(unittest.TestCase):
    def test_round_trip_and_clamp(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(AP.load(d)["enabled"])
            AP.save(d, AP.clean({"enabled": 1, "per_day": 9, "min_score": -5}, AP.load(d)))
            st = AP.load(d)
            self.assertEqual((st["enabled"], st["per_day"], st["min_score"]), (True, 3, 0))
            from clipper import sources as SRC
            self.assertEqual(SRC.list_profiles(d), [])  # autopost.json is not a source profile



class Families(unittest.TestCase):
    def test_newest_version_only_and_posted_family_skipped(self):
        v1 = {**clip(2, 95), "family": "p/02", "version": 1}
        v3 = {**clip(41, 95), "family": "p/02", "version": 3}
        other = {**clip(5, 90), "family": "p/05"}
        posted = {**clip(6, 99), "family": "p/06"}
        posted_v2 = {**clip(43, 99), "family": "p/06", "version": 2}
        got = [c["clip_file"] for c in AP.pick([v1, v3, other, posted, posted_v2], {"p/06.mp4"}, 80)]
        self.assertEqual(got, ["p/41.mp4", "p/05.mp4"])

    def test_source_key_matches_url_and_local_copy(self):
        self.assertEqual(AP.source_key("https://www.youtube.com/watch?v=uiNXWLiX8aM"),
                         AP.source_key("C:/Users/x/Videos/Clipper/_src/uiNXWLiX8aM.mp4"))

    def test_projects_before_since_are_ignored(self):
        old, new = {**clip(1, 99), "created": 100}, {**clip(2, 85), "created": 500}
        self.assertEqual([c["clip_file"] for c in AP.pick([old, new], set(), 80, since=200)], ["p/02.mp4"])

    def test_family_key_joins_rerenders_of_rerenders(self):
        names = ["02_score95_her-parents-pay", "33_score95_her-parents-pay_v2",
                 "67_score95_her-parents-pay_v3.mp4", "51_score94_her-parents-pay_v4"]
        self.assertEqual({AP.family_key(n) for n in names}, {"her-parents-pay"})
        self.assertNotEqual(AP.family_key("03_score94_no-work"), AP.family_key("02_score95_her-parents-pay"))
        self.assertEqual(AP.family_key("odd name.mp4"), "odd name.mp4")


if __name__ == "__main__":
    unittest.main()


class LearnWeights(unittest.TestCase):
    def test_weights_from_views(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 10, tzinfo=timezone.utc)
        old, new = "2026-12-01T00:00:00Z", "2026-12-09T20:00:00Z"
        shorts = ([{"id": f"a{i}", "views": 6000, "at": old} for i in range(3)]
                  + [{"id": f"b{i}", "views": 600, "at": old} for i in range(3)]
                  + [{"id": "c0", "views": 0, "at": new}])
        creator_of = {**{f"a{i}": "Caleb" for i in range(3)}, **{f"b{i}": "jason" for i in range(3)}, "c0": "caleb"}
        w = AP.learn_weights(shorts, creator_of, now)
        self.assertEqual(w, {"caleb": 1.5, "jason": 0.5})  # fresh Short ignored, clamped both ends

    def test_weight_reorders_pick(self):
        a = {"clip_file": "p/a.mp4", "score": 92, "uploader": "jason"}
        b = {"clip_file": "q/b.mp4", "score": 90, "uploader": "caleb"}
        self.assertEqual([c["clip_file"] for c in AP.pick([a, b], set(), 80)], ["p/a.mp4", "q/b.mp4"])
        got = AP.pick([a, b], set(), 80, weights={"jason": 0.5, "caleb": 1.5})
        self.assertEqual([c["clip_file"] for c in got], ["q/b.mp4", "p/a.mp4"])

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


class StorylinePreference(unittest.TestCase):
    def test_storyline_beats_plain_sibling_even_over_a_newer_edit(self):
        plain = {"clip_file": "p/05_a.mp4", "score": 90, "family": "p/a", "version": 3}
        story = {"clip_file": "p/09_b.mp4", "score": 90, "family": "p/a", "version": 1, "storyline": True}
        other = {"clip_file": "p/06_c.mp4", "score": 80, "family": "p/c"}
        got = AP.pick([plain, story, other], set(), 70)
        self.assertEqual([c["clip_file"] for c in got], ["p/09_b.mp4", "p/06_c.mp4"])

    def test_posted_plain_blocks_its_storyline(self):
        plain = {"clip_file": "p/05_a.mp4", "score": 90, "family": "p/a"}
        story = {"clip_file": "p/09_b.mp4", "score": 90, "family": "p/a", "storyline": True}
        self.assertEqual(AP.pick([plain, story], {"p/05_a.mp4"}, 70), [])


class FastSlot(unittest.TestCase):
    NOWE = datetime(2026, 12, 1, 10, 0)  # ET, same instant as NOW

    def live(self, n, session, age_h=1, score=90):
        return {**clip(n, score), "session": session, "live_at": NOW.timestamp() - age_h * 3600}

    def test_next_whole_hour_after_lead_ignores_rotation(self):
        self.assertEqual(AP.fast_slot(self.NOWE, 3, []), datetime(2026, 12, 1, 11))
        self.assertEqual(AP.fast_slot(datetime(2026, 12, 1, 10, 31), 3, []), datetime(2026, 12, 1, 12))
        self.assertEqual(AP.fast_slot(datetime(2026, 12, 1, 10, 30), 3, []), datetime(2026, 12, 1, 11))

    def test_outside_window_goes_to_next_11(self):
        self.assertEqual(AP.fast_slot(datetime(2026, 12, 1, 23, 10), 3, []), datetime(2026, 12, 2, 11))
        self.assertEqual(AP.fast_slot(datetime(2026, 12, 1, 3, 0), 3, []), datetime(2026, 12, 1, 11))
        self.assertEqual(AP.fast_slot(datetime(2026, 12, 1, 22, 15), 3, []), datetime(2026, 12, 1, 23))

    def test_respects_gap_and_per_day_cap(self):
        self.assertEqual(AP.fast_slot(self.NOWE, 3, [datetime(2026, 12, 1, 11)]), datetime(2026, 12, 1, 13))
        full = [datetime(2026, 12, 1, h) for h in (9, 14, 20)]
        self.assertEqual(AP.fast_slot(self.NOWE, 3, full), datetime(2026, 12, 2, 11))

    def test_plan_fast_first_one_per_session(self):
        c1, c2, c3 = self.live(1, "s1", score=88), self.live(2, "s1", score=95), self.live(3, "s2", score=85)
        got = AP.plan(ON, NOW, [], [c1, c2, c3, clip(4, 99)])
        fast = [(c["clip_file"], t) for c, t in got if c.get("fast")]
        self.assertEqual([f for f, _ in fast], ["p/02.mp4", "p/03.mp4"])  # best of s1, then s2
        self.assertEqual(fast[0][1], datetime(2026, 12, 1, 11))
        self.assertEqual(fast[1][1], datetime(2026, 12, 1, 13))          # 12:00 is inside GAP of 11:00
        self.assertEqual(got[0][0]["clip_file"], "p/02.mp4")
        self.assertEqual(len({c["clip_file"] for c, _ in got}), len(got))
        self.assertTrue(all(t.date() > self.NOWE.date() or t.hour in (11, 13) or not c.get("fast") for c, t in got))

    def test_per_day_cap_counts_fast_posts(self):
        got = AP.plan({**ON, "per_day": 1}, NOW, [], [self.live(1, "s1"), clip(2, 80)])
        today = [t for _, t in got if t.date() == self.NOWE.date()]
        self.assertEqual(len(today), 1)

    def test_stale_or_used_session_is_not_fast(self):
        stale = self.live(1, "s1", age_h=4)
        self.assertFalse(any(c.get("fast") for c, _ in AP.plan(ON, NOW, [], [stale])))
        fresh = self.live(2, "s2")
        self.assertFalse(any(c.get("fast") for c, _ in AP.plan({**ON, "fast_sessions": ["s2"]}, NOW, [], [fresh])))
        self.assertTrue(any(c.get("fast") for c, _ in AP.plan(ON, NOW, [], [fresh])))


def _shorts(n, hour_views, now=NOW):
    """n Shorts 3+ days old; publish hour (UTC) i % len(hour_views) gets that many views."""
    out = []
    for i in range(n):
        h = i % len(hour_views)
        at = (now.replace(hour=h, minute=0, second=0) - __import__("datetime").timedelta(days=3 + i // 24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        out.append({"id": f"v{i}", "title": f"T{i}", "views": hour_views[h], "at": at})
    return out


class DuplicateCheck(unittest.TestCase):
    def test_keywords_longest_and_unique(self):
        w = AP.dup_keywords("he said that really terrible terrible decision about nothing, absolutely", 3)
        self.assertEqual(w, ["absolutely", "terrible", "decision"])

    def test_verdict_needs_three_other_channels_with_creator_and_two_words(self):
        mk = lambda ch, t: {"channel": ch, "title": t, "description": ""}  # noqa: E731
        res = [mk("A", "Caleb Hammer terrible decision"), mk("B", "caleb hammer terrible decision clip"),
               mk("Me", "Caleb Hammer terrible decision"), mk("C", "terrible decision, no creator"),
               mk("D", "Caleb Hammer terrible only")]
        got = AP.dup_verdict(res, "Caleb Hammer", ["terrible", "decision"], "Me")
        self.assertEqual(got, {"hits": 2, "verdict": "ok"})
        res.append(mk("E", "Caleb Hammer terrible decision again"))
        self.assertEqual(AP.dup_verdict(res, "Caleb Hammer", ["terrible", "decision"], "Me")["verdict"], "duplicate")

    def test_daily_search_cap_resets_each_quota_day(self):
        st = {}
        for _ in range(AP.DUP_CAP):
            self.assertGreater(AP.dup_left(st, NOW), 0)
            AP.dup_spend(st, NOW)
        self.assertEqual(AP.dup_left(st, NOW), 0)
        self.assertEqual(AP.dup_left(st, NOW.replace(day=3)), AP.DUP_CAP)


class Learning(unittest.TestCase):
    def test_hour_weights_need_60_shorts(self):
        self.assertEqual(AP.learn_hour_weights(_shorts(59, [100] * 24), NOW), {})

    def test_hour_weights_buckets_by_et_hour(self):
        # UTC 16-18 = ET 11-13 (EST, Dec) gets 300 views, everything else 100
        views = [300 if 16 <= h <= 18 else 100 for h in range(24)]
        w = AP.learn_hour_weights(_shorts(72, views), NOW)
        self.assertGreater(w["11-13"], 1.5)
        self.assertLess(w["other"], 1.0)

    def test_better_bucket_gets_first_slot_and_default_unchanged(self):
        day = datetime(2026, 12, 2).date()
        base = AP.slots_for(day, 3)
        self.assertEqual(AP.slots_for(day, 3, {}), base)
        hw = {AP.hour_bucket(base[-1]): 2.0}
        self.assertEqual(AP.slots_for(day, 3, hw)[0], base[-1])
        self.assertEqual(AP.slots_for(day, 3, {"other": 1.0}), base)  # equal weights keep the rotation

    def test_title_examples_top_and_bottom(self):
        s = _shorts(12, [i * 10 for i in range(24)])
        ex = AP.title_examples(s, NOW)
        self.assertEqual(len(ex["good"]), 5)
        self.assertEqual(ex["good"][0], "T11")
        self.assertEqual(ex["bad"][-1], "T0")
        self.assertEqual(AP.title_examples(s[:9], NOW), {})


class Reviews(unittest.TestCase):
    def test_due_after_48h_only_and_verdict_vs_median(self):
        shorts = [{"id": "a", "title": "A", "views": 500, "at": "2026-11-20T10:00:00Z"},
                  {"id": "b", "title": "B", "views": 10, "at": "2026-11-20T10:00:00Z"},
                  {"id": "c", "title": "C", "views": 50, "at": "2026-11-20T10:00:00Z"},
                  {"id": "new", "title": "N", "views": 1, "at": "2026-12-01T10:00:00Z"}]
        items = [{"clip_file": f"p/{k}.mp4", "video_id": k, "publish_at": "2026-11-20T10:00:00Z"} for k in ("a", "b", "c")]
        items.append({"clip_file": "p/new.mp4", "video_id": "new", "publish_at": "2026-12-01T10:00:00Z"})
        items.append({"clip_file": "p/s.mp4", "video_id": "a", "publish_at": "2026-12-20T10:00:00Z"})  # still scheduled
        due, med = AP.review_due(items, shorts, {"c"}, NOW)
        self.assertEqual([s["id"] for _, s in due], ["a", "b"])
        self.assertEqual(med, 50)
        rows = AP.build_reviews(due, med, {"a": 60.5}, {"a": 3}, {"a": "Caleb"}, {"p/a.mp4": {"score": 91, "storyline": False}}, NOW)
        self.assertEqual([(r["verdict"], r["creator"], r["avg_view_pct"], r.get("score")) for r in rows],
                         [("worked", "Caleb", 60.5, 91), ("flopped", "", None, None)])

    def test_file_round_trip_is_append_only(self):
        with tempfile.TemporaryDirectory() as d:
            AP.append_reviews(d, [{"video_id": "a"}])
            AP.append_reviews(d, [{"video_id": "b"}, {"video_id": "c"}])
            self.assertEqual([r["video_id"] for r in AP.load_reviews(d, 2)], ["b", "c"])


class BoostExploreSeries(unittest.TestCase):
    def test_boost_multiplies_learned_weight(self):
        w = AP.effective_weights({"weights": {"caleb hammer": 1.13, "caseoh_": 0.77}, "boost": {"caleb hammer": 1.3}})
        self.assertEqual(w, {"caleb hammer": 1.469, "caseoh_": 0.77})

    def test_explore_moves_untested_creator_first_once_a_day(self):
        a = {**clip(1, 95), "uploader": "Caleb Hammer"}
        b = {**clip(2, 90), "uploader": "New Guy"}
        out = AP.explore_first([a, b], {"caleb hammer": 1.1}, None, "2026-12-01")
        self.assertEqual([c["clip_file"] for c in out], ["p/02.mp4", "p/01.mp4"])
        self.assertTrue(out[0]["explore"])
        self.assertEqual(AP.explore_first([a, b], {"caleb hammer": 1.1}, "2026-12-01", "2026-12-01"), [a, b])

    def test_series_title(self):
        self.assertEqual(AP.series_title("She Refuses #Shorts", "Financial Audit"), "She Refuses | Financial Audit #Shorts")
        self.assertEqual(AP.series_title("Financial Audit Chaos #Shorts", "Financial Audit"), "Financial Audit Chaos #Shorts")
        long = "x" * 90 + " #Shorts"
        self.assertEqual(AP.series_title(long, "Financial Audit"), long)

    def test_plan_applies_series_and_explore(self):
        st = {**ON, "min_score": 0, "weights": {"caleb hammer": 1.1}, "series": {"caleb hammer": "Financial Audit"}}
        cs = [{**clip(1, 95), "uploader": "Caleb Hammer", "title": "A #Shorts"},
              {**clip(2, 80), "uploader": "New Guy", "title": "B #Shorts"}]
        todo = AP.plan(st, NOW, [], cs)
        self.assertTrue(todo[0][0]["explore"])
        self.assertEqual(todo[1][0]["title"], "A | Financial Audit #Shorts")


class DescriptionTest(unittest.TestCase):
    def test_varied_per_clip_and_stable(self):
        said = "I make forty thousand a year and I spent six grand on concerts. Is that bad?"
        a = AP.description("caleb hammer", said, "p1/01.mp4")
        self.assertEqual(a, AP.description("caleb hammer", said, "p1/01.mp4"))
        self.assertTrue(a.startswith('"I make forty thousand a year and I spent six grand on concerts."'))
        self.assertIn("caleb hammer", a)
        self.assertGreater(len({AP.description("caleb hammer", "", f"p/{i}.mp4") for i in range(20)}), 4)

    def test_no_speech_no_uploader(self):
        self.assertEqual(AP.description("", "", "x"), "Full video on the creator's channel.\n\n" + AP._TAGS[(ord("x") // 7) % len(AP._TAGS)])

    def test_creator_tags_appended_once(self):
        d = AP.description("Caleb Hammer", "", "p/1.mp4", ["financialaudit", "financial", "audit", "#Shorts"])
        last = d.split("\n\n")[-1].split()
        self.assertEqual(last[-3:], ["#financialaudit", "#financial", "#audit"])
        self.assertEqual(sum(t.lower() == "#shorts" for t in last), 1)

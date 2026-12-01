import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import scoring, cuts, layout  # noqa: E402


def W(s, e, w):
    return {"start": s, "end": e, "word": w}


class Scoring(unittest.TestCase):
    def test_full(self):
        r = scoring.parse_scores({"score": 80, "hook": 90, "flow": "70", "value": 60.4, "trend": 50, "why": "  good  hook "})
        self.assertEqual((r["score"], r["hook"], r["flow"], r["value"], r["trend"]), (80, 90, 70, 60, 50))
        self.assertEqual(r["score_reason"], "good hook")
        self.assertFalse(r["scores_estimated"])

    def test_clamp_and_garbage(self):
        r = scoring.parse_scores({"score": 250, "hook": -5, "flow": "abc", "value": None, "trend": True})
        self.assertEqual((r["score"], r["hook"]), (100, 0))
        self.assertEqual(r["flow"], 100)  # fell back to overall
        self.assertTrue(r["scores_estimated"])

    def test_missing_overall_uses_weights(self):
        r = scoring.parse_scores({"hook": 100, "flow": 0, "value": 0, "trend": 0})
        self.assertEqual(r["score"], 35)
        self.assertEqual(scoring.parse_scores({})["score"], 50)

    def test_flat(self):
        r = scoring.flat_scores(70, "x")
        self.assertEqual({r[k] for k in scoring.SUBS}, {70})


class Cuts(unittest.TestCase):
    words = [W(10.0, 10.4, "Hello"), W(10.5, 10.8, "um"), W(12.5, 12.9, "world"), W(13.0, 13.3, "uh,"), W(13.4, 13.8, "ok")]

    def test_merge(self):
        self.assertEqual(cuts.merge_ranges([(3, 4), (1, 2), (1.5, 2.5), (4, 5), (6, 6)]), [(1, 2.5), (3, 5)])

    def test_silence(self):
        c = cuts.silence_cuts(self.words, 10.0, 14.0, min_gap_ms=600, pad_ms=100)
        self.assertEqual(len(c), 1)
        self.assertAlmostEqual(c[0][0], 10.9)
        self.assertAlmostEqual(c[0][1], 12.4)

    def test_silence_off_below_threshold(self):
        self.assertEqual(cuts.silence_cuts(self.words, 10.0, 13.8, min_gap_ms=3000), [])

    def test_leading_silence(self):
        c = cuts.silence_cuts([W(5.0, 5.5, "hi")], 0.0, 5.5, 600, 100)
        self.assertEqual(len(c), 1)
        self.assertAlmostEqual(c[0][0], 0.1)
        self.assertAlmostEqual(c[0][1], 4.9)

    def test_fillers(self):
        c = cuts.filler_cuts(self.words, 10.0, 14.0)
        self.assertEqual(c, [(10.5, 10.8), (13.0, 13.3)])
        self.assertEqual(cuts.filler_cuts(self.words, 11.0, 12.0), [])

    def test_keep_and_remap(self):
        keep = cuts.keep_ranges(10.0, 14.0, [(10.5, 10.8), (11.0, 12.0)])
        self.assertEqual(keep, [(10.0, 10.5), (10.8, 11.0), (12.0, 14.0)])
        self.assertAlmostEqual(cuts.total(keep), 2.7)
        self.assertAlmostEqual(cuts.remap_time(10.9, keep), 0.5 + 0.1)
        self.assertAlmostEqual(cuts.remap_time(12.5, keep), 0.7 + 0.5)
        self.assertAlmostEqual(cuts.remap_time(11.5, keep), 0.7)  # inside a cut snaps

    def test_keep_drops_slivers_and_clamps(self):
        keep = cuts.keep_ranges(0, 5, [(-3, 0.1), (4.9, 9)])
        self.assertEqual(keep, [(0.1, 4.9)])
        self.assertEqual(cuts.keep_ranges(0, 5, [(0, 5)]), [])

    def test_remap_words_drops_cut(self):
        keep = cuts.keep_ranges(10.0, 14.0, [(10.5, 10.8)])
        rw = cuts.remap_words(self.words, keep)
        self.assertNotIn("um", [w["word"] for w in rw])
        self.assertAlmostEqual(rw[0]["start"], 0.0)
        self.assertAlmostEqual(rw[1]["start"], 12.5 - 10.0 - 0.3)

    def test_build_cuts_and_idx(self):
        c = cuts.build_cuts(self.words, 10.0, 14.0, silence_ms=600, fillers=True)
        self.assertTrue(any(a <= 10.5 and b >= 10.8 for a, b in c))
        self.assertEqual(cuts.build_cuts(self.words, 10, 14), [])
        self.assertEqual(cuts.words_to_cuts(self.words, [1, 99, -1, "x"], 10, 14), [(10.5, 10.8)])


class Layout(unittest.TestCase):
    def test_crop_size(self):
        self.assertEqual(layout.crop_size(1920, 1080, "9:16"), (606, 1080))
        self.assertEqual(layout.crop_size(1920, 1080, "1:1"), (1080, 1080))
        self.assertEqual(layout.crop_size(1920, 1080, "16:9"), (1920, 1080))
        cw, ch = layout.crop_size(1080, 1920, "16:9")
        self.assertEqual(cw, 1080)
        self.assertLessEqual(ch, 1920)

    def test_smooth_holds_and_clamps(self):
        t = [i * 0.5 for i in range(10)]
        self.assertEqual(layout.smooth_path(t, [None] * 10, 0, 1000), [500.0] * 10)
        p = layout.smooth_path(t, [None, None, 300, 300, None, None, 300, 300, 300, 300], 0, 1000, dead=10)
        self.assertTrue(all(0 <= v <= 1000 for v in p))

    def test_smooth_no_jitter_in_deadzone(self):
        t = [i * 0.33 for i in range(30)]
        raw = [400 + (7 if i % 2 else -7) for i in range(30)]
        p = layout.smooth_path(t, raw, 0, 1000, dead=40)
        self.assertEqual(len(set(round(v, 3) for v in p)), 1)

    def test_smooth_speed_cap_and_ease(self):
        t = [i * 0.33 for i in range(20)]
        raw = [200] * 5 + [800] * 15
        p = layout.smooth_path(t, raw, 0, 1000, dead=20, vmax=300)
        steps = [abs(b - a) for a, b in zip(p, p[1:])]
        self.assertLessEqual(max(steps), 300 * 0.33 + 1e-6)
        self.assertLess(p[8], 800)
        self.assertAlmostEqual(p[-1], 800, delta=25)

    def test_median_kills_outlier(self):
        t = [i * 0.33 for i in range(9)]
        raw = [300] * 4 + [900] + [300] * 4
        p = layout.smooth_path(t, raw, 0, 1000, dead=20)
        self.assertLess(max(p), 320)

    def test_simplify_and_expr(self):
        t = [i * 0.5 for i in range(20)]
        v = [100 + 5 * i for i in range(20)]
        self.assertEqual(len(layout.simplify(t, v)), 2)
        e = layout.lerp_expr([(0, 0), (1, 10), (2, 10)])
        self.assertTrue(e.startswith("if(lt(t,"))

    def test_expr_is_balanced_and_exact(self):
        keys = [(i * 0.5, float((i * 37) % 200)) for i in range(600)]
        e = layout.lerp_expr(keys)
        depth = mx = 0
        for ch in e:
            depth += ch == "("
            depth -= ch == ")"
            mx = max(mx, depth)
        self.assertLess(mx, 40)  # a flat chain would nest ~1200 deep
        ev = lambda t: eval(e.replace("if(", "IF(").replace("lt(", "LT("), {"IF": lambda c, a, b: a if c else b, "LT": lambda a, b: a < b, "t": t})  # noqa: E731
        for t, want in ((0.0, 0.0), (0.25, 18.5), (10.0, 140.0), (299.5, keys[-1][1]), (400.0, keys[-1][1])):
            self.assertAlmostEqual(ev(t), want, places=1)
        self.assertEqual(layout.lerp_expr([(0, 5.0)]), "5.0")
        self.assertEqual(layout.lerp_expr([]), "0")

    def test_split_and_boxes(self):
        top, bot = layout.split_heights(1920, 0.4)
        self.assertEqual(top + bot, 1920)
        self.assertEqual(top % 2, 0)
        self.assertIsNone(layout.clamp_box({"x": 0, "y": 0, "w": 0.01, "h": 1}))
        self.assertIsNone(layout.clamp_box("nope"))
        b = layout.clamp_box({"x": 0.9, "y": -1, "w": 0.5, "h": 0.5})
        self.assertAlmostEqual(b["x"], 0.5)
        self.assertEqual(b["y"], 0.0)
        x, y, w, h = layout.cover_crop(0, 0, 640, 360, 1080, 768)
        self.assertAlmostEqual(w / h, 1080 / 768, delta=0.02)
        self.assertLessEqual(w, 640)
        nb = layout.cam_box_around((100, 100, 80), 1920, 1080, 1080, 768)
        self.assertGreaterEqual(nb["x"], 0)
        self.assertLessEqual(nb["x"] + nb["w"], 1.0 + 1e-9)

    def test_caption_layout_safe_areas(self):
        for asp, (w, h) in layout.ASPECTS.items():
            for pos in layout.POSITIONS:
                c = layout.caption_layout(asp, pos)
                self.assertEqual((c["w"], c["h"]), (w, h))
                self.assertGreater(c["marginl"], 0)
                if pos == "bottom":
                    self.assertGreaterEqual(c["marginv"], 0.09 * h - 1)
                    self.assertLess(c["marginv"] + 2.4 * c["fontsize"], 0.95 * h)
                if pos == "top":
                    self.assertGreaterEqual(c["marginv"], 0.16 * h - 1)
        self.assertEqual(layout.caption_layout("9:16", "bad")["alignment"], 2)
        self.assertLess(layout.caption_layout("16:9")["fontsize"], layout.caption_layout("9:16")["fontsize"])

    def test_hex(self):
        self.assertEqual(layout.hex_to_ass("#FF8000"), "&H000080FF")
        self.assertEqual(layout.hex_to_ass("zzz"), "&H00FFFFFF")


if __name__ == "__main__":
    unittest.main()

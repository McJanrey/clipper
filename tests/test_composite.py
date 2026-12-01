import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import reframe as RF  # noqa: E402
from clipper import render as R  # noqa: E402


def frame(w=640, h=360, line=None, blob=False, seed=0):
    rng = np.random.default_rng(seed)
    f = rng.integers(60, 140, (h, w)).astype(np.uint8)
    if line:
        f[:, line[0]:line[1]] = 250
    if blob:
        f[40:200, 300:330] = 250   # bright object, not full height
    return f


class Dividers(unittest.TestCase):
    def test_full_height_line_found_in_source_px(self):
        d = RF.find_dividers([frame(line=(200, 202), seed=i) for i in range(10)], 3.0)
        self.assertEqual(len(d), 1)
        self.assertAlmostEqual(d[0], 201 * 3, delta=4)

    def test_dark_line_found(self):
        fr = []
        for i in range(10):
            f = frame(seed=i)
            f[:, 300:302] = 5
            fr.append(f)
        self.assertEqual(len(RF.find_dividers(fr, 3.0)), 1)

    def test_normal_footage_has_none(self):
        self.assertEqual(RF.find_dividers([frame(blob=True, seed=i) for i in range(10)], 3.0), [])
        self.assertEqual(RF.find_dividers([frame(seed=i) for i in range(10)], 3.0), [])

    def test_line_must_persist_and_stay_off_edges(self):
        fr = [frame(line=(200, 202) if i < 3 else None, seed=i) for i in range(10)]
        self.assertEqual(RF.find_dividers(fr, 3.0), [])
        self.assertEqual(RF.find_dividers([frame(line=(4, 6), seed=i) for i in range(10)], 3.0), [])

    def test_wide_bright_panel_is_not_a_line(self):
        self.assertEqual(RF.find_dividers([frame(line=(200, 260), seed=i) for i in range(10)], 3.0), [])


class Panels(unittest.TestCase):
    def test_path_clamped_to_panel(self):
        times = [i / 8 for i in range(40)]
        subj = [(560, 400, 150, 0)] * 20 + [(1400, 400, 150, 1)] * 20   # host near the divider
        panels = RF.panels_of([600.0], 1920)
        keys = RF.build_path(times, subj, 1920, 590, panels)
        first = [x for t, x in keys if t < 2.4]
        last = [x for t, x in keys if t > 2.6]
        self.assertTrue(all(0 <= x <= panels[0][1] - 590 for x in first))
        self.assertTrue(all(panels[1][0] <= x <= 1920 - 590 for x in last))

    def test_crop_shrinks_to_narrow_panel(self):
        subj = [(300, 400, 150, 0), (1400, 500, 150, 1)]
        c = RF.composite_crop(subj, [600.0], 1920, 1080, (1080, 1920), 608, 1080)
        self.assertEqual(c["cw"], 590)
        self.assertEqual(c["cw"] % 2, 0)
        self.assertAlmostEqual(c["ch"] / c["cw"], 1920 / 1080, delta=0.01)
        self.assertLessEqual(c["y"] + c["ch"], 1080)

    def test_no_shrink_when_panels_wide_and_none_without_dividers(self):
        subj = [(300, 540, 150, 0)]
        self.assertIsNone(RF.composite_crop(subj, [], 1920, 1080, (1080, 1920), 608, 1080))
        c = RF.composite_crop(subj, [1000.0], 1920, 1080, (1080, 1920), 608, 1080)
        self.assertEqual((c["cw"], c["ch"]), (608, 1080))

    def test_unused_narrow_panel_does_not_shrink(self):
        subj = [(1400, 540, 150, 1)]
        c = RF.composite_crop(subj, [600.0], 1920, 1080, (1080, 1920), 608, 1080)
        self.assertEqual(c["cw"], 608)


class Chain(unittest.TestCase):
    def test_graph_unchanged_without_dividers(self):
        keys = [(0, 100.0), (2, 400.0)]
        a = R.video_chain("9:16", 1920, 1080, "auto", keys, None, None)
        b = R.video_chain("9:16", 1920, 1080, "auto", keys, None, None, None, None)
        self.assertEqual(a, b)
        self.assertIn("crop=606:1080:'", a[0])

    def test_composite_crop_in_graph(self):
        comp = {"cw": 590, "ch": 1048, "y": 20, "panels": []}
        st = R.video_chain("9:16", 1920, 1080, "auto", [(0, 10.0), (2, 40.0)], None, None, None, comp)
        self.assertIn("crop=590:1048:'", st[0])
        self.assertIn(":20,scale=1080:1920", st[0])





class Facecam(unittest.TestCase):
    BOX = {"x": 0.0, "y": 0.13, "w": 0.2135, "h": 0.27}

    def test_overlay_edge_found(self):
        f = np.full((270, 480), 20, np.uint8)   # dark website
        f[35:108, 0:102] = 90                    # brighter webcam box, top-left
        self.assertTrue(RF.cam_edge_on(f, self.BOX))

    def test_fullscreen_camera_has_no_edge(self):
        rng = np.random.default_rng(3)
        f = np.clip(rng.normal(80, 25, (270, 480)), 0, 255).astype(np.uint8)  # one continuous camera image
        self.assertFalse(RF.cam_edge_on(f, self.BOX))

    def test_right_side_box(self):
        f = np.full((270, 480), 20, np.uint8)
        f[35:108, 380:480] = 90
        self.assertTrue(RF.cam_edge_on(f, {"x": 0.79, "y": 0.13, "w": 0.21, "h": 0.27}))


if __name__ == "__main__":
    unittest.main()

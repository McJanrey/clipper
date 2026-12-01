import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import reframe as RF  # noqa: E402

A, B = (300, 400, 200), (1500, 400, 200)  # two people side by side, source px


def frames(pattern, fps=8):
    """pattern: per second, who talks ('a', 'b' or '-'). Returns times, frames."""
    ts, fr = [], []
    for sec, who in enumerate(pattern):
        for k in range(fps):
            ts.append(sec + k / fps)
            fr.append({0: (*A, 6.0 if who == "a" else 0.5), 1: (*B, 6.0 if who == "b" else 0.5)})
    return ts, fr


class Speaker(unittest.TestCase):
    def test_follows_who_talks_after_a_sustained_lead(self):
        ts, fr = frames("aaaabbbbaaaa")
        ids = [s[3] for s in RF.choose_speakers(ts, fr)]
        self.assertEqual(ids[8], 0)
        self.assertEqual(ids[4 * 8 - 1], 0)      # A still talking
        self.assertEqual(ids[4 * 8 + 4], 1)      # B kept talking, so the cut is backdated to when B started
        self.assertEqual(ids[6 * 8], 1)
        self.assertEqual(ids[11 * 8], 0)         # and back to A

    def test_short_interjection_does_not_switch(self):
        ts, fr = frames("aaaabaaaa")
        self.assertEqual({s[3] for s in RF.choose_speakers(ts, fr)}, {0})

    def test_single_face_and_empty_frames(self):
        out = RF.choose_speakers([0, 0.1, 0.2, 2.0], [{}, {3: (*A, 0.0)}, {}, {}])
        self.assertEqual((out[0], out[1][3], out[2][3], out[3]), (None, 3, 3, None))  # brief miss held

    def test_lost_speaker_face_holds_then_lets_go(self):
        ts, fr = frames("aaaa")
        for i in range(12, 32):  # A's face not detected from 1.5 s on, B still visible and quiet
            del fr[i][0]
        ids = [s[3] for s in RF.choose_speakers(ts, fr)]
        self.assertEqual(ids[12 + 8], 0)            # 1 s after losing A: still holding A's spot
        self.assertEqual(ids[-1], 1)                # 2.5 s gone: A has left, go to B

    def test_speaker_change_is_a_cut_not_a_pan(self):
        ts, fr = frames("aaaabbbb")
        keys = RF.build_path(ts, RF.choose_speakers(ts, fr), 1920, 608)
        jumps = [(t1 - t0, abs(v1 - v0)) for (t0, v0), (t1, v1) in zip(keys, keys[1:]) if abs(v1 - v0) > 500]
        self.assertEqual(len(jumps), 1)
        self.assertLessEqual(jumps[0][0], 0.05)  # whole move inside one frame


class CameraCuts(unittest.TestCase):
    def test_cut_drops_held_speaker_and_opens_on_the_talker(self):
        # shot 0: A alone talks. shot 1 (camera cut at 1 s): wide shot, B talks, A's old spot is empty
        ts = [i / 8 for i in range(24)]
        fr = [{0: (*A, 6.0)} for _ in range(8)] + [{1: (*B, 6.0), 2: (900, 400, 200, 0.3)} for _ in range(16)]
        out = RF.choose_speakers(ts, fr, [0] * 8 + [1] * 16)
        self.assertEqual(out[8][3], 1)           # first frame of the new shot is already on B

    def test_quiet_shot_opens_on_biggest_face(self):
        fr = [{1: (300, 400, 120, 0.0), 2: (1500, 400, 260, 0.0)}] * 8
        self.assertEqual(RF.choose_speakers([i / 8 for i in range(8)], fr)[0][3], 2)

    def test_fill_stays_inside_shot(self):
        subj = [(300, 400, 200, 0), None, None, None, (1500, 400, 200, 5), None]
        out = RF.fill_shots(subj, [0, 0, 1, 1, 2, 2], (960, 540))
        self.assertEqual(out[1][:2], (300, 400))                      # same shot: nearest face
        self.assertEqual((out[2][0], out[3][3]), (960, ("shot", 1)))  # faceless shot: centre, own id
        self.assertEqual(out[5][0], 1500)
        self.assertEqual(RF.face_found_ratio(out), 2 / 6)             # fillers are not faces

    def test_path_cuts_on_the_camera_cut_frame(self):
        ts = [i / 8 for i in range(16)]
        subj = [(300, 400, 200, 0)] * 8 + [(1500, 400, 200, 1)] * 8
        keys = RF.build_path(ts, subj, 1920, 608, cuts=[0.93])
        jump = [(t0, t1) for (t0, v0), (t1, v1) in zip(keys, keys[1:]) if abs(v1 - v0) > 500]
        self.assertEqual(len(jump), 1)
        self.assertAlmostEqual(jump[0][1], 0.93)
        self.assertLess(jump[0][1] - jump[0][0], 0.002)


class Overlay(unittest.TestCase):
    def shots(self, bar):
        import numpy as np
        y, x = np.mgrid[0:360, 0:640]
        a = ((x * 0.3 + y * 0.2) % 256).astype(np.uint8)              # two different camera shots
        b = (200 - (x * 0.1 + y * 0.5) % 180).astype(np.uint8)
        for f, off in ((a, 0), (b, 37)):                               # each with its own detail
            f[:, (off + np.arange(0, 640, 23)) % 640] = 250
        if bar:
            for f in (a, b):
                f[8:34, 20:270] = 120
                f[12:30, 40:250:12] = 250   # "text" strokes
        return a, b

    def test_bar_that_survives_a_cut_is_found(self):
        self.assertTrue(RF.overlay_across_cut(*self.shots(True)))

    def test_no_bar(self):
        self.assertFalse(RF.overlay_across_cut(*self.shots(False)))

    def test_band_in_ass(self):
        from clipper import captions as C
        ass = C.build_ass([], 0, 5, title="Hook", band=True)
        self.assertIn(r"\p1}m 0 0 l 1080 0 1080 192 0 192", ass)
        self.assertNotIn(r"\p1", C.build_ass([], 0, 5, title="Hook"))


if __name__ == "__main__":
    unittest.main()

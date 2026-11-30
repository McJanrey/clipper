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
        self.assertEqual(ids[4 * 8 + 4], 0)      # half a second into B talking: no switch yet
        self.assertEqual(ids[6 * 8], 1)          # B has kept talking: frame is on B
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


if __name__ == "__main__":
    unittest.main()

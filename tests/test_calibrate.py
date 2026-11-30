import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper.scoring import calibrate  # noqa: E402


def clip(score, sub=80):
    return {"score": score, "hook": sub, "flow": sub, "value": sub, "trend": sub}


class Calibrate(unittest.TestCase):
    def test_inflated_picks_are_spread_by_rank(self):
        cs = [clip(96 - i % 9, 80 + i % 7) for i in range(40)]  # all 88-96, like the Caleb Hammer run
        calibrate(cs)
        s = sorted((c["score"] for c in cs), reverse=True)
        self.assertEqual(s[0], 96)
        self.assertLessEqual(sum(x >= 90 for x in s), 5)          # ~10% exceptional
        self.assertTrue(12 <= sum(x >= 72 for x in s) <= 20)       # default min score keeps ~40%
        self.assertEqual(s[-1], 40)
        self.assertTrue(all(c["score"] <= c["raw_score"] for c in cs))

    def test_order_kept_and_never_raised(self):
        cs = [clip(50 + i) for i in range(10)]
        calibrate(cs)
        by_raw = sorted(cs, key=lambda c: -c["raw_score"])
        self.assertEqual([c["score"] for c in by_raw], sorted((c["score"] for c in cs), reverse=True))
        self.assertEqual(by_raw[0]["score"], 59)  # low raw stays low

    def test_small_sets_untouched(self):
        cs = [clip(95), clip(93)]
        calibrate(cs)
        self.assertEqual([c["score"] for c in cs], [95, 93])
        self.assertNotIn("raw_score", cs[0])

    def test_subscores_scaled(self):
        cs = [clip(90, 90) for _ in range(10)]
        calibrate(cs)
        low = min(cs, key=lambda c: c["score"])
        self.assertEqual(low["score"], 40)
        self.assertEqual(low["hook"], 40)


if __name__ == "__main__":
    unittest.main()

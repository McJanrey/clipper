import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import sources as S  # noqa: E402


class SourcePermission(unittest.TestCase):
    def test_validate_keeps_permission_layout_and_box(self):
        clean, errs = S.validate_profile({"name": "Caleb", "permission": True, "reframe": "split",
                                          "cam_box": {"x": 0, "y": 0.1, "w": 0.2, "h": 0.3}, "policy": "Said yes 12/1"})
        self.assertFalse(errs)
        self.assertTrue(clean["permission"])
        self.assertEqual(clean["reframe"], "split")
        self.assertEqual(clean["cam_box"]["h"], 0.3)
        bad, _ = S.validate_profile({"name": "x", "reframe": "wat", "cam_box": "nope"})
        self.assertEqual((bad["reframe"], bad["cam_box"]), ("auto", None))

    def test_old_profile_with_notes_counts_as_ticked(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "old"))
            json.dump({"name": "Old", "policy": "they said yes"}, open(S._path(d, "old"), "w"))
            p = S.get_profile(d, "old")
            self.assertTrue(p["permission"])
            self.assertEqual((p["reframe"], p["cam_box"]), ("auto", None))
            json.dump({"name": "Blank", "policy": ""}, open(S._path(d, "old"), "w"))
            self.assertFalse(S.get_profile(d, "old")["permission"])


if __name__ == "__main__":
    unittest.main()

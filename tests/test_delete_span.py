import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import projects as PRJ  # noqa: E402


class KeepSharedSpan(unittest.TestCase):
    def test_deleting_original_keeps_span_a_newer_version_uses(self):
        with tempfile.TemporaryDirectory() as d:
            span = {"file": "01_a.span.mp4", "words": "01_a.span.json", "t0": 0, "t1": 30}
            for f in ("01_a.mp4", "01_a.span.mp4", "01_a.span.json", "02_a_v2.mp4"):
                open(os.path.join(d, f), "w").close()
            clips = [{"file": "01_a.mp4", "base": "01_a", "span": span},
                     {"file": "02_a_v2.mp4", "base": "02_a_v2", "span": span, "parent": "01_a"}]
            json.dump(clips, open(os.path.join(d, "clips.json"), "w"))
            PRJ.delete_clip(d, "01_a.mp4")
            self.assertFalse(os.path.exists(os.path.join(d, "01_a.mp4")))
            self.assertTrue(os.path.exists(os.path.join(d, "01_a.span.mp4")))   # v2 still needs it
            self.assertTrue(os.path.exists(os.path.join(d, "01_a.span.json")))


if __name__ == "__main__":
    unittest.main()

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import projects as P  # noqa: E402


class Thumb(unittest.TestCase):
    def test_youtube_job_without_clips_uses_video_thumbnail(self):
        with tempfile.TemporaryDirectory() as t:
            for pid, src in (("abc12345", "https://www.youtube.com/watch?v=uiNXWLiX8aM&t=3"), ("def12345", "C:/x.mp4")):
                os.makedirs(os.path.join(t, pid))
                json.dump({"source": src, "status": "failed"}, open(os.path.join(t, pid, "meta.json"), "w"))
            self.assertEqual(P.summary(t, "abc12345")["thumbnail"], "https://i.ytimg.com/vi/uiNXWLiX8aM/hqdefault.jpg")
            self.assertEqual(P.summary(t, "def12345")["thumbnail"], "")


if __name__ == "__main__":
    unittest.main()

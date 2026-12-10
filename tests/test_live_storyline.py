"""Live session end -> storylines for the top-N clips (build function faked: no LLM, no ffmpeg)."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class LiveStorylines(unittest.TestCase):
    def setUp(self):
        from web import server
        self.server = server
        self.tmp = tempfile.TemporaryDirectory()
        self.old = server.JOBS_DIR
        server.JOBS_DIR = Path(self.tmp.name)
        d = server.JOBS_DIR / "live1"
        d.mkdir()
        sp = {"file": "s.mp4", "words": "s.json", "t0": 0, "t1": 70}
        clips = [{"file": f"0{i}_a.mp4", "title": "t", "score": sc, "span": sp}
                 for i, sc in ((1, 70), (2, 95), (3, 88), (4, 91), (5, 60))]
        (d / "clips.json").write_text(json.dumps(clips))

    def tearDown(self):
        self.server.JOBS_DIR = self.old
        self.tmp.cleanup()

    def test_top_three_by_score_and_failures_do_not_stop_the_rest(self):
        seen = []

        def build(pid, fname):
            seen.append((pid, fname))
            if fname == "04_a.mp4":
                raise RuntimeError("llm down")
            return {"file": "new_" + fname}
        done = self.server.live_storylines("live1", 3, build=build)
        self.assertEqual([f for _, f in seen], ["02_a.mp4", "04_a.mp4", "03_a.mp4"])
        self.assertEqual(done, ["new_02_a.mp4", "new_03_a.mp4"])

    def test_zero_turns_it_off_and_env_sets_default(self):
        self.assertEqual(self.server.live_storylines("live1", 0, build=lambda *a: 1 / 0), [])
        os.environ["CLIPPER_LIVE_STORYLINES"] = "1"
        try:
            seen = []
            self.server.live_storylines("live1", build=lambda p, f: seen.append(f) or {"file": f})
        finally:
            del os.environ["CLIPPER_LIVE_STORYLINES"]
        self.assertEqual(seen, ["02_a.mp4"])

    def test_error_responses_are_not_counted(self):
        from fastapi.responses import JSONResponse
        done = self.server.live_storylines("live1", 2, build=lambda p, f: JSONResponse({"error": "x"}, status_code=422))
        self.assertEqual(done, [])


if __name__ == "__main__":
    unittest.main()

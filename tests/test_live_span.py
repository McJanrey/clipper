"""Live clips keep a source span; the editor previews and re-renders from it in the clip's time base."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import projects as PRJ  # noqa: E402


class LiveSpan(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from web import server
        self.server = server
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.old = (server.JOBS_DIR, server.SETTINGS_DIR, server._render_version)
        server.JOBS_DIR, server.SETTINGS_DIR = t / "jobs", t / "cfg"
        d = server.JOBS_DIR / "live1"
        d.mkdir(parents=True)
        self.d = d
        (d / "meta.json").write_text(json.dumps({"id": "live1", "title": "T", "created": 1, "status": "running", "mode": "live"}))
        span = {"file": "01_a.span.mp4", "words": "01_a.span.json", "t0": 990.0, "t1": 1060.0}
        (d / "clips.json").write_text(json.dumps([{"file": "01_a.mp4", "base": "01_a", "title": "A", "start": 1010, "end": 1040,
                                                   "session": "s1", "chunk": "r1_0000.ts", "span": span}]))
        (d / "01_a.mp4").write_text("x")
        (d / "01_a.span.mp4").write_text("x")
        (d / "01_a.span.json").write_text(json.dumps([{"word": "hi", "start": 1011.0, "end": 1011.5}]))
        self.seen = {}
        server._render_version = lambda *a, **k: self.seen.update(source=a[3], words=a[4], clip=a[5], shift=k.get("shift")) or {"ok": True, "base": "x"}
        self.c = TestClient(server.app)

    def tearDown(self):
        self.server.JOBS_DIR, self.server.SETTINGS_DIR, self.server._render_version = self.old
        self.tmp.cleanup()

    def test_transcript_and_source_offset(self):
        tr = self.c.get("/api/clip/live1/transcript?clip=01_a.mp4").json()
        self.assertEqual((tr["duration"], tr["words"][0]["word"]), (1060.0, "hi"))
        self.assertEqual(self.c.get("/api/clip/live1/transcript").status_code, 404)
        src, off, note = self.server._clip_source(self.d, json.loads((self.d / "clips.json").read_text())[0], {})
        self.assertEqual((os.path.basename(src), off, note), ("01_a.span.mp4", 20.0, ""))

    def test_edit_renders_from_span(self):
        r = self.c.post("/api/clips/live1/01_a.mp4/edit", json={"start": 980, "end": 1100, "reframe": "center"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(self.seen["source"].endswith("01_a.span.mp4"))
        self.assertEqual(self.seen["shift"], 990.0)
        self.assertEqual((self.seen["clip"]["start"], self.seen["clip"]["end"]), (990.0, 1060.0))  # clamped to the span
        self.assertEqual(self.seen["clip"]["span"]["file"], "01_a.span.mp4")  # new version keeps its source

    def test_span_deleted_with_owner_not_with_version(self):
        e = json.loads((self.d / "clips.json").read_text())[0]
        self.assertIn("01_a.span.mp4", [os.path.basename(p) for p in PRJ.clip_files(str(self.d), e)])
        v2 = {**e, "file": "02_a_v2.mp4", "base": "02_a_v2"}
        self.assertNotIn("01_a.span.mp4", [os.path.basename(p) for p in PRJ.clip_files(str(self.d), v2)])


class RenderCounter(unittest.TestCase):
    def test_counts_each_clip_once_across_aspects(self):
        from web.server import _update_stage
        job = {"total": 0, "rendered": 0, "pct": 0, "stage": "", "events": []}
        _update_stage("[pick] 2 clips selected:", job)
        for a in ("9:16", "1:1", "16:9"):
            _update_stage(f"[render] 01_x.mp4  (30.0s, {a}, auto)", job)
        _update_stage("[render] clip 2 failed: boom", job)
        self.assertEqual((job["rendered"], job["stage"]), (2, "Rendering 2/2"))


if __name__ == "__main__":
    unittest.main()

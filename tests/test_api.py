import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402
from web import server  # noqa: E402


class Api(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.old = (server.JOBS_DIR, server.SETTINGS_DIR)
        server.JOBS_DIR, server.SETTINGS_DIR = t / "jobs", t / "cfg"
        server.JOBS_DIR.mkdir()
        self.src = t / "source.mp4"
        self.src.write_text("x")
        d = server.JOBS_DIR / "abcd1234"
        d.mkdir()
        (d / "meta.json").write_text(json.dumps({"id": "abcd1234", "title": "T", "created": 1, "status": "done"}))
        for n in ("01_a.mp4", "01_a.jpg", "01_a.srt"):
            (d / n).write_text("x")
        (d / "clips.json").write_text(json.dumps([{"file": "01_a.mp4", "base": "01_a", "title": "A", "score": 80,
                                                   "hook": 90, "flow": 70, "value": 60, "trend": 50}]))
        (d / "source.txt").write_text(str(self.src))
        self.c = TestClient(server.app)

    def tearDown(self):
        server.JOBS_DIR, server.SETTINGS_DIR = self.old
        self.tmp.cleanup()

    def test_project_crud_guards(self):
        r = self.c.get("/api/projects").json()
        self.assertEqual([p["id"] for p in r], ["abcd1234"])
        self.assertEqual(r[0]["clip_count"], 1)
        self.assertEqual(self.c.put("/api/projects/abcd1234", json={"title": "Renamed"}).json()["title"], "Renamed")
        self.assertEqual(self.c.put("/api/projects/abcd1234", json={"title": " "}).status_code, 400)
        self.assertEqual(self.c.delete("/api/projects/abcd1234").status_code, 400)
        self.assertEqual(self.c.delete("/api/projects/abcd1234?confirm=false").status_code, 400)
        self.assertEqual(self.c.delete("/api/projects/abcd1234?confirm=maybe").status_code, 422)
        self.assertTrue((server.JOBS_DIR / "abcd1234").exists())
        self.assertEqual(self.c.delete("/api/projects/..%2F..?confirm=true").status_code, 404)
        self.assertEqual(self.c.delete("/api/projects/abcd1234?confirm=true").status_code, 200)
        self.assertFalse((server.JOBS_DIR / "abcd1234").exists())
        self.assertTrue(self.src.exists())  # source video is never touched

    def test_clip_detail_score_and_delete(self):
        d = self.c.get("/api/clips/abcd1234/01_a.mp4").json()
        self.assertEqual((d["hook"], d["flow"], d["value"], d["trend"]), (90, 70, 60, 50))
        self.assertEqual(d["poster"], "01_a.jpg")
        self.assertEqual(self.c.get("/api/clips/abcd1234/nope.mp4").status_code, 404)
        self.assertEqual(self.c.get("/api/clips/abcd1234/01_a.mp4/export").json()["srt"], "/clips/abcd1234/01_a.srt")
        self.assertTrue((server.JOBS_DIR / "abcd1234" / "01_a.youtube.txt").exists())
        self.assertEqual(self.c.delete("/api/clips/abcd1234/01_a.mp4").status_code, 200)
        self.assertEqual(sorted(os.listdir(server.JOBS_DIR / "abcd1234")), ["clips.json", "meta.json", "source.txt"])

    def test_zip(self):
        r = self.c.get("/api/projects/abcd1234/export.zip")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"], "application/zip")
        self.assertEqual(self.c.get("/api/projects/nope/export.zip").status_code, 404)

    def test_edit_requires_editor_files(self):
        (server.JOBS_DIR / "abcd1234" / "source.txt").unlink()
        r = self.c.post("/api/clips/abcd1234/01_a.mp4/edit", json={})
        self.assertEqual(r.status_code, 400)
        r = self.c.post("/api/clips/zzz/01_a.mp4/edit", json={})
        self.assertEqual(r.status_code, 404)

    def test_settings_and_options(self):
        o = self.c.get("/api/options").json()
        self.assertGreaterEqual(len(o["caption_templates"]), 8)
        self.assertEqual(set(o["aspects"]), {"9:16", "1:1", "16:9"})
        s = self.c.put("/api/settings", json={"brand": {"font": "Impact", "logo_opacity": 0.5},
                                              "defaults": {"aspects": ["9:16", "1:1"]}}).json()
        self.assertEqual(s["brand"]["font"], "Impact")
        self.assertEqual(self.c.get("/api/settings").json()["defaults"]["aspects"], ["9:16", "1:1"])
        self.assertEqual(self.c.put("/api/settings", json={"brand": {"primary": "nope"}}).status_code, 400)

    def test_brand_logo_served_from_settings_dir_only(self):
        self.assertEqual(self.c.get("/api/brand/logo").status_code, 404)
        png = Path(self.tmp.name) / "mylogo.png"
        png.write_bytes(b"PNG")
        s = self.c.put("/api/settings", json={"brand": {"logo": str(png)}}).json()
        self.assertEqual(s["brand"]["logo"], "brand_logo.png")  # copied, not referenced
        r = self.c.get("/api/brand/logo")
        self.assertEqual((r.status_code, r.content[:4]), (200, b"PNG"))
        server.BRAND.save(str(server.SETTINGS_DIR), {"brand": {"logo": "../source.mp4"}})  # a path outside is rejected
        self.assertNotEqual(self.c.get("/api/brand/logo").content[:1], b"x")

    def test_clean_opts_clamps(self):
        d = server.BRAND.DEFAULTS["defaults"]
        o = server._clean_opts(["x"], "zoom", {"x": 5}, None, {"size": 99, "primary": "bad", "position": "top",
                                                              "max_words": 99, "font": "a,b"}, 99999, None, d)
        self.assertEqual(o["aspects"], ["9:16"])
        self.assertEqual(o["reframe"], "auto")
        self.assertIsNone(o["cam_box"])
        self.assertEqual(o["style"], {"position": "top", "size": 2.0, "max_words": 12})
        self.assertEqual(o["silence_ms"], 5000)

    def test_path_traversal_file(self):
        self.assertEqual(self.c.get("/clips/abcd1234/..%2F..%2Fsource.mp4").status_code, 404)


if __name__ == "__main__":
    unittest.main()

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import layout as L  # noqa: E402
from clipper import render as R  # noqa: E402


def ev(expr, t):
    """Evaluate a subset of ffmpeg expression syntax (if/lt/max/min/cos/PI/trunc/st/ld) in Python."""
    mem = {}
    def st(i, v): mem[int(i)] = v; return v
    env = {"_if": lambda c, a, b: a if c else b, "lt": lambda a, b: 1.0 if a < b else 0.0, "max": max, "min": min,
           "cos": math.cos, "PI": math.pi, "trunc": math.trunc, "st": st, "ld": lambda i: mem[int(i)], "t": t}
    expr = expr.replace("if(", "_if(")
    return [eval(p, {"__builtins__": {}}, env) for p in _split(expr)][-1]


def _split(expr):
    out, depth, cur = [], 0, ""
    for ch in expr:
        depth += ch == "("
        depth -= ch == ")"
        if ch == ";" and depth == 0:
            out.append(cur); cur = ""
        else:
            cur += ch
    return out + [cur]


class CropPath(unittest.TestCase):
    def test_clean(self):
        pts = [{"t": 5, "x": 2, "y": -1, "zoom": 9}, {"t": 1, "x": .5, "y": .5, "zoom": .2}, {"t": "bad"}, "x", {"t": float("nan"), "x": 0, "y": 0, "zoom": 1}]
        out = L.clean_crop_path(pts, dur=3)
        self.assertEqual(out, [{"t": 1.0, "x": .5, "y": .5, "zoom": 1.0}, {"t": 3.0, "x": 1.0, "y": 0.0, "zoom": 2.0}])
        self.assertIsNone(L.clean_crop_path([]))
        self.assertIsNone(L.clean_crop_path("nope"))
        many = [{"t": i, "x": .5, "y": .5, "zoom": 1} for i in range(80)]
        self.assertEqual(len(L.clean_crop_path(many)), 50)

    def test_expr_values(self):
        keys = [(0, 0.2), (2, 0.8), (4, 0.4)]
        e = L.eased_expr(keys)
        self.assertAlmostEqual(ev(e, 0), 0.2, 4)
        self.assertAlmostEqual(ev(e, 1), 0.5, 4)  # midpoint of an ease-in-out is the average
        self.assertAlmostEqual(ev(e, 2), 0.8, 4)
        self.assertAlmostEqual(ev(e, 4), 0.4, 4)
        self.assertAlmostEqual(ev(e, 99), 0.4, 4)
        self.assertAlmostEqual(ev(L.eased_expr([(1, 0.3), (2, 0.9)]), 0), 0.3, 4)  # hold before first
        self.assertEqual(L.eased_expr([(3, 0.25)]), "0.25000")

    def test_static_and_dynamic_filter(self):
        one = [{"t": 0, "x": .5, "y": .5, "zoom": 1.0}]
        self.assertTrue(L.manual_crop(1920, 1080, "9:16", one).startswith("crop=606:1080:656:0,"))
        two = [{"t": 0, "x": .2, "y": .5, "zoom": 1.0}, {"t": 2, "x": .8, "y": .5, "zoom": 1.0}]
        f = L.manual_crop(1920, 1080, "9:16", two)
        x = f.split("crop=606:1080:'")[1].split("':'")[0]
        self.assertAlmostEqual(ev(x, 0), 0.2 * 1920 - 303, 1)
        self.assertAlmostEqual(ev(x, 2), 0.8 * 1920 - 303, 1)
        zoomed = [dict(two[0], zoom=1.0), dict(two[1], zoom=2.0)]
        self.assertIn("eval=frame", L.manual_crop(1920, 1080, "9:16", zoomed))
        self.assertIn("[0:v]crop=", R.video_chain("9:16", 1920, 1080, "manual", None, None, None, one)[0])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not on PATH")
class RenderManual(unittest.TestCase):
    def test_real_render_sizes(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "s.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30:duration=3",
                            "-pix_fmt", "yuv420p", src], check=True)
            for path in ([{"t": 0, "x": .5, "y": .5, "zoom": 1.3}],
                         [{"t": 0, "x": .2, "y": .4, "zoom": 1.0}, {"t": 1.5, "x": .8, "y": .6, "zoom": 2.0}, {"t": 2.5, "x": .5, "y": .5, "zoom": 1.2}]):
                for aspect in ("9:16", "1:1", "16:9"):
                    st = R.video_chain(aspect, 1280, 720, "manual", None, None, None, path)
                    out = os.path.join(d, "o.mp4")
                    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-filter_complex", ";".join(st), "-map", "[v0]", out],
                                       capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, r.stderr[-400:])
                    ow, oh = L.ASPECTS[aspect]
                    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height,duration", "-of", "json", out],
                                       capture_output=True, text=True).stdout
                    s = json.loads(p)["streams"][0]
                    self.assertEqual((s["width"], s["height"]), (ow, oh))
                    self.assertAlmostEqual(float(s["duration"]), 3.0, delta=0.1)


class ServerPayload(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from web import server
        self.server = server
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.old = (server.JOBS_DIR, server.SETTINGS_DIR, server._render_version)
        server.JOBS_DIR, server.SETTINGS_DIR = t / "jobs", t / "cfg"
        server.JOBS_DIR.mkdir()
        (t / "src.mp4").write_text("x")
        d = server.JOBS_DIR / "job1"
        d.mkdir()
        (d / "meta.json").write_text(json.dumps({"id": "job1", "title": "T", "created": 1, "status": "done"}))
        (d / "clips.json").write_text(json.dumps([{"file": "01_a.mp4", "base": "01_a", "title": "A", "start": 10, "end": 20}]))
        (d / "transcript.json").write_text(json.dumps({"words": [], "duration": 100}))
        (d / "source.txt").write_text(str(t / "src.mp4"))
        self.seen = {}
        server._render_version = lambda *a, **k: self.seen.update(opts=a[6]) or {"ok": True, "base": "x"}
        self.c = TestClient(server.app)

    def tearDown(self):
        self.server.JOBS_DIR, self.server.SETTINGS_DIR, self.server._render_version = self.old
        self.tmp.cleanup()

    def post(self, **body):
        return self.c.post("/api/clips/job1/01_a.mp4/edit", json={"start": 10, "end": 20, **body})

    def test_accepts_and_cleans(self):
        r = self.post(reframe="manual", crop_path=[{"t": 99, "x": 3, "y": .5, "zoom": 5}, {"t": 1, "x": .1, "y": .1, "zoom": 1}])
        self.assertEqual(r.status_code, 200)
        o = self.seen["opts"]
        self.assertEqual(o["reframe"], "manual")
        self.assertEqual(o["crop_path"], [{"t": 1.0, "x": .1, "y": .1, "zoom": 1.0}, {"t": 10.0, "x": 1.0, "y": .5, "zoom": 2.0}])

    def test_manual_without_points_falls_back_and_bad_type_rejected(self):
        self.post(reframe="manual", crop_path=[{"t": "x"}])
        self.assertEqual(self.seen["opts"]["reframe"], "center")
        self.assertEqual(self.post(reframe="manual", crop_path="nope").status_code, 422)

    def test_source_endpoint(self):
        j = self.c.get("/api/clips/job1/01_a.mp4/source").json()
        self.assertFalse(j["available"])  # fake "video" file: ffmpeg cannot read it, handled gracefully
        (self.server.JOBS_DIR / "job1" / "source.txt").write_text("C:/nope.mp4")
        self.assertIn("moved", self.c.get("/api/clips/job1/01_a.mp4/source").json()["note"])


if __name__ == "__main__":
    unittest.main()

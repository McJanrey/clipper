import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import cuts as C  # noqa: E402
from clipper import edits as E  # noqa: E402
from clipper import render as R  # noqa: E402
from clipper import sfx as S  # noqa: E402

HAS_FFMPEG = shutil.which("ffmpeg") is not None


def zoom(t, dur=1.0, scale=1.25, ease="punch", id="z"):
    return {"id": id, "type": "zoom", "t": t, "dur": dur, "params": {"scale": scale, "ease": ease}}


def sfx(t, sound="whoosh", gain=-6, id="s"):
    return {"id": id, "type": "sfx", "t": t, "dur": 0, "params": {"sound": sound, "gain_db": gain}}


def fake_render(edits):
    """Run render_all with ffmpeg/probe mocked; return the first ffmpeg command."""
    cmds = []

    def run(cmd, **kw):
        cmds.append(cmd)
        return mock.Mock(returncode=0, stderr="")

    with tempfile.TemporaryDirectory() as d, mock.patch.object(R, "probe", return_value=(1920, 1080, True)), \
            mock.patch.object(R.subprocess, "run", run), mock.patch.object(R.SFX, "path_for", lambda s: f"/x/{s}.wav"):
        R.render_all("v.mp4", [], {"start": 10.0, "end": 20.0, "title": "t"}, d, 1,
                     reframe="center", edits=edits)
    return cmds[0]


class TimeMapping(unittest.TestCase):
    def test_maps_through_cuts_and_drops_inside(self):
        keep = C.keep_ranges(10.0, 20.0, [(12.0, 14.0)])
        m = E.map_edits(E.clean_edits([sfx(11.0), sfx(13.0, id="in"), sfx(15.0, id="after")]), keep, 8.0)
        self.assertEqual([e["id"] for e in m], ["s", "after"])
        self.assertAlmostEqual(m[0]["ot"], 1.0)
        self.assertAlmostEqual(m[1]["ot"], 3.0)  # 2 s before the cut + 1 s after it

    def test_outside_clip_dropped(self):
        keep = C.keep_ranges(10.0, 20.0, [])
        self.assertEqual(E.map_edits(E.clean_edits([sfx(5.0), sfx(25.0)]), keep, 10.0), [])

    def test_zoom_shortened_at_cut(self):
        keep = C.keep_ranges(10.0, 20.0, [(12.0, 14.0)])
        m = E.map_edits(E.clean_edits([zoom(11.5, dur=3.0)]), keep, 8.0)
        self.assertAlmostEqual(m[0]["dur"], 0.5)


class ZoomExpr(unittest.TestCase):
    def test_none_for_no_zoom(self):
        self.assertIsNone(E.zoom_expr([]))
        self.assertIsNone(E.zoom_expr(E.map_edits(E.clean_edits([sfx(11.0)]), [(10.0, 20.0)], 10.0)))

    def test_single_and_overlap(self):
        one = E.map_edits(E.clean_edits([zoom(11.0, 1.0, 1.4)]), [(10.0, 20.0)], 10.0)
        e1 = E.zoom_expr(one)
        self.assertIn("between(t,1.000,2.000)", e1)
        self.assertNotIn("max(", e1)
        two = E.map_edits(E.clean_edits([zoom(11.0, 1.0), zoom(11.5, 1.0, ease="smooth")]), [(10.0, 20.0)], 10.0)
        e2 = E.zoom_expr(two)
        self.assertTrue(e2.startswith("max("))
        self.assertIn("cos(PI", e2)

    def test_values(self):
        z = E.map_edits(E.clean_edits([zoom(10.0, 1.0, 1.5)]), [(10.0, 20.0)], 10.0)
        e = E.zoom_expr(z).replace("between(", "bt(").replace("min(", "mn(").replace("max(", "mx(")
        env = {"bt": lambda t, a, b: float(a <= t <= b), "mn": min, "mx": max}

        def val(t):
            return eval(e, {"__builtins__": {}}, {**env, "t": t})

        self.assertAlmostEqual(val(0.5), 1.5)
        self.assertAlmostEqual(val(5.0), 1.0)
        self.assertLess(val(0.04), 1.5)


class SfxGraph(unittest.TestCase):
    def test_two_uses_of_one_plus_one(self):
        m = E.map_edits(E.clean_edits([sfx(11.0), sfx(12.0, id="b"), sfx(13.0, "boom", 0, "c")]), [(10.0, 20.0)], 10.0)
        uses = E.sfx_uses(m)
        sounds = list(dict.fromkeys(u[1] for u in uses))
        st, lab = E.sfx_chain(uses, sounds, 2, "[0:a]")
        g = ";".join(st)
        self.assertEqual(lab, "[ao]")
        self.assertIn("[2:a]asplit=2", g)
        self.assertIn("[3:a]anull", g)
        self.assertIn("adelay=1000|1000,volume=-6.0dB", g)
        self.assertIn("[0:a][sx0][sx1][sx2]amix=inputs=4:normalize=0:duration=first,alimiter", g)

    def test_no_speech(self):
        st, _ = E.sfx_chain([(500, "pop", -6)], ["pop"], 1, None)
        self.assertIn("[sx0]amix=inputs=1:normalize=0:duration=longest", st[-1])


class Validation(unittest.TestCase):
    def test_clamps_and_drops(self):
        out = E.clean_edits([
            zoom(1, dur=99, scale=9), zoom(2, dur=0.01, scale=0.5, ease="wild"),
            {"type": "flash", "t": 1}, sfx(3, "nope"), sfx(4, gain=99), {"type": "zoom", "t": "x"}, "junk"])
        self.assertEqual(len(out), 3)
        self.assertEqual((out[0]["dur"], out[0]["params"]["scale"]), (4.0, 1.6))
        self.assertEqual((out[1]["dur"], out[1]["params"]["scale"], out[1]["params"]["ease"]), (0.2, 1.0, "punch"))
        self.assertEqual(out[2]["params"]["gain_db"], 6.0)

    def test_anchor_default_and_clamp(self):
        out = E.clean_edits([zoom(1), {**zoom(2), "params": {"cx": 7, "cy": -3}}])
        self.assertEqual((out[0]["params"]["cx"], out[0]["params"]["cy"]), (0.5, 0.38))
        self.assertEqual((out[1]["params"]["cx"], out[1]["params"]["cy"]), (1.0, 0.0))

    def test_max_60_and_non_list(self):
        self.assertEqual(len(E.clean_edits([zoom(i) for i in range(100)])), 60)
        self.assertEqual(E.clean_edits(None), [])


class Graph(unittest.TestCase):
    BASE = "[0:v]crop=606:1080:657:0,scale=1080:1920:flags=lanczos[v1];[v1]subtitles=subs_9x16.ass[vs]"

    def test_no_edits_graph_unchanged(self):
        for e in (None, []):
            cmd = fake_render(e)
            self.assertEqual(cmd[cmd.index("-filter_complex") + 1], self.BASE)
            self.assertEqual(cmd.count("-i"), 1)

    def test_edits_graph_order(self):
        cmd = fake_render([zoom(11.0), sfx(12.0), sfx(13.0, "boom")])
        g = cmd[cmd.index("-filter_complex") + 1]
        self.assertLess(g.index("[v1]scale=w="), g.index("subtitles"))
        self.assertIn("crop=1080:1920:'0.500*(iw-1080)':'0.380*(ih-1920)'", g)
        self.assertIn("[vz]subtitles=subs_9x16.ass[vs]", g)
        self.assertEqual(cmd.count("-i"), 3)
        self.assertIn("[ao]", cmd)


class SfxPack(unittest.TestCase):
    def test_ids_and_categories(self):
        got = {s["id"]: s for s in S.list_sounds()}
        for sid in ("whoosh", "boom", "pop", "ding", "riser", "record_scratch"):
            self.assertIn(sid, got)
            self.assertTrue(got[sid]["category"] and got[sid]["dur"] > 0)

    def test_unknown_path(self):
        self.assertIsNone(S.path_for("nope"))


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
class Real(unittest.TestCase):
    def test_sound_generation(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"LOCALAPPDATA": d}):
            for sid in S.SOUNDS:
                p = S.path_for(sid)
                self.assertTrue(p and os.path.getsize(p) > 1000, sid)

    def test_render(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"LOCALAPPDATA": d}):
            src = os.path.join(d, "src.mp4")
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=3",
                            "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-shortest",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", src], check=True, capture_output=True)
            out = os.path.join(d, "out")
            res = R.render_all(src, [], {"start": 0.0, "end": 3.0, "title": "t"}, out, 1, nvenc=False,
                               reframe="center", edits=[zoom(0.5, 1.0, 1.5), sfx(1.0, "pop")])
            f = os.path.join(out, res["file"])
            pr = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                                 "stream=width,height:format=duration", "-of", "csv=p=0", f],
                                capture_output=True, text=True, check=True).stdout.split()
            self.assertEqual(pr[0], "1080,1920")
            self.assertAlmostEqual(float(pr[1]), 3.0, delta=0.15)


if __name__ == "__main__":
    unittest.main()

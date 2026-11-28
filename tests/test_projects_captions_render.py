import json
import os
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import projects as P, captions as CA, brand as B, render as R, reframe as RF  # noqa: E402


def mk(base, pid, **meta):
    d = os.path.join(base, pid)
    os.makedirs(d)
    with open(os.path.join(d, "meta.json"), "w") as f:
        json.dump({"id": pid, "title": "T", "created": 1, "status": "done", **meta}, f)
    return d


class Projects(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = os.path.join(self.tmp.name, "jobs")
        os.makedirs(self.base)
        self.outside = os.path.join(self.tmp.name, "source.mp4")
        open(self.outside, "w").write("x")

    def tearDown(self):
        self.tmp.cleanup()

    def test_ids(self):
        for bad in ("", "..", "a/b", "a\\b", "x" * 65, "a b", None, "../jobs"):
            self.assertFalse(P.valid_id(bad), bad)
            self.assertIsNone(P.project_dir(self.base, bad))

    def test_delete_needs_confirm(self):
        d = mk(self.base, "abc12345")
        for c in (False, None, "true", 1, "yes"):
            ok, err, code = P.delete_project(self.base, "abc12345", c)
            self.assertFalse(ok)
            self.assertEqual(code, 400)
            self.assertTrue(os.path.isdir(d))
        ok, _, code = P.delete_project(self.base, "abc12345", True)
        self.assertTrue(ok)
        self.assertFalse(os.path.exists(d))
        self.assertTrue(os.path.isfile(self.outside))

    def test_delete_guards(self):
        self.assertEqual(P.delete_project(self.base, "nope", True)[2], 404)
        os.makedirs(os.path.join(self.base, "nometa"))
        self.assertEqual(P.delete_project(self.base, "nometa", True)[2], 404)  # not a project
        mk(self.base, "busy1")
        self.assertEqual(P.delete_project(self.base, "busy1", True, running=True)[2], 409)
        self.assertEqual(P.delete_project(self.base, "..", True)[2], 404)

    def test_delete_symlink_or_junction_escape(self):
        victim = os.path.join(self.tmp.name, "victim")
        os.makedirs(victim)
        open(os.path.join(victim, "meta.json"), "w").write("{}")
        link = os.path.join(self.base, "evil")
        try:
            os.symlink(victim, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            import subprocess  # Windows junction needs no privilege
            r = subprocess.run(["cmd", "/c", "mklink", "/J", link, victim], capture_output=True)
            if r.returncode != 0:
                self.skipTest("links unavailable")
        self.assertEqual(P.delete_project(self.base, "evil", True)[2], 404)
        self.assertTrue(os.path.isfile(os.path.join(victim, "meta.json")))

    def test_list_rename(self):
        mk(self.base, "a1", created=5, title="First")
        mk(self.base, "b2", created=9)
        self.assertEqual([p["id"] for p in P.list_projects(self.base)], ["b2", "a1"])
        s, e = P.rename(self.base, "a1", "  New   name ")
        self.assertEqual(s["title"], "New name")
        self.assertEqual(P.rename(self.base, "a1", "   ")[1], "title required")
        self.assertEqual(P.rename(self.base, "zz", "x")[1], "project not found")

    def test_clip_delete_and_zip(self):
        d = mk(self.base, "p1")
        for n in ("01_a.mp4", "01_a.jpg", "01_a_1x1.mp4", "01_a_1x1.jpg", "01_a.srt", "01_a.edit.json", "keep.mp4"):
            open(os.path.join(d, n), "w").write("x")
        entry = {"file": "01_a.mp4", "files": {"9:16": "01_a.mp4", "1:1": "01_a_1x1.mp4"}, "base": "01_a", "title": "A"}
        P.save_clips(d, [entry, {"file": "keep.mp4", "title": "K"}])
        zp = os.path.join(self.tmp.name, "o.zip")
        P.build_zip(d, zp)
        names = zipfile.ZipFile(zp).namelist()
        self.assertIn("01_a.mp4", names)
        self.assertIn("01_a_1x1.mp4", names)
        self.assertIn("01_a.srt", names)
        self.assertIn("01_a.youtube.txt", names)
        self.assertNotIn("01_a.edit.json", names)
        _, err = P.delete_clip(d, "01_a_1x1.mp4")
        self.assertIsNone(err)
        self.assertEqual(sorted(os.listdir(d)), ["clips.json", "keep.mp4", "meta.json"])
        self.assertEqual(P.delete_clip(d, "../x.mp4")[1], "clip not found")

    def test_clip_files_ignore_traversal(self):
        d = mk(self.base, "p2")
        sib = os.path.join(self.base, "other.mp4")
        open(sib, "w").write("x")
        self.assertEqual(P.clip_files(os.path.realpath(d), {"file": "../other.mp4"}), [])


class Captions(unittest.TestCase):
    words = [{"start": 0.0 + i * 0.4, "end": 0.35 + i * 0.4, "word": w}
             for i, w in enumerate("this is {a} really cool test of emoji \U0001F600 captions".split())]

    def test_every_template_every_aspect(self):
        self.assertGreaterEqual(len(CA.TEMPLATE_NAMES), 8)
        for t in CA.TEMPLATE_NAMES:
            for asp, (w, h) in CA.ASPECTS.items():
                ass = CA.build_ass(self.words, 0, 4.0, title="Hook {x}", preset=t, aspect=asp)
                self.assertIn(f"PlayResX: {w}", ass)
                self.assertIn(f"PlayResY: {h}", ass)
                self.assertIn("Dialogue:", ass)
                body = ass.split("[Events]")[1]
                self.assertNotIn("{x}", body)  # braces in user text can't inject override tags
                self.assertNotIn("{a}", body)

    def test_overrides(self):
        ass = CA.build_ass(self.words, 0, 4, preset="karaoke", style={
            "position": "top", "size": 1.5, "primary": "#FF0000", "uppercase": False, "max_words": 2})
        self.assertIn("&H000000FF", ass)
        self.assertIn(",8,", ass.split("Style: Pop")[1].split("\n")[0])  # alignment 8 = top
        self.assertIn("}this ", ass)  # not uppercased
        n_events = sum(1 for ln in ass.splitlines() if ln.startswith("Dialogue") and ",Pop," in ln)
        self.assertGreaterEqual(n_events, 4)

    def test_brand_under_style(self):
        ass = CA.build_ass(self.words, 0, 4, brand={"font": "Comic Sans MS", "primary": "#00FF00"})
        self.assertIn("Comic Sans MS", ass)
        ass = CA.build_ass(self.words, 0, 4, brand={"font": "Comic Sans MS"}, style={"font": "Impact"})
        self.assertIn("Impact", ass)

    def test_bad_inputs_fall_back(self):
        ass = CA.build_ass(self.words, 0, 4, preset="nope", aspect="4:3", style={"size": "x", "max_words": "y", "position": "zz"})
        self.assertIn("PlayResX: 1080", ass)

    def test_emoji_preserved(self):
        ass = CA.build_ass(self.words, 0, 4, preset="emoji")
        self.assertIn("\U0001F600", ass)


class Brand(unittest.TestCase):
    def test_validate_clamps(self):
        c, e = B.validate({"brand": {"logo_opacity": 9, "logo_scale": 0, "primary": "#abcdef"},
                           "defaults": {"aspects": ["1:1", "bogus", "1:1"], "silence_ms": 999999}})
        self.assertEqual(e, [])
        self.assertEqual(c["brand"]["logo_opacity"], 1.0)
        self.assertEqual(c["brand"]["logo_scale"], 0.05)
        self.assertEqual(c["defaults"]["aspects"], ["1:1"])
        self.assertEqual(c["defaults"]["silence_ms"], 5000)

    def test_rejects(self):
        for bad in ({"brand": {"primary": "red"}}, {"brand": {"font": "a,b"}}, {"brand": {"logo_pos": "mid"}},
                    {"defaults": {"reframe": "zoom"}}, {"defaults": {"caption_style": "x"}},
                    {"defaults": {"aspects": ["4:3"]}}, {"brand": {"logo": "C:/nope/x.exe"}}):
            self.assertTrue(B.validate(bad)[1], bad)

    def test_save_load_copies_logo(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "mine.png")
            open(src, "wb").write(b"\x89PNG")
            cfg = os.path.join(d, "cfg")
            s, e = B.save(cfg, {"brand": {"logo": src, "font": "Impact"}})
            self.assertEqual(e, [])
            self.assertEqual(s["brand"]["logo"], "brand_logo.png")
            self.assertTrue(os.path.isfile(os.path.join(cfg, "brand_logo.png")))
            self.assertEqual(B.load(cfg)["brand"]["font"], "Impact")
            self.assertEqual(B.logo_file(cfg, s["brand"]), os.path.join(cfg, "brand_logo.png"))
            self.assertIsNone(B.logo_file(cfg, {"logo": "../x.png"}))
            # partial update keeps the logo
            s2, _ = B.save(cfg, {"brand": {"font": "Arial"}})
            self.assertEqual(s2["brand"]["logo"], "brand_logo.png")


class RenderChains(unittest.TestCase):
    def test_center_and_tracked_crop(self):
        st = R.video_chain("9:16", 1920, 1080, "center", None, None, None)
        self.assertIn("crop=606:1080:657:0", st[0])
        st = R.video_chain("9:16", 1920, 1080, "auto", [(0, 100.0), (2, 400.0)], None, None)
        self.assertIn(":'if(lt(t,2.000)", st[0])
        self.assertIn("scale=1080:1920", st[0])

    def test_native_16x9_no_crop(self):
        st = R.video_chain("16:9", 1920, 1080, "auto", [(0, 1.0), (1, 2.0)], None, None)
        self.assertNotIn("crop", st[0])

    def test_split(self):
        cam = {"x": 0.7, "y": 0.0, "w": 0.3, "h": 0.3}
        st = R.video_chain("9:16", 1920, 1080, "split", None, cam, None)
        self.assertTrue(any("vstack" in s for s in st))
        self.assertTrue(st[-1].endswith("[v0]"))
        # 16:9 can't split: falls back to plain
        self.assertNotIn("vstack", "".join(R.video_chain("16:9", 1920, 1080, "split", None, cam, None)))

    def test_cut_chain(self):
        st, v, a = R.cut_chain([(0, 30)], 30, True)
        self.assertEqual((st, v, a), ([], "[v1]", "0:a"))
        st, v, a = R.cut_chain([(0, 5), (8, 12)], 12, True)
        j = ";".join(st)
        self.assertIn("concat=n=2:v=1:a=1", j)
        self.assertIn("trim=start=8.000:end=12.000", j)
        self.assertEqual((v, a), ("[cvo]", "[cao]"))
        st, v, a = R.cut_chain([(1, 5)], 12, False)  # leading trim, no audio
        self.assertIn("concat=n=1:v=1:a=0", ";".join(st))
        self.assertIsNone(a)

    def test_logo_chain(self):
        st = R.logo_chain({"logo_pos": "bottom-left", "logo_opacity": 0.5, "logo_scale": 0.2}, "9:16", "[vs]", "[vo]")
        self.assertIn("aa=0.50", st[0])
        self.assertIn("scale=216:-1", st[0])
        self.assertIn("overlay=43:H-h-", st[1])

    def test_file_names(self):
        self.assertEqual(R.file_name("b", "9:16", "9:16"), "b.mp4")
        self.assertEqual(R.file_name("b", "1:1", "9:16"), "b_1x1.mp4")
        self.assertEqual(R.file_name("b", "1:1", "1:1"), "b.mp4")


class Subject(unittest.TestCase):
    def test_sticky_subject(self):
        a, b = (300, 200, 100), (1200, 200, 110)
        self.assertEqual(RF.pick_subject([a, b], a, 0), a)  # b only slightly bigger: stay
        big = (1200, 200, 160)
        self.assertEqual(RF.pick_subject([a, big], a, 0), big)  # clearly bigger: switch
        self.assertIsNone(RF.pick_subject([], a, 0))
        self.assertEqual(RF.pick_subject([b], a, 5), b)  # subject gone a while: switch

    def test_path_follows_and_holds(self):
        times = [i / 3 for i in range(30)]
        subj = [(500, 300, 80)] * 10 + [None] * 5 + [(1500, 300, 80)] * 15
        keys = RF.build_path(times, subj, 1920, 606)
        xs = [v for _, v in keys]
        self.assertTrue(all(0 <= v <= 1920 - 606 for v in xs))
        self.assertAlmostEqual(keys[0][1], 500 - 303, delta=2)
        self.assertGreater(keys[-1][1], 900)
        self.assertLess(len(keys), 15)


if __name__ == "__main__":
    unittest.main()

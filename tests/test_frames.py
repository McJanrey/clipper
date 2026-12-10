import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import frames as F  # noqa: E402
from clipper import pick as PK  # noqa: E402
from clipper import reframe as RF  # noqa: E402
from clipper import render as R  # noqa: E402
from clipper import sources as SRC  # noqa: E402

H, W = 360, 640
WORDS = ["hello there my friend", "budget talk is boring", "spending habit again", "coffee every morning",
         "no way that is true", "that is absolutely wild", "really now come on", "stop it right there"]


def canvas(v=40):
    return np.full((H, W), v, np.uint8)


def text(g, s, y, x=150):
    cv2.putText(g, s, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 1.0, 255, 2)
    return g


class BurnedSubs(unittest.TestCase):
    def test_changing_bottom_text_is_detected(self):
        fr = [text(canvas(), WORDS[i], 320) for i in range(8)]
        self.assertTrue(F.burned_subs(fr))

    def test_static_text_is_a_logo_not_subtitles(self):
        self.assertFalse(F.burned_subs([text(canvas(), "SUBSCRIBE", 320) for _ in range(8)]))

    def test_no_text_and_busy_noise(self):
        self.assertFalse(F.burned_subs([canvas() for _ in range(8)]))
        rng = np.random.default_rng(1)
        self.assertFalse(F.burned_subs([rng.integers(0, 255, (H, W), dtype=np.uint8) for _ in range(8)]))

    def test_text_at_the_top_is_not_burned_subs(self):
        self.assertFalse(F.burned_subs([text(canvas(), WORDS[i], 60) for i in range(8)]))


def chat_frames(side="right", n=8, text_inside=True):
    rng = np.random.default_rng(3)
    out = []
    for i in range(n):
        g = canvas(90)
        cv2.circle(g, (200 + i * 15, 180), 60, 200, -1)  # moving "game"
        x0 = int(W * 0.75) if side == "right" else 0
        x1 = W if side == "right" else int(W * 0.25)
        g[:, x0:x1] = 25
        g[:, (x0 - 2 if side == "right" else x1):(x0 + 2 if side == "right" else x1 + 2)] = 255
        if text_inside:
            for y in range(20, H - 10, 26):
                if rng.random() < 0.8:
                    cv2.putText(g, "".join(rng.choice(list("abcdefgh xyz"), 12)), (x0 + 8 if side == "right" else 6, y),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.5, 230, 1)
        out.append(g)
    return out


class Chat(unittest.TestCase):
    def test_right_and_left_strip(self):
        r = F.chat_strip(chat_frames("right"))
        self.assertEqual(r["side"], "right")
        self.assertAlmostEqual(r["x"], 0.75, delta=0.03)
        self.assertEqual(F.chat_strip(chat_frames("left"))["side"], "left")

    def test_plain_footage_and_empty_panel_do_nothing(self):
        self.assertIsNone(F.chat_strip([canvas() for _ in range(8)]))
        self.assertIsNone(F.chat_strip(chat_frames("right", text_inside=False)))

    def test_region_and_crop_stay_off_the_strip(self):
        reg = F.chat_region({"side": "right", "x": 0.75, "w": 0.25}, 1920)
        self.assertEqual(reg, (0, 1432))
        ts = [i / 8 for i in range(16)]
        keys = RF.build_path(ts, [(1800, 500, 200, 0)] * 16, 1920, 606, region=reg)  # face inside the strip
        self.assertLessEqual(max(x for _, x in keys), 1432 - 606)
        self.assertTrue(any(x > 700 for _, x in RF.build_path(ts, [(1800, 500, 200, 0)] * 16, 1920, 606)))
        st = R.video_chain("9:16", 1920, 1080, "center", None, None, None, region=reg)[0]
        self.assertIn("crop=606:1080:413:0", st)   # centred inside the 0..1432 region, not 657


class OpeningFrame(unittest.TestCase):
    def test_dark_and_empty_are_weak(self):
        self.assertTrue(F.weak_frame(canvas(10)))
        self.assertTrue(F.weak_frame(canvas(120)))                    # flat grey: nothing in it
        rng = np.random.default_rng(2)
        self.assertFalse(F.weak_frame(rng.integers(60, 220, (H, W), dtype=np.uint8)))

    def test_start_moves_to_next_good_word_else_flagged(self):
        words = [{"word": "a", "start": 10.5, "end": 10.8}, {"word": "b", "start": 11.4, "end": 11.7},
                 {"word": "c", "start": 13.0, "end": 13.2}]
        good = np.random.default_rng(2).integers(60, 220, (H, W), dtype=np.uint8)

        def run(frames_by_t):
            with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
                orig = F.grab
                F.grab = lambda v, t, sw, sh, width=0: frames_by_t(t)
                try:
                    return F.fix_open(f.name, words, 10.0, 40.0, W, H)
                finally:
                    F.grab = orig
        self.assertEqual(run(lambda t: canvas(5) if t < 11 else good), (11.4, False))
        self.assertEqual(run(lambda t: canvas(5)), (10.0, True))
        self.assertEqual(run(lambda t: good), (10.0, False))

    def test_apply_extras_penalty_once_and_shift(self):
        e = R.apply_extras({"score": 80, "start": 10.0}, {"extras": {"weak_open": True}, "score_penalty": 10, "start": 10.0})
        self.assertEqual((e["score"], e["weak_open"]), (70, True))
        e = R.apply_extras({"score": 70, "start": 10.0, "weak_open": True}, {"extras": {}, "score_penalty": 0, "start": 11.4})
        self.assertNotIn("weak_open", e)
        self.assertEqual((e["score"], e["start"]), (70, 11.4))


class OneTitle(unittest.TestCase):
    def test_upload_title_follows_burned_title(self):
        c = {"title": "DRAKE IS IN FORTNITE", "yt_title": "AI voice assistant creates cool visuals #shorts"}
        self.assertEqual(SRC.upload_title(c), "DRAKE IS IN FORTNITE #Shorts")
        self.assertEqual(SRC.upload_title({"yt_title": "Only this"}), "Only this")


def talk(n=120):
    return [{"word": f"w{i}.", "start": i * 0.5, "end": i * 0.5 + 0.4} for i in range(n)]  # sentence end every word


class FindMoments(unittest.TestCase):
    def test_parses_clamps_and_drops_overlaps_and_junk(self):
        calls = []

        def ask(p):
            calls.append(p)
            return {"moments": [{"start": 30, "end": 45, "title": "Second one", "reason": "r2"},
                                {"start": 10, "end": 25, "title": "First one", "reason": "r1"},
                                {"start": 12, "end": 24, "title": "Overlaps", "reason": "x"},
                                {"start": "bad", "end": 5}, {"start": 50, "end": 40, "title": "backwards"}]}
        prog = []
        out = PK.find_moments(talk(), 60.0, "roasts a spending habit", ask=ask, progress=lambda d, t: prog.append((d, t)))
        self.assertEqual([m["title"] for m in out], ["First one", "Second one"])
        self.assertTrue(all(8 <= m["end"] - m["start"] <= 75 for m in out))
        self.assertIn("roasts a spending habit", calls[0])
        self.assertEqual(prog, [(1, 1)])

    def test_llm_failure_gives_empty(self):
        def boom(p):
            raise OSError("ollama down")
        self.assertEqual(PK.find_moments(talk(), 60.0, "x", ask=boom), [])


class FindEndpoint(unittest.TestCase):
    def test_find_renders_each_match_as_a_clip(self):
        from fastapi.testclient import TestClient
        from web import server
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            old = (server.JOBS_DIR, server.SETTINGS_DIR)
            server.JOBS_DIR, server.SETTINGS_DIR = t / "jobs", t / "cfg"
            d = server.JOBS_DIR / "abcd1234"
            d.mkdir(parents=True)
            src = t / "s.mp4"
            src.write_text("x")
            (d / "meta.json").write_text(json.dumps({"id": "abcd1234", "title": "T", "created": 1, "status": "done"}))
            (d / "transcript.json").write_text(json.dumps({"words": talk(), "duration": 60}))
            (d / "source.txt").write_text(str(src))
            rendered = []
            orig_rv, orig_find = server._render_version, server.PK.find_moments
            server._render_version = lambda outdir, pid, meta, source, words, clip, *a, **k: rendered.append(clip) or {"file": "x"}
            server.PK.find_moments = lambda words, dur, q, model, progress=None: (progress(1, 1) or [
                {"start": 5.0, "end": 20.0, "title": "A", "reason": "because"}, {"start": 30.0, "end": 45.0, "title": "B", "reason": ""}])
            try:
                c = TestClient(server.app)
                self.assertEqual(c.post("/api/projects/abcd1234/find", json={"query": "hi"}).status_code, 400)
                self.assertEqual(c.post("/api/projects/abcd1234/find", json={"query": "every roast"}).json(), {"id": "abcd1234"})
                for _ in range(100):
                    if server.JOBS["abcd1234"]["status"] != "running":
                        break
                    time.sleep(0.05)
                j = server.JOBS["abcd1234"]
                self.assertEqual((j["status"], j["stage"]), ("done", "Found 2 moments"))
                self.assertEqual([c_["title"] for c_ in rendered], ["A", "B"])
                self.assertEqual(rendered[1]["reason"], "every roast")
            finally:
                server._render_version, server.PK.find_moments = orig_rv, orig_find
                server.JOBS_DIR, server.SETTINGS_DIR = old
                server.JOBS.pop("abcd1234", None)


if __name__ == "__main__":
    unittest.main()

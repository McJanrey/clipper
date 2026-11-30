import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import autoedit as A  # noqa: E402
from clipper import edits as E  # noqa: E402


def W(word, t, d=0.3):
    return {"word": word, "start": t, "end": round(t + d, 3)}


# 30 s clip at source 100..130. Sentence ends: "no." (gap .5), "really?", "stop!", "it." (then haha), "done." (gap .1)
WORDS = [W("Well", 100.0), W("I", 100.35), W("said", 100.7), W("no.", 101.0, 0.9),
         W("And", 102.4), W("then", 102.8), W("it", 103.2), W("went", 104.0), W("really?", 105.8, 0.4),
         W("Okay", 107.0), W("so", 107.4), W("we", 108.0), W("had", 109.0), W("to", 110.0), W("stop!", 112.0, 0.3),
         W("He", 113.5), W("laughed", 115.0), W("at", 116.0), W("it.", 118.0, 0.3), W("haha", 118.7),
         W("Right", 120.0), W("so", 122.0), W("we", 124.0), W("are", 125.0, 0.2), W("done.", 125.1, 0.2),
         W("Bye", 125.4)]
START, END = 100.0, 130.0
PEAKS = [(115.5, 3.0), (121.0, 2.0)]


def pick(c, typ="zoom", sound=None, ease="punch"):
    return {"c": c, "type": typ, "sound": sound, "scale": 1.3, "ease": ease, "why": "x"}


def cand(t, te=None, kind="punch"):
    return {"t": t, "te": te if te is not None else t, "kind": kind, "text": "", "s": 1}


class Candidates(unittest.TestCase):
    def test_kinds(self):
        c = A.build_candidates(WORDS, START, END, [(115.5, 3.0)])
        by = {(x["kind"], round(x["te"], 1)) for x in c}
        self.assertIn(("punch", 101.9), by)      # gap .5 after "no."
        self.assertIn(("punch", 106.2), by)      # question
        self.assertIn(("punch", 112.3), by)      # exclamation
        self.assertIn(("punch", 118.3), by)      # followed by haha
        self.assertNotIn(("punch", 125.3), by)   # gap .1, no laughter
        self.assertIn(("hook", 101.9), by)       # first sentence end inside 0.5-2.5 s
        self.assertEqual(sum(1 for x in c if x["kind"] == "loud"), 1)
        self.assertEqual([x["i"] for x in c], list(range(len(c))))
        self.assertEqual([x["t"] for x in c], sorted(x["t"] for x in c))
        self.assertTrue(all(len(x["text"].split()) <= 9 for x in c))

    def test_max_30(self):
        words = [W("a.", i * 1.0) for i in range(100)]
        self.assertEqual(len(A.build_candidates(words, 0, 100)), 30)

    def test_rms_peaks(self):
        sr = 16000
        x = np.random.RandomState(0).randn(sr * 6) * 100
        x[sr * 3:sr * 3 + 1600] *= 30  # loud 0.1 s at 3.0 s
        pk = A.rms_peaks(x.astype(np.int16), sr, 50.0)
        self.assertEqual(len(pk), 1)
        self.assertAlmostEqual(pk[0][0], 53.05, delta=0.1)
        self.assertEqual(A.rms_peaks(np.zeros(sr, dtype=np.int16), sr, 0), [])


class Placement(unittest.TestCase):
    def test_caps(self):
        self.assertEqual(A.caps("light", 30), (3, 3))
        self.assertEqual(A.caps("normal", 30), (6, 4))
        self.assertEqual(A.caps("heavy", 30), (9, 7))
        self.assertEqual(A.caps("light", 8), (1, 1))
        self.assertEqual(A.caps("light", 5), (0, 0))

    def test_cap_and_spacing(self):
        cands = A.build_candidates(WORDS, START, END, PEAKS)
        out = A.place([pick(c) for c in cands], WORDS, START, END, [], "light")
        self.assertTrue(0 < len(out) <= 3)
        ts = [e["t"] for e in out]
        self.assertTrue(all(b - a >= 2.5 for a, b in zip(ts, ts[1:])))
        self.assertTrue(all(0.8 <= e["dur"] <= 1.6 for e in out))
        out = A.place([pick(c, "sfx", "pop") for c in cands], WORDS, START, END, [], "heavy")
        ts = [e["t"] for e in out]
        self.assertTrue(len(ts) > 1 and all(b - a >= 3.0 for a, b in zip(ts, ts[1:])))

    def test_first_400ms_and_cuts(self):
        p = [pick(cand(100.2)), pick(cand(112.0, 112.3))]
        self.assertEqual([e["t"] for e in A.place(p, WORDS, START, END, [], "heavy")], [112.0])
        self.assertEqual(A.place(p, WORDS, START, END, [(111.5, 113.0)], "heavy"), [])

    def test_sfx_nudged_off_word(self):
        for t, want in ((112.1, 112.32), (116.2, 116.32), (115.1, 115.32)):  # each lands inside a word
            out = A.place([pick(cand(t, kind="loud"), "sfx", "pop")], WORDS, START, END, [], "normal")
            self.assertAlmostEqual(out[0]["t"], want)

    def test_smooth_dur(self):
        out = A.place([pick(cand(120.0, 120.3), ease="smooth")], WORDS, START, END, [], "normal")
        self.assertTrue(1.5 <= out[0]["dur"] <= 3.0)


class Propose(unittest.TestCase):
    def run_llm(self, raw):
        llm = mock.Mock(side_effect=raw) if isinstance(raw, Exception) else mock.Mock(return_value=raw)
        return A.propose(WORDS, START, END, [], "heavy", PEAKS, "Creator: X.", llm=llm)

    def test_llm_path(self):
        cands = A.build_candidates(WORDS, START, END, PEAKS)
        k = next(c["i"] for c in cands if c["kind"] == "punch" and round(c["te"], 1) == 112.3)
        r = self.run_llm({"edits": [
            {"i": k, "type": "zoom", "scale": 9, "ease": "smooth", "why": "reveal", "t": 5.0},
            {"i": 99, "type": "zoom"},                       # bad index
            {"i": k, "type": "sfx", "sound": "kazoo"},       # unknown sound
            {"i": 0, "type": "sfx", "sound": "whoosh", "why": "hook"}]})
        self.assertEqual((r["source"], r["candidates"]), ("llm", len(cands)))
        self.assertEqual([e["type"] for e in r["edits"]].count("sfx"), 1)
        z = next(e for e in r["edits"] if e["type"] == "zoom")
        self.assertEqual((z["t"], z["params"]["scale"], z["params"]["ease"], z["why"]), (112.0, 1.5, "smooth", "reveal"))
        self.assertNotIn(5.0, [e["t"] for e in r["edits"]])  # LLM timestamps ignored
        self.assertEqual(E.clean_edits(r["edits"]), [{k2: v for k2, v in e.items() if k2 != "why"} for e in r["edits"]])

    def test_fallback_on_error_and_junk(self):
        for bad in (RuntimeError("ollama down"), {"edits": "nope"}, {"edits": [{"i": 99, "type": "zoom"}]}, {}):
            r = self.run_llm(bad)
            self.assertEqual(r["source"], "fallback")
            types = [(e["type"], e["params"].get("sound")) for e in r["edits"]]
            self.assertIn(("sfx", "whoosh"), types)
            self.assertIn(("sfx", "boom"), types)
            self.assertTrue(any(t == "zoom" for t, _ in types))

    def test_no_words(self):
        self.assertEqual(A.propose([], START, END, [], llm=mock.Mock(side_effect=AssertionError))["edits"], [])


class Endpoint(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from web import server
        self.server = server
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.old = (server.JOBS_DIR, server.SETTINGS_DIR)
        server.JOBS_DIR, server.SETTINGS_DIR = t / "jobs", t / "cfg"
        d = server.JOBS_DIR / "j1"
        d.mkdir(parents=True)
        src = t / "s.mp4"
        src.write_text("x")
        (d / "source.txt").write_text(str(src))
        (d / "meta.json").write_text(json.dumps({"id": "j1", "title": "T", "created": 1, "status": "done"}))
        (d / "transcript.json").write_text(json.dumps({"words": WORDS, "duration": 200}))
        (d / "clips.json").write_text(json.dumps([{"file": "01_a.mp4", "base": "01_a", "title": "A", "start": START, "end": END}]))
        self.c = TestClient(server.app)

    def tearDown(self):
        self.server.JOBS_DIR, self.server.SETTINGS_DIR = self.old
        self.tmp.cleanup()

    def test_unknown_and_ok(self):
        self.assertEqual(self.c.post("/api/clips/j1/nope.mp4/ai-edit").status_code, 404)
        self.assertEqual(self.c.post("/api/clips/zzz/01_a.mp4/ai-edit").status_code, 404)
        with mock.patch.object(A, "load_audio", return_value=None), \
                mock.patch.object(A.P, "_llm_json", side_effect=OSError("down")):
            r = self.c.post("/api/clips/j1/01_a.mp4/ai-edit", json={"density": "light"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["source"], "fallback")
        self.assertTrue(r.json()["edits"])


if __name__ == "__main__":
    unittest.main()

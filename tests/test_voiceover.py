import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import captions as CAP  # noqa: E402
from clipper import overlays as OV  # noqa: E402
from clipper import render as R  # noqa: E402
from unittest import mock  # noqa: E402
from clipper import voiceover as VO  # noqa: E402


class CleanIntro(unittest.TestCase):
    def test_plain_hook_passes(self):
        self.assertEqual(VO.clean_intro({"hook": "Can he really pull this off?"}), "Can he really pull this off?")

    def test_length_cap(self):
        raw = {"hook": "one two three four five six seven eight nine ten eleven twelve thirteen fourteen"}
        out = VO.clean_intro(raw)
        self.assertEqual(len(out.split()), VO.INTRO_MAX_WORDS)
        self.assertTrue(out.endswith("."))

    def test_too_short_or_bad_shapes(self):
        for bad in ({"hook": "Wow."}, {"hook": ""}, {}, None, [], "x", {"hook": 5}):
            self.assertIsNone(VO.clean_intro(bad), bad)

    def test_profanity_and_junk_stripped(self):
        out = VO.clean_intro({"hook": 'He said "this is fucking insane" #wow 🔥 right now?'})
        self.assertNotIn("fuck", out.lower())
        self.assertNotRegex(out, r"[#\"🔥]")
        self.assertIsNone(VO.clean_intro({"hook": "shit fuck damn"}))

    def test_intro_line_llm_paths(self):
        snip = "word " * 20
        ok = VO.intro_line("m", snip, "T", llm=lambda *a, **k: {"hook": "Who blinks first here?"})
        self.assertEqual(ok, "Who blinks first here?")
        self.assertIsNone(VO.intro_line("m", snip, "T", llm=lambda *a, **k: "not json at all"))  # bad JSON shape

        def boom(*a, **k):
            raise ValueError("bad json")
        self.assertIsNone(VO.intro_line("m", snip, "T", llm=boom))
        self.assertIsNone(VO.intro_line("m", "too short", "T", llm=lambda *a, **k: {"hook": "never asked here"}))


class Timing(unittest.TestCase):
    def line(self, role, dur):
        return {"role": role, "text": role, "path": f"{role}.wav", "dur": dur}

    def test_intro_at_start_verdict_after_clip_end(self):
        out = VO.place([self.line("intro", 2.5), self.line("verdict", 2.0)], 30.0)
        a, b = out
        self.assertEqual((a["start"], a["end"]), (VO.INTRO_AT, VO.INTRO_AT + 2.5))
        self.assertAlmostEqual(b["start"], 30.2, places=2)  # after the last word, on the tail
        self.assertAlmostEqual(VO.tail_len(out, 30.0), 2.4, places=2)  # voice + 0.4 s
        self.assertEqual(VO.tail_len(out[:1], 30.0), 0.0)

    def test_too_long_or_empty_lines_dropped(self):
        self.assertEqual(VO.place([self.line("intro", 9.0), self.line("verdict", 6.0)], 30.0), [])
        self.assertEqual(VO.place([self.line("intro", 0.0)], 30.0), [])
        self.assertEqual(VO.place([self.line("intro", 4.9)], 4.0), [])  # intro must fit in the clip

    def test_plan_texts_respects_card_rules(self):
        v = {"verdict": "Chat never stood a chance", "question": "Who's right?"}
        self.assertEqual([t["role"] for t in VO.plan_texts("Hook here now", v, 30)], ["intro", "verdict"])
        self.assertEqual([t["role"] for t in VO.plan_texts("Hook here now", v, 7)], ["intro"])  # no verdict card < 8 s
        self.assertEqual(VO.plan_texts(None, None, 30), [])

    def test_prepare_uses_injected_tts_and_skips_failures(self):
        calls = []

        def tts(text, wav):
            calls.append(text)
            return 0.0 if text == "bad" else 2.0
        clip = {"voice_intro": "Watch this closely now"}
        with tempfile.TemporaryDirectory() as d:
            got = VO.prepare(clip, {"verdict": "bad", "question": "q?"}, 30.0, d, tts=tts)
        self.assertEqual([p["role"] for p in got], ["intro"])
        self.assertEqual(calls, ["Watch this closely now", "bad"])

    def test_intro_card_is_a_timed_bridge(self):
        placed = VO.place([self.line("intro", 2.5)], 30.0)
        card = VO.intro_card(placed)
        self.assertEqual((card["start"], card["text"]), (VO.INTRO_AT, "intro"))
        self.assertAlmostEqual(card["dur"], 2.8)
        self.assertIsNone(VO.intro_card([]))
        ev = CAP.card_events("9:16", 30.0, bridges=[card])
        self.assertEqual(len(ev), 1)
        self.assertIn("0:00:02.95", ev[0])  # shown for the card's own duration (2.8 s), not the default 2.4 s


class Filter(unittest.TestCase):
    def placed(self):
        return VO.place([{"role": "intro", "text": "a", "path": "i.wav", "dur": 2.0},
                         {"role": "verdict", "text": "b", "path": "v.wav", "dur": 2.0}], 30.0)

    def test_ducking_windows_and_delays(self):
        st, label = VO.mix_chain(self.placed(), 3, "[cao]")
        g = ";".join(st)
        self.assertEqual(label, "[vm]")
        self.assertIn("[3:a]aformat=sample_rates=48000:channel_layouts=stereo,adelay=150|150[vl0]", g)
        self.assertIn("[4:a]aformat=sample_rates=48000:channel_layouts=stereo,adelay=30200|30200[vl1]", g)
        self.assertIn("[cao]volume=0.25:enable='between(t,0.05,2.30)',volume=0.12:enable='between(t,30.00,32.40)'[vd]", g)
        self.assertIn("[vd][vl0][vl1]amix=inputs=3:normalize=0:duration=longest,alimiter=limit=0.95[vm]", g)

    def test_no_source_audio_mixes_voice_only(self):
        st, label = VO.mix_chain(self.placed()[:1], 1, None)
        g = ";".join(st)
        self.assertNotIn("volume=", g)
        self.assertIn("[vl0]amix=inputs=1:normalize=0:duration=longest", g)

    def test_plain_source_label(self):
        st, _ = VO.mix_chain(self.placed()[:1], 1, "[0:a]")
        self.assertTrue(any(s.startswith("[0:a]volume=0.25") for s in st))


class Unavailable(unittest.TestCase):
    def test_no_python_means_unavailable_and_silent_synth(self):
        def nope(*a, **k):
            raise OSError("no such python")
        self.assertIsNone(VO.find_python(run=nope, exists=lambda p: True))
        self.assertIsNone(VO.find_python(run=lambda *a, **k: subprocess.CompletedProcess(a, 1), exists=lambda p: True))
        self.assertEqual(VO.synth("hello", "x.wav", runner=nope, py=["py"]), 0.0)
        self.assertEqual(VO.synth("hello", "x.wav", runner=lambda *a, **k: subprocess.CompletedProcess(a, 1), py=["py"]), 0.0)

    def test_first_working_candidate_wins(self):
        seen = []

        def run(cmd, **k):
            seen.append(cmd[0])
            return subprocess.CompletedProcess(cmd, 0 if cmd[0] == "py" else 1)
        self.assertEqual(VO.find_python(run=run, exists=lambda p: True), ["py", "-3.14"])
        self.assertEqual(seen, [r"C:\Python314\python.exe", "py"])
        self.assertIsNone(VO.find_python(run=run, exists=lambda p: False) and None)  # missing path is skipped

    def test_missing_models_unavailable(self):
        VO._py[:] = [False, None]
        self.assertFalse(VO.available(run=lambda *a, **k: subprocess.CompletedProcess(a, 0), exists=lambda p: False))

    def test_synth_reads_wav_length(self):
        import wave
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "o.wav")

            def runner(cmd, **k):
                with wave.open(cmd[-1], "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(24000)
                    w.writeframes(b"\x00\x00" * 48000)
                return subprocess.CompletedProcess(cmd, 0)
            self.assertAlmostEqual(VO.synth("hi there", out, runner=runner, py=["py"]), 2.0)


class EnrichVoice(unittest.TestCase):
    def test_voice_intro_stored_once_and_opt_in(self):
        words = [{"word": "w", "start": float(i), "end": i + 0.5} for i in range(20)]
        clip = {"start": 0.0, "end": 20.0, "title": "T"}
        OV.enrich(clip, words, "m", stats=False, verdict=False)
        self.assertNotIn("voice_intro", clip)  # off unless asked
        real = VO.intro_line
        VO.intro_line = lambda *a, **k: "Here it comes now"
        try:
            OV.enrich(clip, words, "m", stats=False, verdict=False, voice=True)
            VO.intro_line = lambda *a, **k: "changed"
            OV.enrich(clip, words, "m", stats=False, verdict=False, voice=True)
        finally:
            VO.intro_line = real
        self.assertEqual(clip["voice_intro"], "Here it comes now")


class TailRender(unittest.TestCase):
    def run_render(self, src_len):
        cmds = []

        def run(cmd, **kw):
            cmds.append(cmd)
            return mock.Mock(returncode=0, stderr="")

        def prep(clip, verdict, out_dur, tmp, tts=None):
            return VO.place([{"role": "verdict", "text": "v", "path": "v.wav", "dur": 2.0}], out_dur)
        clip = {"start": 10.0, "end": 30.0, "title": "t", "show_voice": True, "verdict": {"verdict": "Fair", "question": "q?"}}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(R, "probe", return_value=(1920, 1080, True)), \
                mock.patch.object(R.subprocess, "run", run), mock.patch.object(R.VO, "available", lambda: True), \
                mock.patch.object(R.VO, "prepare", prep), mock.patch.object(R, "source_len", lambda v: src_len):
            res = R.render_all("v.mp4", [], clip, d, 1, reframe="center")
        return res, cmds[0]

    def test_footage_tail_plays_source_no_freeze(self):
        res, cmd = self.run_render(35.0)  # 5 s of source past the clip end, tail is 2.4 s
        self.assertAlmostEqual(res["duration"], 22.4, places=2)
        self.assertEqual(cmd[cmd.index("-t") + 1], "22.400")  # input read through the tail
        self.assertNotIn("tpad", " ".join(cmd))

    def test_no_footage_freezes_last_frame(self):
        res, cmd = self.run_render(30.0)
        self.assertAlmostEqual(res["duration"], 22.4, places=2)
        self.assertIn("tpad=stop_mode=clone:stop_duration=2.400", " ".join(cmd))


if __name__ == "__main__":
    unittest.main()

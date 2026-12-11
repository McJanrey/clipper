import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import twitch as T  # noqa: E402
from clipper import livewatch as LW  # noqa: E402
from clipper.detect import boost_by_chat, _chat_clips  # noqa: E402


class Validation(unittest.TestCase):
    def test_login(self):
        for ok in ("abc", "Some_Name1", "a" * 25):
            self.assertEqual(T.validate_channel({"login": ok})[1], [], ok)
        for bad in ("ab", "a" * 26, "bad name", "x-y", "../etc", "", "ünï"):
            self.assertTrue(T.validate_channel({"login": bad})[1], bad)
        self.assertEqual(T.validate_channel({"login": "@Foo_1"})[0]["login"], "foo_1")

    def test_clamps(self):
        c, e = T.validate_channel({"login": "abc", "chunk_s": 5, "min_score": 500, "max_clips": 0})
        self.assertEqual(len(e), 3)
        c, e = T.validate_channel({"login": "abc", "aspects": ["9:16", "bad"], "reframe": "zzz"})
        self.assertTrue(e)
        c, e = T.validate_channel({"login": "abc"})
        self.assertEqual((c["chunk_s"], c["permission"], c["enabled"]), (600, False, True))


class WatchlistPersist(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "twitch", "watchlist.json")
            w = T.Watchlist(p)
            self.assertEqual(w.add({"login": "Foo", "chunk_s": 120, "permission": True})[1], [])
            self.assertTrue(w.add({"login": "foo"})[1])  # duplicate
            self.assertEqual(w.update("foo", {"min_score": 80})[0]["min_score"], 80)
            self.assertEqual(w.update("foo", {"min_score": 80})[0]["chunk_s"], 120)
            self.assertTrue(w.set_settings({"poll_s": 5})[1])  # below clamp
            self.assertEqual(w.set_settings({"keep_raw": True, "poll_s": 30})[0]["poll_s"], 30)
            w2 = T.Watchlist(p)
            self.assertEqual(w2.channels["foo"]["chunk_s"], 120)
            self.assertTrue(w2.settings["keep_raw"])
            self.assertTrue(w2.remove("foo"))
            self.assertEqual(T.Watchlist(p).channels, {})


def burst(t0, start, n, text="LUL"):
    return [(t0 + start + i * (5.0 / n), text) for i in range(n)]


class ChatSignal(unittest.TestCase):
    def test_spike_detect_and_shift(self):
        t0 = 1000.0
        msgs = [(t0 + s, "hello there") for s in range(0, 300, 5)]  # quiet baseline
        msgs += burst(t0, 200, 40)  # hype burst at 200-205
        pk = T.chat_peaks(msgs, t0, 300)
        self.assertEqual(len(pk), 1)
        self.assertTrue(200 <= pk[0]["time"] <= 206)
        m = T.shift_peaks(pk, shift=8)[0]
        self.assertAlmostEqual(m["time"], pk[0]["time"] - 8)
        self.assertEqual(m["win_start"], pk[0]["time"] - 15)
        self.assertEqual(m["win_end"], pk[0]["time"] - 3)

    def test_quiet_chat_no_peaks_and_edges(self):
        self.assertEqual(T.chat_peaks([(i * 4.0, "hi") for i in range(60)], 0.0, 240), [])
        self.assertEqual(T.chat_peaks([], 0.0, 100), [])
        self.assertEqual(T.chat_peaks([(1, "x")], 0.0, 2), [])
        self.assertEqual(T.shift_peaks([{"time": 3, "strength": 1}])[0]["time"], 0.0)

    def test_hype_weight_and_parse(self):
        self.assertGreater(T.hype_weight("KEKW"), T.hype_weight("hello"))
        self.assertGreater(T.hype_weight("clip it"), T.hype_weight("LUL"))
        line = "@badge=1;x=y :nick!nick@nick.tmi.twitch.tv PRIVMSG #chan :LUL LUL so good"
        self.assertEqual(T.parse_privmsg(line), "LUL LUL so good")
        self.assertIsNone(T.parse_privmsg(":tmi.twitch.tv 001 justinfan1 :Welcome"))

    def test_detect_boost_and_candidates(self):
        moments = T.shift_peaks([{"time": 100.0, "strength": 1.0}])
        clips = [{"start": 80, "end": 110, "score": 70, "reason": "x"}, {"start": 300, "end": 330, "score": 70}]
        boost_by_chat(clips, moments)
        self.assertEqual(clips[0]["score"], 75)  # chat only nudges now (+5 at full strength)
        self.assertEqual(clips[1]["score"], 70)
        cc = _chat_clips(moments, [], 600, 18, 60)
        self.assertEqual(cc[0]["source"], "chat")
        self.assertTrue(cc[0]["start"] < 92 < cc[0]["end"])


def C(s, e, score, f="01_a.mp4"):
    return {"abs_start": s, "abs_end": e, "score": score, "file": f}


class Dedupe(unittest.TestCase):
    def test_overlap_duplicate_higher_score_wins(self):
        old = [C(500, 530, 70)]
        added, removed = T.merge_clips(old, [C(510, 540, 90, "02_b.mp4")])  # boundary moment seen twice
        self.assertEqual([a["score"] for a in added], [90])
        self.assertEqual(removed, old)
        added, removed = T.merge_clips(old, [C(510, 540, 60)])
        self.assertEqual((added, removed), ([], []))

    def test_distinct_added_and_cap(self):
        old = [C(0, 30, 80)]
        added, _ = T.merge_clips(old, [C(100, 130, 70), C(200, 230, 90), C(300, 330, 60)], cap=3)
        self.assertEqual([a["score"] for a in added], [90, 70])  # best first, cap 3 total
        added, _ = T.merge_clips(old, [C(25, 55, 70)])  # <50% overlap is not a duplicate
        self.assertEqual(len(added), 1)


class Guard(unittest.TestCase):
    def test_disk_guard_hysteresis(self):
        g = T.DiskGuard(margin=1.0)
        self.assertFalse(g.check(20, 15))
        self.assertTrue(g.check(14.9, 15))
        self.assertTrue(g.check(15.5, 15))  # still paused until margin
        self.assertFalse(g.check(16.0, 15))
        self.assertFalse(g.check(15.0, 15))


class Fairness(unittest.TestCase):
    def test_alternates_between_channels(self):
        q = T.FairQueue()
        for i in range(3):
            q.push("a", ("sa", f"a{i}"))
        for i in range(2):
            q.push("b", ("sb", f"b{i}"))
        self.assertEqual([it[1] for _, it in q.order()], ["a0", "b0", "a1", "b1", "a2"])
        got = [q.pop()[1][1] for _ in range(5)]
        self.assertEqual(got, ["a0", "b0", "a1", "b1", "a2"])
        self.assertIsNone(q.pop())
        q.push("a", ("sa", "a9"))
        q.push("b", ("sb", "b9"))
        self.assertEqual(q.pop()[1][1], "b9")  # a was served most recently, so b goes first


# ---------- manager with mocked network / recorder / pipeline ----------
class FakeRec:
    def __init__(self, pattern, nchunks):
        self.up, self.pids = True, [1, 2]
        for i in range(nchunks):
            with open(pattern % i, "wb") as f:
                f.write(b"x" * 10)

    def alive(self):
        return self.up

    def stop(self):
        self.up = False


class FakeChat:
    count = 0

    def stop(self):
        pass


def _touch(path, data=b"t"):
    with open(path, "wb") as f:
        f.write(data)
    return True


class Harness:
    def __init__(self, root, nchunks=2):
        self.now = 1_000_000.0
        self.live = {"foo": {"viewers": 5, "title": "t", "game": "g"}}
        self.recs, self.processed, self.nchunks, self.free = [], [], nchunks, 100.0
        d = LW.Deps()
        d.live_check = lambda login: self.live.get(login)
        d.start_recorder = lambda login, q, pat, cs: self._rec(pat)
        d.start_chat = lambda login, path: FakeChat()
        d.probe = lambda p: 100.0
        d.tail = lambda src, dst, dur, secs: _touch(dst)
        d.concat = lambda a, b, dst: _touch(dst, b"c")
        d.remux = lambda src, dst: _touch(dst, b"m")
        self.spans = []
        d.span = lambda src, dst, start, dur: self.spans.append((src, start, dur)) or _touch(dst)
        d.free_gb = lambda p: self.free
        d.process = self._process
        d.package = None
        self.m = LW.Manager(os.path.join(root, "tw"), os.path.join(root, "jobs"), d, clock=lambda: self.now)
        os.makedirs(self.m.jobs_dir, exist_ok=True)

    def _rec(self, pattern):
        r = FakeRec(pattern, self.nchunks)
        self.recs.append(r)
        return r

    def _process(self, spec):
        self.processed.append(spec)
        jd = os.path.join(self.m.jobs_dir, f"job{len(self.processed)}")
        os.makedirs(jd)
        for fn in ("01_score80_x.mp4", "01_score80_x.jpg", "transcript.json"):
            _touch(jd + "/" + fn, b"{}")
        start = 10.0 + 1000 * len(self.processed)  # distinct moments per chunk
        return {"ok": True, "outdir": jd, "clips": [{
            "start": start, "end": start + 30, "score": 80, "file": "01_score80_x.mp4",
            "files": {"9:16": "01_score80_x.mp4"}, "base": "01_score80_x"}]}

    def tick(self, adv=80):
        self.now += adv
        self.m.tick(self.now)


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.h = Harness(self.tmp.name)
        self.m = self.h.m
        self.m.wl.add({"login": "foo", "chunk_s": 120})

    def tearDown(self):
        self.tmp.cleanup()

    def test_session_named_after_first_stream_title(self):
        h, m = self.h, self.m
        h.live["foo"]["title"] = "Road to Radiant  day 3"
        h.tick()
        s = m.sessions[m.active["foo"]]
        day = s["title"][-11:-1]
        self.assertEqual(s["title"], f"Road to Radiant day 3 (foo, {day})")
        h.live["foo"]["title"] = "changed mid stream"
        h.tick()
        self.assertEqual(s["stream_title"], "Road to Radiant day 3")
        meta = json.load(open(os.path.join(m.project_dir(s), "meta.json")))
        self.assertEqual((meta["stream_title"], meta["title"]), (s["stream_title"], s["title"]))

    def test_full_cycle_and_cleanup(self):
        h, m = self.h, self.m
        h.tick()
        sid = m.active["foo"]
        self.assertTrue(m.session_view(m.sessions[sid])["recording"])
        h.tick()  # chunk 0 complete, chunk 1 still being written
        self.assertEqual([c["name"] for c in m.sessions[sid]["chunks"]], ["r1_0000.ts"])
        self.assertEqual(m.queue.order()[0][1], (sid, "r1_0000.ts"))
        m.process_chunk(*m.queue.pop()[1])
        raw = os.path.join(m.sdir(sid), "raw")
        self.assertFalse(os.path.exists(os.path.join(raw, "r1_0000.ts")))  # raw deleted after success
        self.assertEqual(m.sessions[sid]["clip_count"], 1)
        pdir = m.project_dir(m.sessions[sid])
        self.assertTrue(os.path.exists(os.path.join(pdir, "01_score80_x.mp4")))
        # source span kept (clip 1010-1040 +/- SPAN_PAD s) so the clip can be reframed after the raw chunk is gone
        e = json.load(open(os.path.join(pdir, "clips.json")))[0]
        self.assertEqual(e["span"], {"file": "01_score80_x.span.mp4", "words": "01_score80_x.span.json", "t0": 920.0, "t1": 1130.0})
        self.assertEqual(h.spans[0][1:], (920.0, 210.0))
        self.assertTrue(os.path.exists(os.path.join(pdir, "01_score80_x.span.mp4")))
        h.live.clear()
        h.tick()
        self.assertEqual(m.sessions[sid]["state"], "live")  # one miss is a hiccup
        h.tick()
        h.tick()
        m.process_chunk(*m.queue.pop()[1])
        h.tick()
        self.assertEqual(m.sessions[sid]["state"], "done")
        self.assertNotIn("foo", m.active)
        # 2nd chunk used the previous chunk's tail (overlap), and its clip got renumbered 02_
        self.assertTrue(h.processed[1]["input"].endswith("proc_r1_0001.mp4"))  # tail+chunk, remuxed to mp4
        meta = json.load(open(os.path.join(pdir, "meta.json")))
        self.assertEqual((meta["status"], meta["clip_count"]), ("done", 2))
        self.assertTrue(os.path.exists(os.path.join(pdir, "02_score80_x.mp4")))
        self.assertFalse([f for f in os.listdir(raw) if f.startswith(("tail_", "proc_", "peaks_"))])

    def test_keep_raw(self):
        self.m.wl.set_settings({"keep_raw": True})
        self.h.tick()
        self.h.tick()
        sid = self.m.active["foo"]
        self.m.process_chunk(*self.m.queue.pop()[1])
        self.assertTrue(os.path.exists(os.path.join(self.m.sdir(sid), "raw", "r1_0000.ts")))

    def test_max_concurrent_recordings(self):
        for n in ("bar", "baz"):
            self.m.wl.add({"login": n})
            self.h.live[n] = {"viewers": 1}
        self.h.tick()
        self.assertEqual(len(self.m.active), 2)  # two slots only
        self.m.wl.set_settings({"max_concurrent_recordings": 3})
        self.h.tick()
        self.assertEqual(len(self.m.active), 3)

    def test_disk_guard_pauses_and_warns(self):
        self.h.tick()
        sid = self.m.active["foo"]
        self.h.free = 5.0
        self.h.tick()
        v = self.m.session_view(self.m.sessions[sid])
        self.assertFalse(v["recording"])
        self.assertIn("paused", v["warn"])
        self.assertTrue(self.m.status()["disk"]["paused"])
        self.h.free = 50.0
        self.h.tick(80)
        self.h.tick(80)
        self.assertTrue(self.m.session_view(self.m.sessions[sid])["recording"])
        self.assertEqual(self.m.sessions[sid]["run"], 2)

    def test_recorder_crash_retries(self):
        self.h.tick()
        sid = self.m.active["foo"]
        self.h.recs[0].up = False
        self.h.tick(5)
        self.assertFalse(self.m.session_view(self.m.sessions[sid])["recording"])
        self.h.tick(30)
        self.assertTrue(self.m.session_view(self.m.sessions[sid])["recording"])
        self.assertEqual(len(self.h.recs), 2)

    def test_stop_button_and_no_restart(self):
        self.h.tick()
        sid = self.m.active["foo"]
        self.assertTrue(self.m.stop_session(sid))
        self.h.tick()
        self.h.tick()
        self.assertEqual(self.m.sessions[sid]["state"], "finishing")  # draining its chunks
        self.assertFalse(self.h.recs[0].up)
        self.assertEqual(len(self.h.recs), 1)  # channel still live but not re-recorded

    def test_restart_resume_no_rework(self):
        h, m = self.h, self.m
        h.tick()
        h.tick()
        sid = m.active["foo"]
        m.process_chunk(*m.queue.pop()[1])  # chunk 0 done
        m.sessions[sid]["chunks"].append({"name": "r1_0005.ts", "run": 1, "idx": 5, "epoch": 0, "dur": 50,
                                          "status": "processing", "clips": 0, "tail": ""})
        _touch(os.path.join(m.sdir(sid), "raw", "r1_0005.ts"), b"x")
        m.save(m.sessions[sid])
        h2 = Harness(self.tmp.name)  # "restart": new manager over the same dirs
        h2.live = {"foo": {"viewers": 1}}
        m2 = h2.m
        m2.resume()
        self.assertEqual(m2.active["foo"], sid)
        statuses = {c["name"]: c["status"] for c in m2.sessions[sid]["chunks"]}
        self.assertEqual(statuses["r1_0000.ts"], "done")
        queued = [it for _, it in m2.queue.order()]
        self.assertIn((sid, "r1_0005.ts"), queued)  # interrupted chunk is redone
        self.assertNotIn((sid, "r1_0000.ts"), queued)  # processed chunk is not
        h2.now = h.now
        h2.tick()
        self.assertEqual(m2.sessions[sid]["run"], 2)  # recording resumes as a new run of the same session
        self.assertEqual(len(m2.active), 1)

    def test_offline_after_restart_finishes(self):
        h, m = self.h, self.m
        h.tick()
        sid = m.active["foo"]
        h2 = Harness(self.tmp.name)
        h2.live = {}
        h2.m.resume()
        h2.tick()
        h2.tick()
        self.assertEqual(h2.m.sessions[sid]["state"], "finishing")
        while (it := h2.m.queue.pop()):
            h2.m.process_chunk(*it[1])
        h2.tick()
        self.assertEqual(h2.m.sessions[sid]["state"], "done")

    def test_session_end_hook_fires_once_with_clips(self):
        h, m = self.h, self.m
        calls = []
        m.d.after_session = calls.append
        h.tick()
        sid = m.active["foo"]
        h.tick()
        m.process_chunk(*m.queue.pop()[1])
        h.live.clear()
        for _ in range(4):
            h.tick()
            while (it := m.queue.pop()):
                m.process_chunk(*it[1])
        self.assertEqual(m.sessions[sid]["state"], "done")
        self.assertEqual(calls, [m.sessions[sid]["project_id"]])

    def test_top_for_storyline(self):
        sp = {"file": "x.span.mp4"}
        clips = [{"file": "a.mp4", "score": 80, "span": sp}, {"file": "b.mp4", "score": 95, "span": sp},
                 {"file": "c.mp4", "score": 99},                                 # no footage kept
                 {"file": "d.mp4", "score": 90, "span": sp, "version": 2},      # edited version
                 {"file": "e.mp4", "score": 85, "span": sp},
                 {"file": "f.mp4", "score": 70, "span": sp, "storyline": True, "storyline_of": "e.mp4"}]
        self.assertEqual([c["file"] for c in LW.top_for_storyline(clips, 3)], ["b.mp4", "a.mp4"])  # e already has one
        self.assertEqual(LW.top_for_storyline(clips, 0), [])

    def test_short_chunk_skipped(self):
        h, m = self.h, self.m
        m.d.probe = lambda p: 1.0
        h.tick()
        sid = m.active["foo"]
        m._stop_recorder(sid)
        m._discover_chunks(m.sessions[sid], {"rec": None})
        self.assertTrue(m.sessions[sid]["chunks"])
        self.assertTrue(all(c["status"] == "skipped" for c in m.sessions[sid]["chunks"]))
        self.assertEqual(m.queue.order(), [])


if __name__ == "__main__":
    unittest.main()


class LiveApi(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from web import server
        self.server, self.tmp = server, tempfile.TemporaryDirectory()
        self.old = (server.TWITCH_DIR, server.LIVE, server.JOBS_DIR)
        server.TWITCH_DIR, server.LIVE = __import__("pathlib").Path(self.tmp.name) / "tw", None
        server.JOBS_DIR = __import__("pathlib").Path(self.tmp.name) / "jobs"
        server.JOBS_DIR.mkdir()
        self.c = TestClient(server.app)  # no lifespan: watcher thread is not started

    def tearDown(self):
        self.server.TWITCH_DIR, self.server.LIVE, self.server.JOBS_DIR = self.old
        self.tmp.cleanup()

    def test_crud_and_guards(self):
        r = self.c.post("/api/live/channels", json={"login": "../x"})
        self.assertEqual(r.status_code, 400)
        r = self.c.post("/api/live/channels", json={"login": "Some_Chan", "chunk_s": 120})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.c.post("/api/live/channels", json={"login": "some_chan"}).status_code, 400)
        r = self.c.get("/api/live").json()
        self.assertEqual([c["login"] for c in r["channels"]], ["some_chan"])
        self.assertFalse(r["channels"][0]["permission"])
        self.assertEqual(self.c.put("/api/live/channels/some_chan", json={"permission": True}).json()["permission"], True)
        self.assertEqual(self.c.put("/api/live/channels/nope", json={}).status_code, 404)
        self.assertEqual(self.c.put("/api/live/settings", json={"poll_s": 1}).status_code, 400)
        self.assertEqual(self.c.get("/api/live/sessions/..%2f..").status_code, 404)
        self.assertEqual(self.c.post("/api/live/sessions/nope/stop").status_code, 404)
        self.assertEqual(self.c.delete("/api/live/channels/some_chan").status_code, 200)
        self.assertEqual(self.c.get("/api/live/sessions").json(), [])

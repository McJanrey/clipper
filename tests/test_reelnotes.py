import os
import tempfile
import unittest

from clipper import reelnotes as RN


def done(url, tool="", what="w", how="", claim="", kind="tool", teaser=False, uploader="up", exported=False):
    return {"id": url[-4:], "url": url, "status": "done", "tool": tool, "what": what, "how": how,
            "claim": claim, "kind": kind, "teaser": teaser, "uploader": uploader, "exported": exported}


class FakeDeps:
    def __init__(self, fail=(), no_audio=False, bad_llm=False):
        self.calls, self.pauses = [], 0
        self.fail, self.no_audio, self.bad_llm = set(fail), no_audio, bad_llm

    def meta(self, url):
        self.calls.append(url)
        if url in self.fail:
            raise RuntimeError("private post")
        return {"uploader": "bob", "likes": 5, "duration": None, "caption": "cap " + url}

    def transcribe(self, url):
        if self.no_audio:
            raise RuntimeError("no audio")
        return "spoken"

    def digest(self, caption, transcript):
        if self.bad_llm:
            raise RuntimeError("ollama down")
        return {"tool": "Foo-Bar", "what": "does x", "kind": "tool"}

    def pause(self):
        self.pauses += 1


class Links(unittest.TestCase):
    def test_filter_and_dedupe(self):
        text = ("https://www.tiktok.com/@a/video/1?lang=en  https://vt.tiktok.com/ZS1/\n"
                "https://www.instagram.com/reel/AbC/?igsh=x, https://youtube.com/shorts/xyz https://youtu.be/q1 "
                "https://www.youtube.com/watch?v=1 https://evil-tiktok.com/x https://example.com/a ftp://tiktok.com/a "
                "https://tiktok.com/@a/video/1 https://instagram.com/ notalink")
        got = RN.filter_links(text)
        self.assertEqual(got, ["https://tiktok.com/@a/video/1", "https://vt.tiktok.com/ZS1",
                               "https://instagram.com/reel/AbC", "https://youtube.com/shorts/xyz", "https://youtu.be/q1"])

    def test_existing_and_limit(self):
        self.assertEqual(RN.filter_links("https://youtu.be/a https://youtu.be/b", ["https://www.youtu.be/a/"]), ["https://youtu.be/b"])
        many = " ".join(f"https://youtu.be/{i}" for i in range(300))
        self.assertEqual(len(RN.filter_links(many)), 200)


class Digest(unittest.TestCase):
    def test_bad_inputs(self):
        for raw in (None, "garbage", [], {}):
            d = RN.clean_digest(raw, "my  caption")
            self.assertEqual((d["kind"], d["teaser"], d["tool"], d["what"]), ("other", False, "", "my caption"))

    def test_clean(self):
        d = RN.clean_digest({"tool": " X ", "what": 5, "kind": "TOOL", "teaser": "true", "claim": "c" * 999})
        self.assertEqual((d["tool"], d["what"], d["kind"], d["teaser"], len(d["claim"])), ("X", "", "tool", True, 300))
        self.assertEqual(RN.clean_digest({"kind": "weird"})["kind"], "other")


class Merge(unittest.TestCase):
    def test_merge_by_tool(self):
        rows = [done("https://a/1", tool="Foo-Bar"), done("https://a/2", tool="foo bar"), done("https://a/3", tool=""),
                done("https://a/4", tool=""), {**done("https://a/5", tool="foobar"), "status": "queued"}]
        g = RN.group_notes(rows)
        self.assertEqual([len(x) for x in g], [2, 1, 1])


class Export(unittest.TestCase):
    def test_format(self):
        rows = [done("https://a/1", tool="Foo", what="does x", how="npm i foo", claim="fast", teaser=True),
                done("https://a/2", tool="foo", teaser=True),
                done("https://a/3", tool="", what="meh", kind="promo"),
                done("https://a/4", tool="", what="trick", claim="do y", kind="trick", uploader="amy")]
        text, groups = RN.export_text(rows)
        lines = text.splitlines()
        self.assertEqual(lines[0], "Reel notes: 2 notes from 3 reels (1 skipped as noise)")
        self.assertEqual(lines[1], "- Foo: does x; fast | how: npm i foo [teaser] (https://a/1, +1 more)")
        self.assertEqual(lines[2], "- amy: trick; do y (https://a/4)")
        self.assertEqual(len(groups), 2)

    def test_line_is_short(self):
        long_what = " ".join(f"w{i}" for i in range(40))
        g = [done("https://a/1", tool="Foo", what=long_what, how=" ".join(f"h{i}" for i in range(30)), claim="x y")]
        line = RN.export_line(g)
        what_part, how_part = line.split(" | how: ")
        self.assertEqual(len(what_part.split(": ", 1)[1].split()), 18)
        self.assertEqual(len(how_part.split(" (")[0].split()), 12)
        # a claim that repeats the description is dropped; the uploader is not shown when a tool is known
        g = [done("https://a/2", tool="Foo", what="Turns notes into slides fast", claim="turns notes into slides", uploader="bob")]
        self.assertEqual(RN.export_line(g), "- Foo: Turns notes into slides fast (https://a/2)")

    def test_ready_gate_runs_before_each_note(self):
        with tempfile.TemporaryDirectory() as d:
            s = RN.Store(d)
            s.add(["https://youtu.be/a", "https://youtu.be/b"])
            deps = FakeDeps()
            gate = []
            deps.ready = lambda: gate.append(len(s.load()) and [r["status"] for r in s.load()].count("queued"))
            RN.Worker(s, deps).run_pending()
            self.assertEqual(gate, [2, 1])  # notes still queued while the gate waits

    def test_only_new_marks_exported(self):
        with tempfile.TemporaryDirectory() as d:
            s = RN.Store(d)
            s.add(["https://youtu.be/a", "https://youtu.be/b"])
            w = RN.Worker(s, FakeDeps())
            w.run_pending()
            t1, n1 = s.export(True)
            self.assertEqual(n1, 1)  # both reels share tool Foo-Bar, one merged note
            self.assertTrue(all(r["exported"] for r in s.load()))
            t2, n2 = s.export(True)
            self.assertEqual(n2, 0)
            self.assertEqual(s.export(False)[1], 1)  # "all" still lists it
            self.assertIn("+1 more", t1)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = RN.Store(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_order_pause_and_failure(self):
        urls = ["https://youtu.be/a", "https://youtu.be/b", "https://youtu.be/c"]
        self.assertEqual(self.store.add(urls), 3)
        self.assertEqual(self.store.add(urls), 0)
        d = FakeDeps(fail={"https://youtu.be/b"})
        RN.Worker(self.store, d).run_pending()
        self.assertEqual(d.calls, urls)
        self.assertEqual(d.pauses, 2)  # between links, not after the last
        rows = self.store.load()
        self.assertEqual([r["status"] for r in rows], ["done", "failed", "done"])
        self.assertEqual(rows[1]["error"], "private post")
        self.assertEqual((rows[0]["uploader"], rows[0]["tool"], rows[0]["transcript"]), ("bob", "Foo-Bar", "spoken"))

    def test_caption_only_fallbacks(self):
        self.store.add(["https://instagram.com/p/x"])
        RN.Worker(self.store, FakeDeps(no_audio=True, bad_llm=True)).run_pending()
        r = self.store.load()[0]
        self.assertEqual((r["status"], r["transcript"], r["kind"], r["tool"]), ("done", "", "other", ""))
        self.assertEqual(r["what"], "cap https://instagram.com/p/x")

    def test_delete_and_requeue(self):
        self.store.add(["https://youtu.be/a"])
        rid = self.store.load()[0]["id"]
        self.store.update(rid, status="working")
        self.store.requeue_stale()
        self.assertEqual(self.store.load()[0]["status"], "queued")
        self.assertTrue(self.store.delete(rid))
        self.assertFalse(self.store.delete(rid))
        self.assertTrue(os.path.exists(self.store.path))


if __name__ == "__main__":
    unittest.main()


class Eta(unittest.TestCase):
    def test_eta(self):
        from clipper import reelnotes as RN
        rows = [{"status": "done", "started": 10, "finished": 50}, {"status": "done", "started": 100, "finished": 160},
                {"status": "working"}, {"status": "queued"}, {"status": "queued"}]
        self.assertEqual(RN.eta(rows, pause_s=0), 150)  # avg 50 s x 3 left
        self.assertEqual(RN.eta([{"status": "queued"}], pause_s=0), 60)  # no history: default
        self.assertIsNone(RN.eta([{"status": "done"}]))

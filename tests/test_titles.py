import json
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import fetch as F  # noqa: E402
from clipper import projects as P  # noqa: E402
from clipper import sources as S  # noqa: E402


def mk(base, pid, **meta):
    d = os.path.join(base, pid)
    os.makedirs(d)
    json.dump(meta, open(os.path.join(d, "meta.json"), "w"))
    return os.path.join(d, "meta.json")


def title(p):
    return json.load(open(p))["title"]


class Backfill(unittest.TestCase):
    def test_unnamed(self):
        for t in ("watch?v=dbdViHU_CBA", "https://youtu.be/x", "dbdViHU_CBA", ""):
            self.assertTrue(P.unnamed(t), t)
        for t in ("Minecraft speedrun", "Minecraft", "clip.mp4"):
            self.assertFalse(P.unnamed(t), t)

    def test_backfill_idempotent_and_ignores_failures(self):
        with tempfile.TemporaryDirectory() as d:
            a = mk(d, "a", source="https://youtube.com/watch?v=dbdViHU_CBA", title="watch?v=dbdViHU_CBA")
            b = mk(d, "b", source="https://youtube.com/watch?v=zzzzzzzzzzz", title="Already nice")
            c = mk(d, "c", mode="live", source="https://twitch.tv/foo", title="foo live 2026-12-09", stream_title="Big Day",
                   uploader="foo", created=1796000000)
            e = mk(d, "e", mode="live", source="https://twitch.tv/foo", title="foo live 2026-12-09")
            calls = []

            def run(cmd, **kw):
                calls.append(cmd)
                return SimpleNamespace(returncode=0, stdout="Real Video Title\n")
            self.assertEqual(P.backfill_titles(d, run=run), 2)
            self.assertEqual(title(a), "Real Video Title")
            self.assertTrue(json.load(open(a))["title_fixed"])
            self.assertTrue(title(c).startswith("Big Day (foo, 20"))
            self.assertEqual((title(b), title(e)), ("Already nice", "foo live 2026-12-09"))
            self.assertEqual(P.backfill_titles(d, run=run), 0)  # marked, not asked again
            self.assertEqual(len(calls), 1)

    def test_failed_lookup_leaves_title(self):
        with tempfile.TemporaryDirectory() as d:
            a = mk(d, "a", source="https://youtube.com/watch?v=dbdViHU_CBA", title="watch?v=dbdViHU_CBA")

            def boom(cmd, **kw):
                raise subprocess.TimeoutExpired(cmd, 30)
            self.assertEqual(P.backfill_titles(d, run=boom), 0)
            self.assertEqual(title(a), "watch?v=dbdViHU_CBA")
            self.assertNotIn("title_fixed", json.load(open(a)))


class DownloadTitle(unittest.TestCase):
    def test_title_of_reads_info_json(self):
        with tempfile.TemporaryDirectory() as d:
            v = os.path.join(d, "abc.mp4")
            self.assertEqual(F.title_of(v), "")
            json.dump({"title": "  A  real\ttitle "}, open(os.path.join(d, "abc.info.json"), "w"))
            self.assertEqual(F.title_of(v), "A real title")


class SourceVoice(unittest.TestCase):
    def test_update_without_voice_keeps_flag(self):
        with tempfile.TemporaryDirectory() as d:
            p, _ = S.create_profile(d, {"name": "X", "voice": False})
            q, e = S.update_profile(d, p["slug"], {"name": "X"})
            self.assertEqual((e, q["voice"]), ([], False))
            q, _ = S.update_profile(d, p["slug"], {"name": "X", "voice": True})
            self.assertTrue(q["voice"])


if __name__ == "__main__":
    unittest.main()

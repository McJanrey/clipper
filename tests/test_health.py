import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402
from clipper import pick as PK  # noqa: E402
from clipper import report as REPORT  # noqa: E402
from web import server  # noqa: E402

MODELS = set(PK.required_models())


class LlmProblem(unittest.TestCase):
    def test_reasons(self):
        with mock.patch.object(PK, "ensure_ollama", lambda: False), mock.patch.object(PK, "ollama_models", lambda timeout=3: None):
            self.assertEqual(PK.llm_problem(), "Ollama is not running")
        have = MODELS - {PK.TITLE_MODEL}
        with mock.patch.object(PK, "ollama_models", lambda timeout=3: have):
            self.assertEqual(PK.llm_problem(), f"Model {PK.TITLE_MODEL} is missing: run ollama pull {PK.TITLE_MODEL}")
        with mock.patch.object(PK, "ollama_models", lambda timeout=3: MODELS):
            self.assertEqual(PK.llm_problem(), "")


class Gate(unittest.TestCase):
    def test_waits_then_resumes_without_failing_the_job(self):
        answers = iter(["Ollama is not running", "Ollama is not running", ""])
        seen, job = [], {"status": "running", "stage": "Queued"}

        def problem():
            why = next(answers)
            seen.append(dict(server.BLOCK))
            return why
        with mock.patch.object(PK, "llm_problem", problem), mock.patch.object(server, "BLOCK_RETRY_S", 0.01):
            server._llm_gate(job)
        self.assertEqual(seen[1]["reason"], "Ollama is not running")  # published while waiting
        self.assertEqual(server.BLOCK["reason"], "")  # cleared on resume
        self.assertEqual(job["status"], "running")  # never marked failed
        self.assertEqual(TestClient(server.app).get("/api/blocked").json()["reason"], "")


class Health(unittest.TestCase):
    def test_endpoint_lists_checks(self):
        server._CACHE.clear()
        yt = {"connected": False, "can_upload": False, "channel": None}
        with mock.patch.object(PK, "ollama_models", lambda timeout=3: None), mock.patch.object(server.VO, "available", lambda: False), \
                mock.patch.object(server.YTS, "status", lambda: yt):
            d = TestClient(server.app).get("/api/health").json()
        by = {c["name"]: c for c in d["checks"]}
        self.assertFalse(by["Ollama"]["ok"])
        self.assertIn("ollama.com", by["Ollama"]["fix"])
        self.assertFalse(by[f"Model {PK.TITLE_MODEL}"]["ok"])
        for k in ("ffmpeg", "streamlink", "yt-dlp", "Kokoro voice", "YouTube upload", "Failed projects (24 h)", "Free disk (clips drive)"):
            self.assertIn(k, by)
        self.assertTrue(all({"name", "ok", "detail", "fix"} <= set(c) for c in d["checks"]))
        server._CACHE.clear()

    def test_stale_timer_is_red(self):
        from clipper import health as H
        now = 10_000.0
        out = H._timer("Auto-post timer", {"alive": True, "last": now - 7300, "every": 3600}, now)
        self.assertFalse(out["ok"])
        self.assertTrue(H._timer("Auto-post timer", {"alive": True, "last": now - 3000, "every": 3600}, now)["ok"])
        self.assertFalse(H._timer("x", {"alive": False, "last": now, "every": 60}, now)["ok"])


class Report(unittest.TestCase):
    def test_build_and_markdown(self):
        now = datetime(2026, 12, 10, 23, 30, tzinfo=timezone.utc)
        iso = lambda d: (now - d).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        sched = [{"title": "New one", "created": iso(timedelta(hours=2)), "publish_at": iso(-timedelta(hours=5))},
                 {"title": "Old one", "created": iso(timedelta(days=3)), "publish_at": iso(timedelta(days=2))}]
        shorts = [{"id": "a", "title": "Hit", "views": 900, "likes": 5, "at": iso(timedelta(days=2)), "date": "x"},
                  {"id": "b", "title": "Flop", "views": 12, "likes": 0, "at": iso(timedelta(days=1)), "date": "x"},
                  {"id": "c", "title": "Ancient", "views": 5000, "likes": 0, "at": iso(timedelta(days=20)), "date": "x"}]
        projects = [{"id": "p1", "created": (now - timedelta(hours=3)).timestamp(), "status": "done", "clip_count": 4},
                    {"id": "p2", "title": "Broke", "created": (now - timedelta(hours=1)).timestamp(), "status": "failed"},
                    {"id": "p3", "created": (now - timedelta(days=4)).timestamp(), "status": "done", "clip_count": 9}]
        r = REPORT.build(now, sched, shorts, {"a": 61.5}, {"caleb": 1.2}, projects)
        self.assertEqual([u["title"] for u in r["uploads_24h"]], ["New one"])
        self.assertEqual((r["best"]["title"], r["worst"]["title"]), ("Hit", "Flop"))
        self.assertEqual(len(r["shorts_week"]), 2)
        self.assertEqual((r["clips_made"], r["failed"]), (4, ["Broke"]))
        md = REPORT.to_markdown(r)
        self.assertIn("Hit (900 views, 61.5% watched)", md)
        self.assertIn("- caleb: 1.2", md)


if __name__ == "__main__":
    unittest.main()

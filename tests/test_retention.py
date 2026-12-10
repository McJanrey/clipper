import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import retention as R  # noqa: E402

NOW = 2_000_000_000.0
DAY = 86400


def iso(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Plan(unittest.TestCase):
    def test_young_project_untouched(self):
        p = R.plan([{"id": "a", "status": "done", "done_at": NOW - 5 * DAY, "clips": ["1.mp4"]}], [], NOW)
        self.assertEqual(p, {"clips": [], "projects": [], "kept": []})

    def test_expired_project_deleted_used_or_not(self):
        p = R.plan([{"id": "a", "status": "done", "done_at": NOW - 31 * DAY, "clips": ["1.mp4", "2.mp4"]}], [], NOW)
        self.assertEqual(p["projects"], ["a"])
        self.assertEqual(p["clips"], [])  # folder goes whole

    def test_published_clip_deleted_at_once_even_if_young(self):
        sched = [{"clip_file": "a/1.mp4", "publish_at": iso(NOW - 60)}]
        p = R.plan([{"id": "a", "status": "done", "done_at": NOW - DAY, "clips": ["1.mp4", "2.mp4"]}], sched, NOW)
        self.assertEqual(p["clips"], [("a", "1.mp4")])
        self.assertEqual(p["projects"], [])

    def test_scheduled_clip_holds_expired_project(self):
        sched = [{"clip_file": "a/1.mp4", "publish_at": iso(NOW + 3600)}]
        p = R.plan([{"id": "a", "status": "done", "done_at": NOW - 40 * DAY, "clips": ["1.mp4", "2.mp4"]}], sched, NOW)
        self.assertEqual(p["projects"], [])
        self.assertEqual(p["clips"], [("a", "2.mp4")])
        self.assertEqual(p["kept"], [("a", "1.mp4")])

    def test_running_and_failed_left_alone(self):
        ps = [{"id": "r", "status": "running", "done_at": None, "clips": ["1.mp4"]},
              {"id": "f", "status": "failed", "done_at": NOW - 90 * DAY, "clips": []}]
        self.assertEqual(R.plan(ps, [], NOW)["projects"], [])

    def test_days_left(self):
        self.assertEqual(R.days_left(NOW - 10 * DAY, NOW), 20)
        self.assertEqual(R.days_left(NOW - 45 * DAY, NOW), 0)
        self.assertIsNone(R.days_left(None, NOW))


class Apply(unittest.TestCase):
    def test_apply_deletes_files_and_logs(self):
        with tempfile.TemporaryDirectory() as d:
            for pid, age in (("old", 40), ("new", 2)):
                pd = os.path.join(d, pid)
                os.makedirs(pd)
                json.dump({"status": "done", "done_at": NOW - age * DAY}, open(os.path.join(pd, "meta.json"), "w"))
                json.dump([{"file": "1.mp4", "base": "1"}], open(os.path.join(pd, "clips.json"), "w"))
                open(os.path.join(pd, "1.mp4"), "w").close()
            sched = [{"clip_file": "new/1.mp4", "publish_at": iso(NOW - 10)}]
            log = os.path.join(d, "retention.log")
            done = R.apply(d, sched, now=NOW, log=log)
            self.assertEqual(done["projects"], ["old"])
            self.assertEqual(done["clips"], ["new/1.mp4"])
            self.assertFalse(os.path.exists(os.path.join(d, "old")))
            self.assertFalse(os.path.exists(os.path.join(d, "new", "1.mp4")))
            self.assertTrue(os.path.exists(os.path.join(d, "new", "meta.json")))
            self.assertTrue(os.path.exists(log))

    def test_done_at_stamped_once(self):
        with tempfile.TemporaryDirectory() as d:
            meta = {"status": "done"}
            json.dump(meta, open(os.path.join(d, "meta.json"), "w"))
            t = R.done_at(d, dict(meta))
            self.assertEqual(json.load(open(os.path.join(d, "meta.json")))["done_at"], t)


if __name__ == "__main__":
    unittest.main()

import hashlib
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient  # noqa: E402
from clipper import updater as U  # noqa: E402
from clipper.version import VERSION  # noqa: E402
from web import server  # noqa: E402

DATA = b"setup-bytes"
SHA = hashlib.sha256(DATA).hexdigest()


def release(tag="v9.0.0", assets=True, digest=True):
    a = [{"name": U.ASSET, "url": "https://api.github.com/a/1", "size": len(DATA),
          "digest": f"sha256:{SHA}" if digest else None}] if assets else []
    return {"tag_name": tag, "body": "## New\n- **Faster** [docs](http://x)", "assets": a}


class Fake:
    def __init__(self, data):
        self.data, self.headers = data, {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def read(self, n=-1):
        d, self.data = self.data, b""
        return d


class Newer(unittest.TestCase):
    def test_cases(self):
        self.assertTrue(U.newer("v1.9.0", "1.8.1"))
        self.assertTrue(U.newer("1.10.0", "1.9.9"))
        self.assertFalse(U.newer("1.8.1", "1.8.1"))
        self.assertFalse(U.newer("1.8.0", "1.8.1"))
        self.assertFalse(U.newer("", "1.0.0"))
        self.assertFalse(U.newer("nightly", "1.0.0"))
        self.assertTrue(U.newer("1.0.0", ""))

    def test_versions_agree(self):
        gui = re.search(r'APP_VERSION = "([^"]+)"', (ROOT / "gui.py").read_text(encoding="utf-8")).group(1)
        iss = re.search(r'#define MyVer "([^"]+)"', (ROOT / "installer.iss").read_text(encoding="utf-8")).group(1)
        self.assertEqual((gui, iss), (VERSION, VERSION))


class Check(unittest.TestCase):
    def setUp(self):
        U._cache.update(t=0.0, info=None)

    def run_check(self, rel=None, exc=None):
        with mock.patch.object(U, "_get_json", side_effect=exc, return_value=rel) as g:
            try:
                return U.check(force=True), g
            except U.UpdateError as e:
                return e, g

    def test_newer(self):
        i, _ = self.run_check(release("v99.0.0"))
        self.assertTrue(i["update"])
        self.assertEqual((i["version"], i["checksum"], i["size"]), ("99.0.0", SHA, len(DATA)))
        self.assertNotIn("**", i["notes"])
        self.assertNotIn("http", i["notes"])

    def test_same_and_older(self):
        self.assertFalse(self.run_check(release("v" + VERSION))[0]["update"])
        self.assertFalse(self.run_check(release("v0.1.0"))[0]["update"])

    def test_no_assets(self):
        i, _ = self.run_check(release("v99.0.0", assets=False))
        self.assertFalse(i["update"])
        self.assertFalse(i["has_installer"])

    def test_api_errors(self):
        for exc in (urllib.error.HTTPError("u", 404, "nf", {}, None), urllib.error.HTTPError("u", 500, "x", {}, None),
                    urllib.error.URLError("down")):
            e, _ = self.run_check(exc=exc)
            self.assertIsInstance(e, U.UpdateError)
            self.assertTrue(str(e))

    def test_cached_for_an_hour(self):
        _, g = self.run_check(release("v99.0.0"))
        U.check()
        self.assertEqual(g.call_count, 1)


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"CLIPPER_INSTALL_DIR": self.tmp.name})
        self.env.start()
        self.old_busy = U.busy
        self.info = {"update": True, "version": "99.0.0", "url": "https://api.github.com/a/1", "checksum": SHA, "size": len(DATA)}

    def tearDown(self):
        U.busy = self.old_busy
        self.env.stop()
        self.tmp.cleanup()

    def test_refused_from_source(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("CLIPPER_INSTALL_DIR")
            with self.assertRaisesRegex(U.UpdateError, "from source"), mock.patch.object(U, "download") as d:
                U.install(self.info)
            d.assert_not_called()

    def test_refused_when_busy(self):
        U.busy = lambda: U.BUSY_MSG
        with self.assertRaisesRegex(U.UpdateError, "live recordings"), mock.patch.object(U, "download") as d:
            U.install(self.info)
        d.assert_not_called()

    def test_checksum_mismatch_aborts(self):
        dest = str(Path(self.tmp.name, "s.exe"))
        with mock.patch("urllib.request.urlopen", return_value=Fake(b"tampered")):
            with self.assertRaisesRegex(U.UpdateError, "doesn't match"):
                U.download("https://x", dest, SHA, len(DATA))
        self.assertEqual(os.listdir(self.tmp.name), [])
        with self.assertRaisesRegex(U.UpdateError, "no checksum"):
            U.download("https://x", dest, None)

    def test_good_download_runs_installer_then_exits(self):
        with mock.patch("urllib.request.urlopen", return_value=Fake(DATA)), \
                mock.patch.object(U.subprocess, "Popen") as p, mock.patch.object(U.threading, "Timer") as t:
            U.install(self.info)
        args = p.call_args[0][0]
        self.assertIn("/SILENT", args)
        self.assertIn("/CLOSEAPPLICATIONS", args)
        t.assert_called_once()

    def test_busy_after_download_keeps_app_running(self):
        calls = iter(["", "Finish or stop the live recordings first"])
        U.busy = lambda: next(calls)
        # token() would shell out to `gh` through the mocked Popen; keep it out of this test
        with mock.patch("urllib.request.urlopen", return_value=Fake(DATA)), \
                mock.patch.object(U, "token", return_value=None), \
                mock.patch.object(U.subprocess, "Popen") as p:
            with self.assertRaises(U.UpdateError):
                U.install(self.info)
        p.assert_not_called()


class Endpoints(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(server.app)
        U._cache.update(t=0.0, info=None)

    def test_version_shape(self):
        with mock.patch.object(U, "_get_json", return_value=release("v99.0.0")):
            d = self.c.get("/api/version?force=true").json()
        self.assertEqual((d["current"], d["latest"], d["update"], d["installed"]), (VERSION, "99.0.0", True, False))
        self.assertIn("from source", d["source_msg"])
        self.assertIn("Faster", d["notes"])

    def test_version_error_is_not_a_500(self):
        with mock.patch.object(U, "_get_json", side_effect=urllib.error.URLError("x")):
            d = self.c.get("/api/version?force=true").json()
        self.assertFalse(d["update"])
        self.assertIn("GitHub", d["error"])

    def test_install_refused_from_source(self):
        r = self.c.post("/api/update/install")
        self.assertEqual(r.status_code, 409)
        self.assertIn("from source", r.json()["errors"][0])

    def test_install_refused_when_busy(self):
        with mock.patch.dict(os.environ, {"CLIPPER_INSTALL_DIR": tempfile.gettempdir()}), \
                mock.patch.dict(server.JOBS, {"zz": {"status": "running"}}):
            r = self.c.post("/api/update/install")
        self.assertEqual(r.status_code, 409)
        self.assertIn("Finish", r.json()["errors"][0])

    def test_progress_shape(self):
        d = self.c.get("/api/update/progress").json()
        self.assertEqual(set(d), {"state", "done", "total", "error"})


if __name__ == "__main__":
    unittest.main()

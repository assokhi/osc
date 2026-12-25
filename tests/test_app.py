"""The app window's server (docs/plan 08, 09): security gate, QR parsing, input checks, pages."""
import contextlib
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from osc import app, cli, config, index

QR1 = ["█" * 9, "█ ▄▄ ▀ █", *(["█▄▀ █ ▄█"] * 9), "▀" * 9]
QR2 = ["█" * 9, "█ ▀▀ ▄ █", *(["█ ▄█▀▄ █"] * 9), "▀" * 9]


class QrTest(unittest.TestCase):
    def test_newest_complete_qr_wins(self):
        head = "WARN: If data exists\nScan QR code with your Telegram app...\n"
        first = head + "\n".join(QR1) + "\n"
        self.assertEqual(app.latest_qr(first), "\n".join(QR1))
        redrawn = first + "\x1b[A" * len(QR1) + "\n".join(QR2) + "\n"
        self.assertEqual(app.latest_qr(redrawn), "\n".join(QR2))
        half_drawn = first + "\x1b[A" * len(QR1) + "\n".join(QR2[:5])
        self.assertEqual(app.latest_qr(half_drawn), "\n".join(QR1), "never show a half-drawn code")
        self.assertEqual(app.latest_qr(head), "")


class HomeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self._tmp.name).resolve()
        for patcher in (mock.patch.dict(os.environ, {"OSC_HOME": str(self.home)}),
                        mock.patch.object(app, "LOCAL", self.home / "local"),
                        mock.patch.object(app.tools, "LOCAL", self.home / "local")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)


class ServerTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.srv = app.serve()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def req(self, method, path, headers=None, body=None):
        c = http.client.HTTPConnection(*self.srv.server_address, timeout=10)
        h = {"Host": self.srv.host, **(headers or {})}
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        try:
            return r.status, r.read()
        finally:
            c.close()

    def test_gate(self):
        t = self.srv.token
        self.assertEqual(self.req("GET", "/")[0], 403, "no token")
        self.assertEqual(self.req("GET", f"/?t={t}x")[0], 403, "wrong token")
        self.assertEqual(self.req("GET", f"/?t={t}", {"Host": "evil.example:80"})[0], 403, "DNS rebinding")
        self.assertEqual(self.req("POST", "/api/upload", {"X-Token": t, "Origin": "https://evil.example"},
                                  {"files": []})[0], 403, "foreign page")
        code, body = self.req("GET", f"/?t={t}")
        self.assertEqual((code, b"<title>osc</title>" in body), (200, True))
        code, body = self.req("GET", "/api/state", {"X-Token": t})
        self.assertEqual(code, 200)
        self.assertIsNone(json.loads(body)["config"], "fresh install: setup runs")

    def test_pages_of_a_folder_from_query_params(self):
        db = index.connect(self.home / "osc.db")
        index.replace_topic(db, 3, "doc", [{"msg_id": i, "folder": "Taxes/2025", "name": f"f{i:03}.pdf", "size": 1}
                                           for i in range(1, 121)] + [{"msg_id": 500, "name": "top.pdf"}])
        code, body = self.req("GET", "/api/docs?folder=Taxes/2025&page=3", {"X-Token": self.srv.token})
        page = json.loads(body)
        self.assertEqual((code, page["pages"], page["total"], len(page["items"])), (200, 3, 120, 20))
        self.assertEqual(page["items"][0]["name"], "f101.pdf")
        top = json.loads(self.req("GET", "/api/docs", {"X-Token": self.srv.token})[1])
        self.assertEqual(([i["name"] for i in top["items"]], top["subfolders"]), (["top.pdf"], ["Taxes"]))

    def test_the_500_files_an_upload_allows_fit_in_a_request(self):
        config.save(42, [{"topic": 3, "name": "Documents", "stream": False}])
        folder = self.home / ("Pictures from the family trip to the mountains " + "x" * 40)
        folder.mkdir()
        files = []
        for i in range(500):
            f = folder / f"IMG_20251224_{i:06}.jpg"
            f.write_bytes(b"x")
            files.append({"path": str(f), "kind": "photo", "folder": ""})
        with mock.patch.object(app.App, "_enqueue"):
            code, answer = self.req("POST", "/api/upload", {"X-Token": self.srv.token}, {"remove_local": False, "files": files})
        self.assertEqual((code, json.loads(answer)), (200, {"ok": True}))

    def test_absurd_numbers_are_not_found_rather_than_an_error(self):
        h, huge = {"X-Token": self.srv.token}, "9" * 30
        for path, want in ((f"/photo/{huge}", 404), (f"/view/{huge}", 404), (f"/api/docs?page={huge}", 200)):
            self.assertEqual(self.req("GET", path, h)[0], want, path)
        self.assertEqual(self.req("POST", "/api/download", h, {"id": int(huge)})[0], 400)



    def test_errors_reach_the_page_as_a_message(self):
        h = {"X-Token": self.srv.token}
        app.LOCAL.mkdir(parents=True)
        self.assertEqual(self.req("GET", "/api/nothing", h)[0], 404)
        self.assertEqual(self.req("GET", "/api/delete", h)[0], 404, "a change needs POST")
        self.assertEqual(self.req("POST", "/api/upload", h, ["not", "an", "object"])[0], 400)
        self.assertEqual(self.req("POST", "/api/move", {**h, "Content-Length": "70000"})[0], 400, "too large")
        self.assertEqual(self.req("POST", "/api/upload", {**h, "Content-Length": str(5 << 20)})[0], 400, "even for uploads")
        code, body = self.req("GET", "/api/movies", h)
        self.assertEqual((code, "finish setup" in json.loads(body)["error"]), (400, True), "no settings yet")
        for error, want, text in ((app.tools.ToolError("tdl failed:\nlogged out"), 502, "logged out"),
                                  (RuntimeError("secret detail"), 500, "Something went wrong")):
            with mock.patch.dict(app.GET, {"/api/state": mock.Mock(side_effect=error)}):
                code, body = self.req("GET", "/api/state", h)
            self.assertEqual((code, text in json.loads(body)["error"]), (want, True))
        self.assertNotIn(b"secret detail", body)
        self.assertIn("secret detail", (app.LOCAL / "app-error.log").read_text(encoding="utf-8"))


class PageTest(unittest.TestCase):
    """ui.html has no build step, so nothing else would notice a typo in it before the window opens."""
    html = app.UI.read_text(encoding="utf-8")

    def test_every_call_the_page_makes_exists(self):
        calls = re.findall(r'\bapi\("(/api/[a-z_/]+)[^"]*"(,?)', self.html)
        self.assertGreater(len(calls), 40, "the pattern is not seeing the calls, check it")
        for path, body in calls:
            self.assertIn(path, app.POST if body else app.GET)
        self.assertEqual({p for p in {*app.GET, *app.POST} if f'"{p}' not in self.html}, set(), "a route nothing calls")

    def test_upload_progress_leaves_the_toolbar_alone(self):
        poll = self.html.split("async function pollUploads", 1)[1].split("const STATE", 1)[0]
        self.assertIn("uploadPill()", poll)
        self.assertNotIn("toolbar()", poll, "redrawn every second, it takes the focus out of the search box")

    def test_questions_and_errors_use_oscs_own_windows(self):
        self.assertEqual(re.findall(r"(?<![\w.])(?:alert|confirm|prompt)\(", self.html), [], "use ask() or oops()")

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_scripts_parse(self):
        scripts = re.findall(r"<script>(.*?)</script>", self.html, re.DOTALL)
        self.assertEqual(len(scripts), 2)
        for js in scripts:
            r = subprocess.run(["node", "--check", "-"], input=js, capture_output=True, text=True, encoding="utf-8", check=False)
            self.assertEqual(r.returncode, 0, r.stderr)


class SignInTest(HomeCase):
    def child(self, code):
        return subprocess.Popen([sys.executable, "-X", "utf8", "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def finish(self, code, last):
        """Sign in with a tdl that runs `code`; the poll once `last` (the end of its output) was read."""
        a = app.App()
        self.assertEqual(a.login_poll(), {"running": False}, "nothing started yet")
        with mock.patch.object(app.tools, "login_qr", side_effect=lambda: self.child(code)) as started:
            a.login({})
        started.assert_called_once_with()
        job, deadline = a.login_job, time.monotonic() + 30
        while (job.running or last not in job.text) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.addCleanup(job.p.stdout.close)
        return a.login_poll()

    def test_qr_then_signed_in(self):
        r = self.finish(f"print({chr(10).join(QR1)!r}); print('Login successfully! ID: 1')", "ID: 1")
        self.assertEqual((r["qr"], r["done"], r["needs_password"], r["error"]), ("\n".join(QR1), True, False, None))

    def test_leaving_the_page_stops_tdl(self):
        a = app.App()
        a.login({"stop": 1})  # nothing to stop
        with mock.patch.object(app.tools, "login_qr", side_effect=lambda: self.child("import time; time.sleep(60)")):
            a.login({})
        self.addCleanup(a.login_job.p.stdout.close)
        self.assertTrue(a.login_poll()["running"])
        a.login({"stop": 1})
        self.assertFalse(a.login_poll()["running"], "it would keep the login file from everything else")

    def test_two_step_password_and_failure(self):
        r = self.finish("print('? Enter 2FA Password:')", "Password:")
        self.assertEqual((r["done"], r["needs_password"], r["error"]), (False, True, None))
        r = self.finish("print('\\x1b[31mError: timed out\\x1b[0m')", "\x1b[0m")
        self.assertEqual((r["done"], r["error"]), (False, "Error: timed out"), "without the colour codes")


class ChecksTest(HomeCase):
    def checks(self, tdl="tdl.exe", skew=0.0, blocked=True):
        with mock.patch.object(app.tools, "tdl_exe", return_value=tdl), mock.patch.object(app, "clock_skew", return_value=skew), \
                mock.patch.object(app.tools, "firewall_blocks", return_value=blocked):
            return {c["id"]: (c["ok"], c["fix"]) for c in app.App().checks()}

    def test_what_is_wrong_and_what_osc_can_fix(self):
        good = (True, False)
        self.assertEqual(self.checks(), {"tdl": good, "clock": good, "firewall": good})
        self.assertEqual(self.checks(skew=-90, blocked=False), {"tdl": good, "clock": (False, True), "firewall": (False, True)})
        self.assertEqual(self.checks(tdl=None, skew=None), {"tdl": (False, False), "clock": (False, False)}, "offline, no tdl")

    def test_clock_skew_is_the_median_of_the_sites_that_answer(self):
        def answer(req, timeout):
            if "microsoft" in req.full_url:
                raise OSError("offline")
            return mock.Mock(headers={"Date": app.email.utils.formatdate(1_790_000_000 - 100, usegmt=True)})
        with mock.patch.object(app.time, "time", return_value=1_790_000_000), \
                mock.patch.object(app.urllib.request, "urlopen", side_effect=answer):
            self.assertEqual(app.clock_skew(), 100)
        with mock.patch.object(app.urllib.request, "urlopen", side_effect=OSError):
            self.assertIsNone(app.clock_skew())


class UploadInputTest(HomeCase):
    def setUp(self):
        super().setUp()
        config.save(42, [{"topic": 3, "name": "Documents", "stream": False}, {"topic": 2, "name": "Movies", "stream": True}])

    def test_upload_input_is_checked(self):
        a = app.App()
        f = self.home / "a.pdf"
        f.write_bytes(b"x")
        for bad in ({"path": "relative.pdf", "kind": "doc"}, {"path": str(self.home / "missing.pdf"), "kind": "doc"},
                    {"path": str(self.home), "kind": "doc"}, {"path": str(f), "kind": "photos"}, "not a dict"):
            with self.assertRaises(ValueError, msg=bad):
                app._job(bad, True)
        (self.home / "empty.txt").write_bytes(b"")
        with self.assertRaises(ValueError):
            app._job({"path": str(self.home / "empty.txt"), "kind": "doc"}, True)
        with self.assertRaises(ValueError):
            a.upload({"files": []})
        job = app._job({"path": str(f), "kind": "doc", "folder": "..\\..\\Windows/ Tax:es "}, True)
        self.assertEqual(job["caption"], "Windows/Tax_es/a.pdf", "no escaping the folder tree, no bad characters")
        movie = self.home / "The.Wolf.Of.Wall.Street.2013.720p.mkv"
        movie.write_bytes(b"v")
        job = app._job({"path": str(movie), "kind": "movie", "title": " The Wolf\nof Wall Street ", "year": 2013}, False)
        self.assertEqual(job["caption"], "The Wolf of Wall Street (2013)\nThe.Wolf.Of.Wall.Street.2013.720p.mkv")
        job = app._job({"path": str(movie), "kind": "movie", "title": "", "year": "2013"}, False)
        self.assertEqual(job["caption"], "The Wolf Of Wall Street\nThe.Wolf.Of.Wall.Street.2013.720p.mkv",
                         "empty title: parsed from the name; a year must be a number")

    def test_one_file_window_at_a_time(self):
        a = app.App()
        with a.picking, self.assertRaises(ValueError):  # a dialog is open: a second click must not queue another
            a.pick({})
        with mock.patch.object(app.tools, "pick_files", return_value=[]) as pick:
            self.assertEqual(a.pick({}), {"files": []})
        pick.assert_called_once_with(None)  # no Edge window known: unowned dialog


class LibraryTest(HomeCase):
    """The Library's folders are topics of the group: picked at setup, added and removed later, Stream on or off."""
    def setUp(self):
        super().setUp()
        self.groups = [{"id": 42, "name": "Files", "topics": [{"id": 1, "title": "General"}, {"id": 2, "title": "Movies"},
                                                              {"id": 3, "title": "Documents"}, {"id": 4, "title": "Series"}]}]
        for patcher in (mock.patch.object(app.tools, "groups", side_effect=lambda *_: self.groups),
                        mock.patch.object(app.App, "refresh", return_value={})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.a = app.App()

    def names(self):
        return [(f["name"], f["stream"]) for f in config.load()["folders"]]

    def test_setup_takes_ticked_topics_of_that_group(self):
        for bad in ({"chat": 42, "folders": []}, {"chat": 7, "folders": [{"topic": 3, "stream": False}]},
                    {"chat": 42, "folders": [{"topic": 9, "stream": False}]},
                    {"chat": 42, "folders": [{"topic": True, "stream": False}]},  # True == 1 (General): not a topic id
                    {"chat": 42, "folders": [{"topic": 3, "stream": "no"}]},
                    {"chat": 42, "folders": [{"topic": 3, "stream": False}, {"topic": 3, "stream": True}]}):
            with self.assertRaises(ValueError, msg=bad):
                self.a.save_group(bad)
        self.a.save_group({"chat": 42, "folders": [{"topic": 3, "stream": False}, {"topic": 2, "stream": True}]})
        self.assertEqual(self.names(), [("Documents", False), ("Movies", True)])

    def test_add_remove_and_names_follow_telegram(self):
        self.a.save_group({"chat": 42, "folders": [{"topic": 3, "stream": False}]})
        self.groups[0]["topics"][2]["title"] = "Papers"  # renamed in the Telegram app
        self.assertEqual([t["title"] for t in self.a.library_topics()["topics"]], ["General", "Movies", "Series"])
        self.assertEqual(self.names(), [("Papers", False)])
        self.a.library_add({"topic": 4, "stream": True})
        for bad in ({"topic": 4}, {"topic": 9}, {"topic": "2"}, {"topic": 2, "stream": 1}):
            with self.assertRaises(ValueError, msg=bad):  # already there, not in the group, not a number, not a bool
                self.a.library_add(bad)
        self.assertEqual(self.names(), [("Papers", False), ("Series", True)])
        db = index.connect(self.home / "osc.db")
        index.replace_topic(db, 4, "movie", [{"msg_id": 7, "name": "Friends.S01E01.mkv"}])
        self.a.library_remove({"topic": 4})
        self.assertEqual((self.names(), index.get(db, 7)), ([("Papers", False)], None), "gone from osc, not Telegram")
        with self.assertRaisesRegex(ValueError, "at least one folder"):
            self.a.library_remove({"topic": 3})

    def test_folders_from_osc_0_10_take_their_topic_names_at_start(self):
        (self.home / "osc.toml").write_text('tg_chat = "42"\ndocs_topic = 3\nmovies_topic = 4\n', encoding="utf-8")
        self.groups[0]["topics"][2]["title"] = "Family files"  # topic 3; topic 4 is "Series"
        self.assertTrue(self.a.account({"fresh": 1})["renamed"])
        self.assertEqual(self.names(), [("Family files", False), ("Series", True)], "not osc's 'Documents' and 'Movies'")
        self.assertFalse(self.a.account({"fresh": 1})["renamed"], "nothing to change the second time")

    def test_only_a_folder_of_videos_can_stream(self):
        self.a.save_group({"chat": 42, "folders": [{"topic": 3, "stream": False}, {"topic": 4, "stream": False}]})
        db = index.connect(self.home / "osc.db")
        index.replace_topic(db, 3, "doc", [{"msg_id": 5, "name": "Clip.mp4"}, {"msg_id": 6, "name": "tax.pdf", "enc": 1}])
        index.replace_topic(db, 4, "doc", [{"msg_id": 8, "name": "Friends.S01E01.mkv"}])  # sent from the Telegram app
        with self.assertRaisesRegex(ValueError, "1 other file"):
            self.a.library_stream({"topic": 3, "stream": True})
        self.a.library_stream({"topic": 4, "stream": True})
        self.assertEqual(self.names(), [("Documents", False), ("Series", True)])
        self.a.library_stream({"topic": 4, "stream": False})  # back to files: always allowed
        self.assertEqual(self.names()[1], ("Series", False))

    def test_pages_show_one_folder(self):
        self.a.save_group({"chat": 42, "folders": [{"topic": 3, "stream": False}, {"topic": 4, "stream": False},
                                                   {"topic": 2, "stream": True}]})
        db = index.connect(self.home / "osc.db")
        index.replace_topic(db, 3, "doc", [{"msg_id": 5, "folder": "Tax", "name": "a.pdf"}])
        index.replace_topic(db, 4, "doc", [{"msg_id": 6, "folder": "Tax", "name": "b.pdf"}])
        self.assertEqual([i["name"] for i in self.a.docs({"folder": "Tax", "topic": "4"})["items"]], ["b.pdf"])
        self.assertEqual(len(self.a.docs({"folder": "Tax"})["items"]), 2, "no topic: every documents folder")
        for bad in ("2", "9", "x"):  # a Stream folder, not in the Library, not a number
            with self.assertRaises(ValueError, msg=bad):
                self.a.docs({"topic": bad})


class ConfigTest(HomeCase):
    def write(self, text):
        (self.home / "osc.toml").write_text(text, encoding="utf-8")

    def test_old_settings_become_two_folders(self):
        self.write('tg_chat = "42"\ndocs_topic = 3\nmovies_topic = 2\n')  # osc 0.10
        self.assertEqual(config.load()["folders"], [{"topic": 3, "name": "Documents", "stream": False},
                                                    {"topic": 2, "name": "Movies", "stream": True}])

    def test_folders_round_trip_and_bad_ones_stop_here(self):
        folders = [{"topic": 5, "name": 'Mom\'s "Films" 🎬\n', "stream": True}, {"topic": 7, "name": "", "stream": False}]
        config.save(42, folders)
        self.assertEqual(config.load()["folders"], [{"topic": 5, "name": 'Mom\'s "Films" 🎬', "stream": True},
                                                    {"topic": 7, "name": "Topic 7", "stream": False}])
        for bad in ([], [folders[0], folders[0]], [{"topic": True, "stream": False}], [{"topic": 0}]):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.save(42, bad)
        for text in ('tg_chat = "42"\nfolders = []\n', 'tg_chat = "42"\n[[folders]]\ntopic = 5\nstream = "yes"\n',
                     'tg_chat = "42"\n[[folders]]\ntopic = 5\n[[folders]]\ntopic = 5\n'):
            self.write(text)
            with self.assertRaises(config.ConfigError, msg=text):
                config.load()

    def test_each_kind_needs_a_folder_that_takes_it(self):
        cfg = {"folders": [{"topic": 5, "name": "Films", "stream": True}]}
        self.assertEqual(config.topic_for(cfg, "series"), 5)
        with self.assertRaisesRegex(ValueError, "Telegram app"):  # no documents folder yet: say where to make one
            config.topic_for(cfg, "photo")

    def test_a_settings_file_in_the_wrong_encoding_is_a_config_error(self):
        (self.home / "osc.toml").write_bytes('tg_chat = "42"\n[[folders]]\ntopic = 3\nname = "Caf\xe9"\n'.encode("cp1252"))
        with self.assertRaisesRegex(config.ConfigError, "UTF-8"):
            config.load()



class CatalogFileTest(HomeCase):
    def test_a_damaged_catalog_is_set_aside_and_starts_empty(self):
        db = self.home / "osc.db"
        noise = b"not a database, just noise " * 200
        db.write_bytes(noise)
        app.App()
        self.assertEqual(index.counts(index.connect(db)), {})
        self.assertEqual((self.home / "osc.db.damaged").read_bytes(), noise)

    def test_damage_deep_in_the_file_is_found_at_start(self):
        path = self.home / "osc.db"
        db = index.connect(path)
        index.replace_topic(db, 3, "doc", [{"msg_id": i, "name": f"file {i}.pdf"} for i in range(2000)])
        db.close()
        data = bytearray(path.read_bytes())
        data[len(data) // 2:len(data) // 2 + 8192] = b"\xff" * 8192  # the header still looks fine
        path.write_bytes(data)
        app.App()
        self.assertEqual(index.counts(index.connect(path)), {})

    def test_a_good_or_a_busy_catalog_is_left_alone(self):
        path = self.home / "osc.db"
        db = index.connect(path)
        index.replace_topic(db, 3, "doc", [{"msg_id": 1, "name": "a.pdf"}])
        app.App()
        self.assertEqual(index.counts(index.connect(path))["doc"]["n"], 1)
        with mock.patch.object(index, "_prepare", side_effect=index.sqlite3.OperationalError("database is locked")), \
                self.assertRaises(index.sqlite3.OperationalError):
            index.connect(path)
        self.assertEqual([p.name for p in self.home.glob("osc.db*")], ["osc.db"])


class DownloadTest(HomeCase):
    def test_download_and_reveal_only_what_they_should(self):
        a = app.App()
        with self.assertRaises(ValueError):
            a.download({"id": 5})  # not in the catalog
        index.replace_topic(index.connect(self.home / "osc.db"), 3, "doc", [{"msg_id": 5, "name": "a.pdf"}])
        with self.assertRaises(ValueError):
            a.download({"id": "5"})  # ids are numbers, as listed
        with self.assertRaises(ValueError):
            a.reveal({"path": __file__})  # outside Downloads

    def test_names_are_safe_and_never_overwrite(self):
        self.assertEqual(app.tools.safe_name(r"..\..\evil.exe", "f"), "evil.exe")
        self.assertEqual(app.tools.safe_name("CON.txt", "f"), "f")
        self.assertEqual(app.tools.safe_name('a:b?"c.pdf. ', "f"), "a_b__c.pdf")
        (self.home / "a.pdf").write_bytes(b"1")
        (self.home / "a (1).pdf").write_bytes(b"2")
        self.assertEqual(app.tools.free_path(self.home, "a.pdf").name, "a (2).pdf")
        self.assertEqual(app.tools.free_path(self.home, "b.pdf").name, "b.pdf")


class TdlTurnsTest(HomeCase):
    def test_second_tdl_call_waits_then_reports_busy(self):
        with app.tools._one_tdl(1), self.assertRaises(app.tools.ToolError) as busy, app.tools._one_tdl(0.6):
            pass
        self.assertIn("busy", str(busy.exception))
        with app.tools._one_tdl(0.6):  # released: the next call gets its turn
            pass


class CliTest(unittest.TestCase):
    def test_osc_opens_the_app_and_uninstall_needs_the_installer(self):
        # Never this Python's own folder: in an installed copy that would start the real uninstaller.
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cli.sys, "executable", str(Path(d) / "python" / "python.exe")), \
                mock.patch.object(cli.subprocess, "Popen") as popen, mock.patch.object(cli.tools, "open_app") as open_app, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main([]), 0)
            self.assertEqual(cli.main(["uninstall"]), 2)
            popen.assert_not_called()
            script = Path(d).resolve() / "uninstall.ps1"
            script.touch()
            self.assertEqual(cli.main(["uninstall"]), 0)
            self.assertEqual(popen.call_args.args[0][-1], str(script))
        open_app.assert_called_once_with()
        self.assertIn("nothing to uninstall", out.getvalue())

"""The app window's server (docs/plan 08, 09): security gate, QR parsing, input checks, pages."""
import contextlib
import http.client
import io
import json
import os
import tempfile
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

    def test_save_group_needs_two_different_topics_of_that_group(self):
        a = app.App()
        groups = [{"id": 42, "name": "Files", "topics": [{"id": 2, "title": "Movies"}, {"id": 3, "title": "Documents"}]}]
        with mock.patch.object(app.tools, "groups", return_value=groups):
            for bad in ({"chat": 42, "docs_topic": 3, "movies_topic": 9}, {"chat": 7, "docs_topic": 3, "movies_topic": 2},
                        {"chat": 42, "docs_topic": 3, "movies_topic": 3}):
                with self.assertRaises(ValueError, msg=bad):
                    a.save_group(bad)
            a.save_group({"chat": 42, "docs_topic": 3, "movies_topic": 2})
        self.assertEqual(config.load(), {"tg_chat": "42", "folders": [{"topic": 3, "name": "Documents", "stream": False},
                                                                      {"topic": 2, "name": "Movies", "stream": True}]})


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
        with mock.patch.object(cli.tools, "open_app") as open_app, contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main([]), 0)
            self.assertEqual(cli.main(["uninstall"]), 2)  # running from the repo, not an install
        open_app.assert_called_once_with()
        self.assertIn("nothing to uninstall", out.getvalue())

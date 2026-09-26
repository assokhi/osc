"""The app window's server (docs/plan 08): security gate, QR parsing, input checks."""
import contextlib
import datetime
import http.client
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from osc import app, cli, config, pipeline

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


class ServerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self._tmp.name).resolve()
        patcher = mock.patch.dict(os.environ, {"OSC_HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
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
        self.assertEqual(self.req("POST", "/api/sync", {"X-Token": t, "Origin": "https://evil.example"},
                                  {"mode": "sync"})[0], 403, "foreign page")
        code, body = self.req("GET", f"/?t={t}")
        self.assertEqual((code, b"<title>osc</title>" in body), (200, True))
        code, body = self.req("GET", "/api/state", {"X-Token": t})
        self.assertEqual(code, 200)
        self.assertIsNone(json.loads(body)["config"], "fresh install: setup runs")

    def test_free_needs_typed_confirmation(self):
        code, body = self.req("POST", "/api/sync", {"X-Token": self.srv.token}, {"mode": "free", "confirm": "yes"})
        self.assertEqual(code, 400)
        self.assertIn("FREE", json.loads(body)["error"])

    def test_folder_input_is_checked(self):
        a = app.App()
        for bad in ("", "relative\\path", str(self.home / "missing"), __file__):
            with self.assertRaises(ValueError, msg=bad):
                a.preview({"path": bad})
        self.assertEqual(a.preview({"path": f'  "{self.home}"  '})["files"], 0, "quotes from Explorer's copy-path")
        with self.assertRaises(ValueError):
            a.remove_folder({"path": "--kind"})  # only folders osc knows reach the CLI

    def test_one_folder_window_at_a_time(self):
        a = app.App()
        with a.picking, self.assertRaises(ValueError):  # a dialog is open: a second click must not queue another
            a.browse({})
        with mock.patch.object(app.tools, "pick_folder", return_value="D:\\Docs") as pick:
            self.assertEqual(a.browse({}), {"path": "D:\\Docs"})
        pick.assert_called_once_with(None)  # no Edge window known: unowned dialog

    def test_save_group_checks_choice_and_sets_safety_period(self):
        a = app.App()
        groups = [{"id": 42, "name": "Files", "topics": [{"id": 3, "title": "Documents"}]}]
        with mock.patch.object(app.tools, "groups", return_value=groups):
            with self.assertRaises(ValueError):
                a.save_group({"chat": 42, "topic": 9})
            with self.assertRaises(ValueError):
                a.save_group({"chat": 7, "topic": 3})
            a.save_group({"chat": 42, "topic": 3})
        cfg = config.load()
        self.assertEqual((cfg["tg_chat"], cfg["docs_topic"]), ("42", 3))
        self.assertEqual(cfg["dry_run_until"], datetime.date.today() + datetime.timedelta(days=7))


class SurveyAndRemoveTest(unittest.TestCase):
    def test_survey(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "sub").mkdir()
            (root / "a.pdf").write_bytes(b"x" * 10)
            (root / "sub" / "bank statement.pdf").write_bytes(b"y" * 20)
            (root / "big.iso").write_bytes(b"z" * 100)
            (root / "empty.txt").write_bytes(b"")
            (root / "desktop.ini").write_bytes(b"junk")
            with mock.patch.object(pipeline, "TG_LIMIT", 50):
                s = pipeline.survey(d)
        self.assertEqual((s["files"], s["empty"], s["too_big"]), (4, 1, ["big.iso"]))
        self.assertEqual(s["sensitive"], [os.path.join("sub", "bank statement.pdf")])

    def test_remove_folder(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, mock.patch.dict(os.environ, {"OSC_HOME": d}):
            folder = Path(d) / "Docs"
            folder.mkdir()
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(["add", str(folder), "--kind", "docs"]), 0)
                self.assertEqual(cli.main(["remove", str(folder)]), 0)
                self.assertEqual(cli.main(["remove", str(folder)]), 2)
            self.assertIn("nothing was deleted", out.getvalue())


class FilesTest(unittest.TestCase):
    def test_describe_osc_and_outside_uploads(self):
        self.assertEqual(app._describe(1, {"text": "docs/2019/a.pdf", "name": "a.pdf"}), {"folder": "docs/2019", "name": "a.pdf"})
        self.assertEqual(app._describe(2, {"text": "Scan - application/pdf", "name": "Scan.pdf"}), {"folder": "", "name": "Scan.pdf"})
        self.assertEqual(app._describe(3, {"text": "", "name": ""}), {"folder": "", "name": "telegram-3"})

    def test_download_and_reveal_only_what_they_should(self):
        a = app.App()
        with self.assertRaises(ValueError):
            a.download({"id": 5})  # not in the listed files
        a._remote = (0, {5: {"text": "docs/a.pdf", "name": "a.pdf", "size": 1}})
        with self.assertRaises(ValueError):
            a.download({"id": "5"})  # ids are numbers, as listed
        with self.assertRaises(ValueError):
            a.reveal({"path": __file__})  # outside Downloads

    def test_names_are_safe_and_never_overwrite(self):
        self.assertEqual(app.tools.safe_name(r"..\..\evil.exe", "f"), "evil.exe")
        self.assertEqual(app.tools.safe_name("CON.txt", "f"), "f")
        self.assertEqual(app.tools.safe_name('a:b?"c.pdf. ', "f"), "a_b__c.pdf")
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.pdf").write_bytes(b"1")
            (Path(d) / "a (1).pdf").write_bytes(b"2")
            self.assertEqual(app.tools.free_path(Path(d), "a.pdf").name, "a (2).pdf")
            self.assertEqual(app.tools.free_path(Path(d), "b.pdf").name, "b.pdf")


class TdlTurnsTest(unittest.TestCase):
    def test_second_tdl_call_waits_then_reports_busy(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, mock.patch.dict(os.environ, {"OSC_HOME": d}):
            with app.tools._one_tdl(1), self.assertRaises(app.tools.ToolError) as busy, app.tools._one_tdl(0.6):
                pass
            self.assertIn("busy", str(busy.exception))
            with app.tools._one_tdl(0.6):  # released: the next call gets its turn
                pass

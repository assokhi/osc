"""Viewing without downloading (docs/plan 09, G-6/G-8): stream relay, login copy, temporary copies."""
import http.client
import json
import random
import socket
from pathlib import Path
from unittest import mock

from osc import app
from tests.test_upload import UploadCase


def free_port() -> int:
    """A port P with P+1 also free (the stream: osc's relay on P, tdl on P+1), outside Windows' ephemeral range:
    there, a probe of P+1 can get P+1 as its own source port and connect to itself."""
    for _ in range(100):
        p = random.randint(20000, 40000)
        try:
            for q in (p, p + 1):
                with socket.socket() as s:
                    s.bind(("127.0.0.1", q))
            return p
        except OSError:
            continue
    raise RuntimeError("no free port pair")


class ViewTest(UploadCase):
    def setUp(self):
        super().setUp()
        login = Path(self._tmp.name) / "tdl-data"
        login.mkdir()
        (login / "default").write_bytes(b"session")
        for patcher in (mock.patch.object(app.tools, "TDL_DATA", login),
                        mock.patch.object(app.tools, "tdl_exe", return_value="tdl.exe"),  # CI has no tdl installed
                        mock.patch.object(app.tools, "firewall_blocks", return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.pdf = b"%PDF-1.4 osc viewer test " + b"x" * 200
        for name, data in (("a.pdf", self.pdf), ("page.html", b"<script>alert(1)</script>"), ("deck.pptx", b"PK deck")):
            app.pipeline.upload(self.cfg, app._job({"path": str(self.make(name, data)), "kind": "doc", "folder": "V"}, False))
        self.srv = app.serve()
        self.srv.app.stream = app.Stream(free_port())
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.addCleanup(self.srv.app.stream.close)
        self.srv.app.refresh({"force": 1})
        self.id = {i["name"]: i["id"] for i in self.srv.app.docs({"folder": "V"})["items"]}

    def get(self, path, headers=None):
        c = http.client.HTTPConnection(*self.srv.server_address, timeout=30)
        c.request("GET", path, headers={"Host": self.srv.host, **(headers or {})})
        r = c.getresponse()
        try:
            return r.status, dict(r.getheaders()), r.read()
        finally:
            c.close()

    def test_pdf_streams_inline_with_ranges(self):
        a = self.srv.app
        self.assertEqual(a.view({"id": self.id["a.pdf"]}), {"ok": True, "kind": "frame"})
        self.assertTrue(a.stream.login.is_dir(), "the stream runs on a copy of the login")
        code, h, body = self.get(f"/view/{self.id['a.pdf']}?t={self.srv.token}")
        self.assertEqual((code, body), (200, self.pdf))
        self.assertEqual((h["Content-Type"], h["Content-Disposition"], h["X-Content-Type-Options"]),
                         ("application/pdf", "inline", "nosniff"), "tdl's 'attachment' must not reach the window")
        n = len(self.pdf)
        for rng, want, first, last in (("bytes=5-9", self.pdf[5:10], 5, 9), ("bytes=100-", self.pdf[100:], 100, n - 1),
                                       ("bytes=-7", self.pdf[-7:], n - 7, n - 1), ("bytes=0-99999", self.pdf, 0, n - 1)):
            code, h, body = self.get(f"/view/{self.id['a.pdf']}?t={self.srv.token}", {"Range": rng})
            self.assertEqual((code, body, h["Content-Range"]), (206, want, f"bytes {first}-{last}/{n}"), rng)
        self.assertEqual(self.get(f"/view/{self.id['a.pdf']}?t={self.srv.token}", {"Range": f"bytes={n}-"})[0], 416)
        self.assertEqual(self.get(f"/view/{self.id['a.pdf']}")[0], 403, "the relay needs the token too")
        a.view_close({})
        self.assertFalse(a.stream.login.exists(), "login copy deleted when the viewer closes")
        self.assertIsNone(a.stream.proc)

    def test_html_never_shows_inside_osc(self):
        with self.assertRaises(ValueError):
            self.srv.app.view({"id": self.id["page.html"]})
        self.assertEqual(self.get(f"/view/{self.id['page.html']}?t={self.srv.token}")[0], 404)
        self.assertEqual(self.get(f"/view/999?t={self.srv.token}")[0], 404)

    def test_no_stream_without_the_firewall_rule(self):
        a = self.srv.app
        with mock.patch.object(app.tools, "firewall_blocks", return_value=False), self.assertRaises(app.tools.ToolError):
            a.view({"id": self.id["a.pdf"]})
        self.assertIsNone(a.stream.proc)

    def test_office_opens_a_temporary_copy_that_is_cleaned_up(self):
        a = self.srv.app
        with mock.patch.object(app.tools, "open_with_default_app") as opened:
            self.assertEqual(a.open_copy({"id": self.id["deck.pptx"]})["name"], "deck.pptx")
        path = opened.call_args[0][0]
        self.assertEqual((path.read_bytes(), path.parent.parent), (b"PK deck", app.LOCAL / "temp"))
        a.stop()
        self.assertFalse((app.LOCAL / "temp").exists())

    def test_remove_own_refuses_anything_outside_osc(self):
        outside = self.make("keep.txt")
        with self.assertRaises(ValueError):
            app.tools.remove_own(outside)
        self.assertTrue(outside.exists())

    def test_login_copy_survives_a_leftover_that_wont_delete(self):
        dest = app.LOCAL / "stream-login"
        (dest / "default").parent.mkdir(parents=True)
        (dest / "default").write_bytes(b"stale")
        with mock.patch.object(app.tools, "remove_own"), mock.patch.object(app.tools.time, "sleep"):
            app.tools.copy_login(dest)  # e.g. antivirus still holds the last stream's copy
        self.assertEqual((dest / "default").read_bytes(), b"session")

    def test_trim_profile_keeps_only_the_theme(self):
        p = app.LOCAL / "edge-profile"
        for f in ("Default/Local Storage/leveldb/000003.log", "Default/Service Worker/x", "Default/Preferences",
                  "component_crx_cache/y", "Local State"):
            (p / f).parent.mkdir(parents=True, exist_ok=True)
            (p / f).write_bytes(b"x")
        app.tools.trim_profile(p)
        self.assertEqual([f.relative_to(p).as_posix() for f in p.rglob("*") if f.is_file()],
                         ["Default/Local Storage/leveldb/000003.log"])

    def test_switching_files_restarts_the_stream(self):
        a = self.srv.app
        other = self.make("b.txt", "héllo".encode())
        app.pipeline.upload(self.cfg, app._job({"path": str(other), "kind": "doc", "folder": "V"}, False))
        a.refresh({"force": 1})
        b = next(i["id"] for i in a.docs({"folder": "V"})["items"] if i["name"] == "b.txt")
        a.view({"id": self.id["a.pdf"]})
        first = a.stream.proc
        a.view({"id": b})
        self.assertIsNot(a.stream.proc, first)
        self.assertIsNotNone(first.poll(), "the old stream server was stopped")
        code, h, body = self.get(f"/view/{b}?t={self.srv.token}")
        self.assertEqual((code, h["Content-Type"], body.decode()), (200, "text/plain; charset=utf-8", "héllo"))
        self.assertEqual(json.loads(json.dumps(a.docs({"folder": "V"})["items"][0]))["view"], "frame")

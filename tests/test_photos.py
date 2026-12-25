"""Photos: kept encrypted in the documents topic, listed by when they were uploaded, with thumbnails made on this PC."""
import http.client
import os
import struct
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

from osc import app, crypt, index, pipeline, tools
from tests.test_crypt import K
from tests.test_upload import UploadCase

MPV = tools.mpv_exe() is not None  # CI has no mpv: thumbnails are then checked only for "not made"


def png(w: int, h: int) -> bytes:
    """A real w×h picture, so mpv has something to decode."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows =b"".join(b"\0" + b"".join(bytes((x * 255 // w, y * 255 // h, 90)) for x in range(w)) for y in range(h))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


class PhotoCaptionTest(unittest.TestCase):
    def test_pictures_are_photos_with_a_taken_time(self):
        self.assertEqual([pipeline.kind_for(n) for n in ("a.JPG", "b.heic", "c.png", "d.pdf")],
                         ["photo", "photo", "photo", "doc"])
        cap = pipeline.caption("photo", "IMG_0001.HEIC", taken=1767225600)
        self.assertEqual(cap, "IMG_0001.HEIC\nosc-photo 1767225600")
        self.assertEqual(pipeline.describe("doc", 7, {"text": cap, "name": "x"}),
                         {"kind": "photo", "folder": "", "name": "IMG_0001.HEIC", "taken": 1767225600})
        self.assertNotIn("kind", pipeline.describe("movie", 7, {"text": cap, "name": "x.mkv"}),
                         "only the documents topic holds photos")


class SignedIn(UploadCase):
    def setUp(self):
        super().setUp()
        login = Path(self._tmp.name) / "tdl-data"
        login.mkdir()
        (login / "default").write_bytes(b"session")
        patcher = mock.patch.object(tools, "TDL_DATA", login)
        patcher.start()
        self.addCleanup(patcher.stop)


class PhotoUploadTest(SignedIn):
    def setUp(self):
        super().setUp()
        crypt.save_key(K)
        self.pic = self.make("IMG_0001.png", png(64, 48))
        os.utime(self.pic, (1767225600, 1767225600))  # taken 1 Jan 2026
        self.a = app.App()

    def upload(self, kind="photo"):
        job = app._job({"path": str(self.pic), "kind": kind}, True)
        pipeline.upload(self.cfg, job)
        self.a.refresh({"force": 1})
        return job["msg_id"]

    def test_encrypted_photo_listed_apart_from_documents(self):
        mid = self.upload()
        (m,) = self.remote()
        self.assertEqual(m["topic"], 3, "the documents topic")
        self.assertTrue(m["text"].startswith(crypt.HIDDEN) and m["file"].endswith(".osc"))
        self.assertEqual(crypt.reveal(K, m["text"]), "IMG_0001.png\nosc-photo 1767225600")
        (row,) = index.photos(self.a._db())
        self.assertEqual((row["msg_id"], row["name"], row["taken"], row["enc"]), (mid, "IMG_0001.png", 1767225600, 1))
        self.assertEqual(self.a.docs({})["items"], [], "photos aren't in Documents")
        self.assertEqual((self.a.thumbs / f"{mid}.jpg").is_file(), MPV, "thumbnail made before the PC copy went")
        self.assertFalse(self.pic.exists())
        self.a.delete({"ids": [mid]})
        self.assertFalse((self.a.thumbs / f"{mid}.jpg").exists(), "the thumbnail goes with the photo")

    @unittest.skipUnless(MPV, "needs mpv")
    def test_missing_thumbnails_are_made_from_telegram(self):
        mid = self.upload()
        (self.a.thumbs / f"{mid}.jpg").unlink()
        self.a.thumbs_start()
        self.a._thumb_worker.join(60)
        self.assertTrue((self.a.thumbs / f"{mid}.jpg").is_file())
        self.assertEqual(self.a._thumbless(), [])
        self.assertFalse(any((app.LOCAL / "temp").iterdir()), "the decrypted copy is removed")

    def test_unreadable_picture_is_not_retried(self):
        self.pic.write_bytes(b"not a picture")
        mid = self.upload()
        self.assertFalse((self.a.thumbs / f"{mid}.jpg").exists())
        self.a.thumbs_start()
        self.a._thumb_worker.join(60)
        self.assertEqual(self.a._thumb_failed, {mid})
        self.assertEqual(self.a._thumbless(), [])

    def test_encrypting_an_old_photo_keeps_it_a_photo(self):
        crypt.key_path().unlink()
        self.upload()
        self.assertFalse(self.remote()[0]["text"].startswith(crypt.HIDDEN), "no key yet: readable")
        crypt.save_key(K)
        self.a.encrypt_existing({})
        self.a._worker.join(120)
        (m,) = self.remote()
        self.assertEqual(crypt.reveal(K, m["text"]), "IMG_0001.png\nosc-photo 1767225600")
        self.assertEqual([r["enc"] for r in index.photos(self.a._db())], [1])

    def test_a_picture_dated_before_1970_is_still_a_photo(self):
        f = self.make("scan.png")
        os.utime(f, (-86400, -86400))
        cap = app._job({"path": str(f), "kind": "photo"}, False)["caption"]
        self.assertEqual(pipeline.describe("doc", 7, {"text": crypt.reveal(K, cap), "name": "scan.png"}).get("kind"), "photo")



    def test_pictures_in_documents_move_to_photos_and_back(self):
        pdf = self.make("scan.pdf", b"%PDF")
        for f, folder in ((self.pic, "Scans"), (pdf, "Scans")):  # from before Photos: a picture kept as a document
            pipeline.upload(self.cfg, app._job({"path": str(f), "kind": "doc", "folder": folder}, True))
        self.a.refresh({"force": 1})
        pic, pdf = (r["msg_id"] for r in index.docs(self.a._db(), "Scans", "", 1)[0])  # by name
        d = self.a.photos()
        self.assertEqual((d["items"], d["in_docs"]), ([], [pic]), "offered to Photos; the PDF isn't")
        with self.assertRaises(ValueError):
            self.a.move({"ids": [pdf], "to": "photos"})
        self.assertEqual(self.a.move({"ids": d["in_docs"], "to": "photos"}), {"moved": 1})
        (p,) = self.a.photos()["items"]
        self.assertEqual((p["id"], p["name"], self.a.photos()["in_docs"]), (pic, "IMG_0001.png", []))
        cap = {m["id"]: m["text"] for m in self.remote()}[pic]
        self.assertEqual(crypt.reveal(K, cap), f"IMG_0001.png\nosc-photo {p['date']}", "still encrypted, dated by upload")
        self.a.move({"ids": [pic], "folder": "Scans"})  # back to Documents
        self.assertEqual(sorted(i["name"] for i in self.a.docs({"folder": "Scans"})["items"]), ["IMG_0001.png", "scan.pdf"])

    def test_listed_by_upload_date_not_file_date(self):
        old = self.make("old.png", png(8, 8))
        os.utime(old, (1000000000, 1000000000))  # a 2001 file, uploaded after IMG_0001 (2026)
        self.upload()
        pipeline.upload(self.cfg, app._job({"path": str(old), "kind": "photo"}, False))
        self.a.refresh({"force": 1})
        self.assertEqual([p["name"] for p in self.a.photos()["items"]], ["old.png", "IMG_0001.png"], "newest upload first")

    def get(self, srv, path):
        c = http.client.HTTPConnection(*srv.server_address, timeout=60)
        c.request("GET", f"{path}?t={srv.token}", headers={"Host": srv.host})
        r = c.getresponse()
        try:
            return r.status, dict(r.getheaders()), r.read()
        finally:
            c.close()

    def test_full_size_photo_is_decrypted_for_the_window(self):
        data = self.pic.read_bytes()
        mid = self.upload()
        srv = app.serve()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        code, h, body = self.get(srv, f"/photo/{mid}")
        self.assertEqual((code, h["Content-Type"], body), (200, "image/png", data))
        self.assertEqual((h["X-Content-Type-Options"], h["Cache-Control"]), ("nosniff", "private, max-age=86400"))
        self.assertTrue((app.LOCAL / "temp" / "photos" / str(mid) / "photo").is_file(), "kept for the session only")
        for bad in ("/photo/999", "/photo/x", f"/thumb/{mid}x.jpg"):
            self.assertEqual(self.get(srv, bad)[0], 404, bad)

    @unittest.skipUnless(MPV, "needs mpv")
    def test_a_format_the_window_cant_show_becomes_a_jpeg(self):
        self.pic = self.make("IMG_0002.tiff", self.pic.read_bytes())  # mpv reads by content, not by name
        mid = self.upload()
        out, ctype = self.a.photo_file(mid)
        self.assertEqual((ctype, out.read_bytes()[:2]), ("image/jpeg", b"\xff\xd8"))
        self.assertFalse((out.parent / "src").exists(), "the decrypted original is removed")


def pdf(text: str = "Hello") -> bytes:
    """A real one-page PDF, so Windows has something to draw."""
    body = f"BT /F1 48 Tf 40 700 Td ({text}) Tj ET".encode()
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
            b"<</Length %d>>stream\n%s\nendstream" % (len(body), body), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, at = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        at.append(len(out))
        out += b"%d 0 obj%s\nendobj\n" % (n, o)
    return out + b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % a for a in at) + \
        b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(out)


@unittest.skipUnless((Path(os.environ["SystemRoot"]) / "System32/Windows.Data.Pdf.dll").is_file(), "needs Windows' PDF reader")
class PdfPageTest(unittest.TestCase):
    def test_first_page_whatever_the_name(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        src, bad, out = Path(tmp.name) / "it’s $(1) `a' & b.pdf", Path(tmp.name) / "broken.pdf", Path(tmp.name) / "out" / "7.jpg"
        src.write_bytes(pdf())
        bad.write_bytes(b"%PDF")
        tools.pdf_jpeg(src, out)
        self.assertEqual(out.read_bytes()[:2], b"\xff\xd8")
        with self.assertRaises(tools.ToolError):
            tools.pdf_jpeg(bad, out.with_name("8.jpg"))
        self.assertFalse(out.with_name("8.jpg").exists())


class DocPreviewTest(SignedIn):
    def setUp(self):
        super().setUp()
        crypt.save_key(K)
        self.a = app.App()
        for name in ("a.pdf", "b.docx", "c.pdf"):
            pipeline.upload(self.cfg, app._job({"path": str(self.make(name, name.encode())), "kind": "doc"}, False))
        self.a.refresh({"force": 1})
        self.ids = {i["name"]: i["id"] for i in self.a.docs({})["items"]}

    def make_previews(self, ids):
        self.a.thumbs_start({"ids": ids})
        self.a._thumb_worker.join(60)

    def test_previews_only_of_the_documents_asked_for(self):
        def draw(src, out):
            self.assertEqual(Path(src).read_bytes(), b"a.pdf", "decrypted first")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"\xff\xd8")
        with mock.patch.object(tools, "pdf_jpeg", side_effect=draw) as d:
            self.make_previews([self.ids["a.pdf"], self.ids["b.docx"]])
        self.assertEqual(d.call_count, 1, "Word has no preview, and c.pdf wasn't on screen")
        page = self.a.docs({})
        self.assertEqual({i["name"]: i["thumb"] for i in page["items"]}, {"a.pdf": True, "b.docx": False, "c.pdf": False})
        self.assertTrue(page["thumbs_missing"], "c.pdf")
        self.assertFalse(any((app.LOCAL / "temp").iterdir()), "the decrypted copy is removed")
        self.assertFalse((app.LOCAL / "preview-login").exists(), "and the copy of the sign-in")
        self.a.delete({"ids": [self.ids["a.pdf"]]})
        self.assertEqual(list(self.a.thumbs.iterdir()), [], "the preview goes with the document")

    def drawn(self):
        """A pdf_jpeg that always works."""
        def draw(_src, out):
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"\xff\xd8")
        return mock.patch.object(tools, "pdf_jpeg", side_effect=draw)

    def test_a_page_comes_over_one_connection_while_an_upload_waits_for_nothing(self):
        runs = Path(f"{self.state}.dl")
        real = tools.download_all

        def busy(*args):  # from here on something else has the sign-in, as an upload does for minutes
            turn = tools._one_tdl(1)
            turn.__enter__()
            self.addCleanup(turn.__exit__, None, None, None)
            return real(*args)
        with self.drawn(), mock.patch.object(tools, "download_all", side_effect=busy):
            self.make_previews(list(self.ids.values()))
        self.assertEqual(runs.read_text(encoding="utf-8").split(), ["2"], "both PDFs in one go")
        self.assertEqual(len(list(self.a.thumbs.iterdir())), 2)

    def test_a_deleted_file_doesnt_hold_up_the_rest_or_loop(self):
        self.tg_delete(123, [self.ids["a.pdf"]])
        with self.drawn():
            self.make_previews(list(self.ids.values()))
        self.assertEqual(self.a._thumb_failed, {self.ids["a.pdf"]})
        self.assertTrue((self.a.thumbs / f"{self.ids['c.pdf']}.jpg").is_file())

    def test_a_hung_download_is_given_up(self):
        self.tg_delete(123, [self.ids["a.pdf"]])
        with self.drawn(), mock.patch.object(app, "STALL", 1), mock.patch.dict(os.environ, {"FAKE_TDL_LINGER": "30"}):
            start = time.monotonic()
            self.make_previews(list(self.ids.values()))  # c.pdf comes; a.pdf doesn't, twice: once more on a new connection
        self.assertLess(time.monotonic() - start, 15)
        self.assertEqual(self.a._thumb_failed, {self.ids["a.pdf"]})
        self.assertEqual(len(Path(f"{self.state}.dl").read_text(encoding="utf-8").split()), 2)
        self.a.refresh({"force": True})
        self.assertEqual(self.a._thumb_failed, set(), "Refresh tries again")

    def test_another_page_or_closing_stops_the_download(self):
        with self.drawn(), mock.patch.dict(os.environ, {"FAKE_TDL_LINGER": "30"}):
            self.tg_delete(123, [self.ids["a.pdf"]])  # never lands, so the download would go on
            start = time.monotonic()
            self.a.thumbs_start({"ids": [self.ids["a.pdf"]]})
            time.sleep(1)
            self.a.thumbs_start({"ids": [self.ids["c.pdf"]]})
            while time.monotonic() - start < 20 and not (self.a.thumbs / f"{self.ids['c.pdf']}.jpg").is_file():
                time.sleep(0.05)
            self.assertLess(time.monotonic() - start, 15, "the new page didn't wait for the old one")
            self.assertEqual(self.a._thumb_failed, set(), "leaving a page isn't a failure")
            self.a.stop()
        self.assertFalse((app.LOCAL / "preview-login").exists())

    def test_a_pdf_that_cant_be_drawn_is_not_retried(self):
        self.make_previews(list(self.ids.values()))  # UploadCase: pdf_jpeg always fails
        self.assertFalse(self.a.docs({})["thumbs_missing"])

    def test_big_files_and_bad_ids_are_refused(self):
        self.assertFalse(pipeline.previewable("a.pdf", pipeline.PREVIEW_MAX + 1))
        for bad in ("1", ["1"], [True], [1] * 51):
            with self.assertRaises(ValueError):
                self.a.thumbs_start({"ids": bad})


if __name__ == "__main__":
    unittest.main()

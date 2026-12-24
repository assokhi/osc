"""Photos: kept encrypted in the documents topic, listed by when they were uploaded, with thumbnails made on this PC."""
import http.client
import os
import struct
import unittest
import zlib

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


class PhotoUploadTest(UploadCase):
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


if __name__ == "__main__":
    unittest.main()

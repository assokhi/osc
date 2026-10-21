"""Photos: kept encrypted in the documents topic, listed by when they were taken, with thumbnails made on this PC."""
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


if __name__ == "__main__":
    unittest.main()

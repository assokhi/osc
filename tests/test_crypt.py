"""Encryption (crypt.py): Windows' AES-GCM against the published vectors, the key on this PC, its recovery code."""
import os
import unittest
from pathlib import Path
from unittest import mock

from osc import app, crypt
from tests.test_app import HomeCase
from tests.test_upload import UploadCase
from tests.test_view import ViewTest, free_port

H = bytes.fromhex
# The GCM spec's test case 16 (AES-256, 96-bit nonce, with associated data)
K = H("feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308")
IV = H("cafebabefacedbaddecaf888")
A = H("feedfacedeadbeeffeedfacedeadbeefabaddad2")
P = H("d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657"
      "ba637b39")
C = H("522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0a"
      "bcc9f662")
T = H("76fc6ece0f4e1768cddf8853bb2d551b")


class GcmTest(unittest.TestCase):
    def test_published_vectors(self):
        self.assertEqual(crypt.seal(K, IV, P, A), C + T)
        self.assertEqual(crypt.unseal(K, IV, C + T, A), P)
        self.assertEqual(crypt.seal(bytes(32), bytes(12), b""), H("530f8afbc74536b9a963b4f1c4cb738b"))  # test case 13

    def test_any_change_is_refused(self):
        sealed = crypt.seal(K, IV, P, A)
        for k, iv, s, a in ((K, IV, sealed[:5] + b"x" + sealed[6:], A), (K, IV, sealed[:-1], A), (K, IV, sealed, b""),
                            (bytes(32), IV, sealed, A), (K, bytes(12), sealed, A), (K, IV, b"short", A)):
            with self.assertRaises(crypt.CryptError):
                crypt.unseal(k, iv, s, a)


class FileTest(HomeCase):
    def test_every_size_and_range_around_a_chunk_edge(self):
        src, sealed, back = (self.home / n for n in ("src", "sealed", "back"))
        with mock.patch.object(crypt, "CHUNK", 64), mock.patch.object(crypt, "SEALED", 64 + crypt.TAG):
            for size in (1, 63, 64, 65, 127, 128, 129, 200):
                data = os.urandom(size)
                src.write_bytes(data)
                crypt.encrypt_file(K, src, sealed)
                self.assertEqual(sealed.stat().st_size, crypt.sealed_size(size))
                self.assertEqual(crypt.plain_size(sealed.stat().st_size), size)
                crypt.decrypt_file(K, sealed, back)
                self.assertEqual(back.read_bytes(), data, size)
                edges = sorted({n for n in (0, 1, 62, 63, 64, 65, 127, 128, size - 1) if n < size})
                for first in edges:
                    for last in (n for n in edges if n >= first):
                        got = b"".join(crypt.plain_range(K, crypt._file_reader(sealed), sealed.stat().st_size, first, last))
                        self.assertEqual(got, data[first:last + 1], (size, first, last))

    def test_chunks_cannot_be_dropped_swapped_or_added(self):
        src, sealed, bad = (self.home / n for n in ("src", "sealed", "bad"))
        with mock.patch.object(crypt, "CHUNK", 64), mock.patch.object(crypt, "SEALED", 80):
            src.write_bytes(os.urandom(192))
            crypt.encrypt_file(K, src, sealed)
            s = sealed.read_bytes()
            head, a, b, c = s[:12], s[12:92], s[92:172], s[172:]
            for what, data in (("last dropped", head + a + b), ("swapped", head + b + a + c), ("repeated", s + c),
                               ("cut", s[:-1]), ("not osc's", b"PK" + s[2:]), ("empty", b"")):
                bad.write_bytes(data)
                with self.assertRaises(crypt.CryptError, msg=what):
                    crypt.decrypt_file(K, bad, self.home / "out")

    def test_an_encrypted_file_cut_to_its_header_is_damaged(self):
        """osc never uploads an empty file, yet this 'decrypts' to one without an error."""
        (self.home / "cut").write_bytes(crypt.MAGIC + bytes(8))
        with self.assertRaises(crypt.CryptError):
            crypt.decrypt_file(K, self.home / "cut", self.home / "out")


class KeyTest(HomeCase):
    def test_recovery_code(self):
        code = crypt.code_of(K)
        self.assertEqual(len(code.split("-")), 14)
        self.assertEqual(crypt.key_of(code), K)
        self.assertEqual(crypt.key_of(code.lower().replace("-", " ").replace("O", "0")), K, "typed loosely, still works")
        typo = code[:-1] + ("A" if code[-1] != "A" else "B")
        for bad in (typo, code[:-5], ""):
            with self.assertRaises(crypt.CryptError):
                crypt.key_of(bad)

    def test_key_on_this_pc(self):
        self.assertEqual((crypt.status(), crypt.load_key()), ("off", None))
        crypt.save_key(K)
        self.assertNotIn(K, crypt.key_path().read_bytes(), "kept with DPAPI, never in the clear")
        self.assertEqual((crypt.status(), crypt.load_key()), ("on", K))
        crypt.save_key(K)  # the same key again (a restore on a PC that has it) is fine
        with self.assertRaises(crypt.CryptError):
            crypt.save_key(bytes(32))  # a different key would lock every document encrypted so far
        self.assertEqual(crypt.load_key(), K)

    def test_unreadable_key_is_kept_aside(self):
        crypt.key_path().write_bytes(b"not a DPAPI blob")
        self.assertEqual(crypt.status(), "locked")
        crypt.save_key(K)  # from the recovery code
        self.assertEqual(crypt.load_key(), K)
        self.assertEqual(crypt.key_path().with_name("key.dpapi.unreadable").read_bytes(), b"not a DPAPI blob")


class AppKeyTest(HomeCase):
    def test_turn_on_needs_a_group_from_paper(self):
        a = app.App()
        k = a.key_new({})
        with self.assertRaises(ValueError):
            a.key_confirm({"group": "AAAA" if k["code"].split("-")[k["ask"] - 1] != "AAAA" else "BBBB"})
        self.assertEqual(a.state()["encryption"], "off", "nothing saved before the paper is checked")
        a.key_confirm({"group": k["code"].split("-")[k["ask"] - 1].lower()})
        self.assertEqual(a.state()["encryption"], "on")
        self.assertEqual(crypt.code_of(crypt.load_key()), k["code"])
        with self.assertRaises(ValueError):
            a.key_new({})  # never a second key over the first

    def test_restore(self):
        app.App().key_restore({"code": crypt.code_of(K)})
        self.assertEqual(crypt.load_key(), K)


class EncryptedDocsTest(UploadCase):
    """Step 2: with a key on this PC, documents (and their names) reach Telegram only encrypted."""

    def setUp(self):
        super().setUp()
        login = Path(self._tmp.name) / "tdl-data"
        login.mkdir()
        (login / "default").write_bytes(b"session")
        self.downloads = Path(self._tmp.name) / "Downloads"
        for patcher in (mock.patch.object(app.tools, "TDL_DATA", login),
                        mock.patch.object(app.tools, "tdl_exe", return_value="tdl.exe"),
                        mock.patch.object(app.tools, "firewall_blocks", return_value=True),
                        mock.patch.object(app.tools, "downloads_dir", return_value=self.downloads)):
            patcher.start()
            self.addCleanup(patcher.stop)
        crypt.save_key(K)
        self.data = os.urandom(crypt.CHUNK * 2 + 777)  # three chunks: ranges cross chunk edges
        self.src = self.make("passport scan.pdf", self.data)
        self.job = app._job({"path": str(self.src), "kind": "doc", "folder": "Bank/2026"}, True)
        app.pipeline.upload(self.cfg, self.job)
        self.srv = app.serve()
        self.srv.app.stream = app.Stream(free_port())
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.addCleanup(self.srv.app.stream.close)
        self.a = self.srv.app
        self.a.refresh({"force": 1})
        self.id = self.a.docs({"folder": "Bank/2026"})["items"][0]["id"]

    def sent(self) -> bytes:
        return Path(f"{self.state}.{self.id}").read_bytes()

    def test_telegram_sees_neither_the_name_nor_the_bytes(self):
        (m,) = self.remote()
        self.assertTrue(m["text"].startswith(crypt.HIDDEN))
        self.assertNotIn("passport", m["text"] + m["file"])
        self.assertNotIn("Bank", m["text"])
        self.assertTrue(m["file"].endswith(".osc"))
        self.assertNotIn(self.data[:4096], self.sent())
        self.assertEqual(len(self.sent()), crypt.sealed_size(len(self.data)))
        self.assertFalse(self.src.exists(), "the PC copy goes once Telegram has the encrypted one")
        self.assertFalse((app.tools.LOCAL / "sealed").exists() and any((app.tools.LOCAL / "sealed").iterdir()),
                         "the encrypted temporary copy is removed")
        self.assertEqual([(i["name"], i["enc"], i["locked"]) for i in self.a.docs({"q": "passport"})["items"]],
                         [("passport scan.pdf", True, False)])

    def test_retry_does_not_upload_twice(self):
        again = self.make("passport scan.pdf", self.data)
        os.utime(again, (1_700_000_000, 1_700_000_000))  # not changed since
        app.pipeline.upload(self.cfg, app._job({"path": str(again), "kind": "doc", "folder": "Bank/2026"}, False))
        self.assertEqual(len(self.remote()), 1, "same hidden caption and size: already there")

    def test_viewer_gets_plain_bytes_and_ranges(self):
        self.assertEqual(self.a.view({"id": self.id}), {"ok": True, "kind": "frame"})
        url = f"/view/{self.id}?t={self.srv.token}"
        code, h, body = ViewTest.get(self, url)
        self.assertEqual((code, body), (200, self.data))
        c, n = crypt.CHUNK, len(self.data)
        for first, last in ((0, 9), (c - 5, c + 5), (2 * c - 1, n - 1), (n - 1, n - 1)):
            code, h, body = ViewTest.get(self, url, {"Range": f"bytes={first}-{last}"})
            self.assertEqual((code, body, h["Content-Range"]), (206, self.data[first:last + 1], f"bytes {first}-{last}/{n}"))
        self.a.view_close({})

    def test_download_decrypts_and_damage_is_refused(self):
        path = Path(self.a.download({"id": self.id})["path"])
        self.assertEqual((path.parent, path.name, path.read_bytes()), (self.downloads, "passport scan.pdf", self.data))
        sent = bytearray(self.sent())
        sent[crypt.HEAD + crypt.SEALED + 3] ^= 1  # one bit, in the second chunk
        Path(f"{self.state}.{self.id}").write_bytes(sent)
        with self.assertRaises(crypt.CryptError):
            self.a.download({"id": self.id})
        self.assertEqual(sorted(p.name for p in self.downloads.iterdir()), ["passport scan.pdf"], "no half file left")

    def test_move_keeps_the_name_encrypted(self):
        self.assertEqual(self.a.move({"ids": [self.id], "folder": "ID"}), {"moved": 1})
        (m,) = self.remote()
        self.assertEqual(crypt.reveal(K, m["text"]), "ID/passport scan.pdf")
        self.assertEqual([i["name"] for i in self.a.docs({"folder": "ID"})["items"]], ["passport scan.pdf"])

    def test_without_the_key_documents_are_locked(self):
        crypt.key_path().unlink()
        self.a.refresh({"force": 1})
        (item,) = self.a.docs({})["items"]
        self.assertEqual((item["name"], item["folder"], item["locked"]), (f"Locked document {self.id}", "", True))
        for call in (self.a.download, self.a.open_copy):
            with self.assertRaises(ValueError):
                call({"id": item["id"]})
        with self.assertRaises(ValueError):
            self.a.move({"ids": [item["id"]], "folder": "X"})  # would turn the name into "Locked document"
        self.a.key_restore({"code": crypt.code_of(K)})
        self.a.refresh({"force": 1})
        self.assertEqual(self.a.docs({"folder": "Bank/2026"})["items"][0]["name"], "passport scan.pdf")

    def test_moving_a_document_locked_with_another_key_keeps_its_name(self):
        crypt.key_path().unlink()
        crypt.save_key(bytes(32))  # a second PC where encryption was turned on anew, not with the first PC's code
        self.a.refresh({"force": 1})
        (item,) = self.a.docs({})["items"]
        self.assertTrue(item["locked"])
        with self.assertRaisesRegex(ValueError, "lose the name"):
            self.a.move({"ids": [item["id"]], "folder": "X"})  # would write "Locked document N" as its name
        self.assertEqual(crypt.reveal(K, self.remote()[0]["text"]), "Bank/2026/passport scan.pdf")

    def test_unreadable_key_never_uploads_in_the_clear(self):
        crypt.key_path().write_bytes(b"not a DPAPI blob")
        with self.assertRaises(crypt.CryptError):
            app._job({"path": str(self.make("b.pdf")), "kind": "doc"}, False)
        movie = app._job({"path": str(self.make("Up.2009.mkv")), "kind": "movie"}, False)
        self.assertFalse(movie["enc"], "movies stay as they are")


class EncryptExistingTest(UploadCase):
    """Step 3: documents from before encryption are replaced by encrypted copies, never lost on the way."""

    def setUp(self):
        super().setUp()
        self.files = {"old.pdf": (b"old " * 300, "Taxes"), "top.txt": (b"top", "")}
        for name, (data, folder) in self.files.items():  # uploaded before the key existed: readable
            app.pipeline.upload(self.cfg, app._job({"path": str(self.make(name, data)), "kind": "doc", "folder": folder},
                                                   True))
        crypt.save_key(K)
        self.a = app.App()
        self.a.refresh({"force": 1})

    def run_queue(self):
        self.a.encrypt_existing({})
        if self.a._worker:
            self.a._worker.join(120)
        return {j["name"]: (j["state"], j["error"]) for j in self.a.uploads_poll()["jobs"]}

    def test_replaced_by_verified_encrypted_copies(self):
        self.assertEqual(self.a.state()["plain_docs"], 2)
        self.assertEqual(self.run_queue(), {"old.pdf": ("done", None), "top.txt": ("done", None)})
        msgs = self.remote()
        self.assertEqual(len(msgs), 2, "each readable copy deleted once its encrypted copy checked out")
        self.assertTrue(all(m["text"].startswith(crypt.HIDDEN) and m["file"].endswith(".osc") for m in msgs))
        self.assertEqual(self.a.state()["plain_docs"], 0)
        listed = {(i["folder"], i["name"]): i["id"] for i in self.a.docs({"q": "o"})["items"]}
        self.assertEqual(set(listed), {("Taxes", "old.pdf"), ("", "top.txt")}, "names and folders kept")
        with mock.patch.object(app.tools, "downloads_dir", return_value=self.pc):
            got = Path(self.a.download({"id": listed[("Taxes", "old.pdf")]})["path"]).read_bytes()
        self.assertEqual(got, self.files["old.pdf"][0])
        self.assertFalse((app.LOCAL / "temp").exists() and any((app.LOCAL / "temp").iterdir()), "no copies left")

    def test_a_copy_that_doesnt_check_out_keeps_the_original(self):
        bad = self.pc / "bad"
        bad.write_bytes(b"something else")
        with mock.patch.object(app.App, "_fetch", return_value=bad):
            states = self.run_queue()
        self.assertTrue(all(st == "failed" and "kept" in err for st, err in states.values()), states)
        self.assertEqual(len(self.remote()), 4, "both readable copies still there, next to the encrypted ones")
        self.a.clear_uploads({})
        self.a.refresh({"force": 1})
        self.assertEqual(self.run_queue(), {"old.pdf": ("done", None), "top.txt": ("done", None)}, "a retry finishes")
        self.assertEqual(len(self.remote()), 2, "the encrypted copies from the first try were reused, not re-sent")

    def test_needs_the_key(self):
        crypt.key_path().unlink()
        with self.assertRaises(ValueError):
            self.a.encrypt_existing({})


if __name__ == "__main__":
    unittest.main()

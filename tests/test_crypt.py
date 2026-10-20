"""Encryption (crypt.py): Windows' AES-GCM against the published vectors, the key on this PC, its recovery code."""
import unittest

from osc import crypt
from tests.test_app import HomeCase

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
        from osc import app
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
        from osc import app
        app.App().key_restore({"code": crypt.code_of(K)})
        self.assertEqual(crypt.load_key(), K)


if __name__ == "__main__":
    unittest.main()

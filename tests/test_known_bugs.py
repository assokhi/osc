"""Known bugs, found by the December 2026 test pass and not fixed yet. Each test states the right behaviour, so it
fails today: expectedFailure keeps the suite (and a release) green. Fixing a bug turns its test into an "unexpected
success", which fails the run: then delete the decorator and move the test next to the others for that code."""
import http.client
import json
import os
import unittest
from unittest import mock

from osc import app, config, crypt, index, pipeline, tools
from tests.test_app import HomeCase
from tests.test_crypt import K
from tests.test_movies import MovieCase
from tests.test_upload import UploadCase
from tests.test_view import free_port


class TelegramSideTest(UploadCase):
    @unittest.expectedFailure
    def test_deleting_thousands_of_files(self):
        """Windows takes at most 32,767 characters of command line; more ids than that must go in several calls."""
        self.state.write_text(json.dumps({"next_id": 1, "messages": []}), encoding="utf-8")
        tools.delete_messages("123", list(range(1_000_000, 1_006_000)))

    @unittest.expectedFailure
    def test_a_caption_too_long_for_telegram_is_refused_before_the_upload(self):
        """Telegram takes at most 1024 characters. _job checks that for encrypted uploads only."""
        with self.assertRaises(ValueError):
            self.job(self.make("a.pdf"), folder="/".join(["f" * 60] * 20))

    @unittest.expectedFailure
    def test_a_caption_too_long_for_telegram_is_refused_before_a_move(self):
        pipeline.upload(self.cfg, self.job(self.make("a.pdf"), remove=False))
        a = app.App()
        a.refresh({"force": 1})
        with self.assertRaises(ValueError):
            a.move({"ids": [1], "folder": "/".join(["f" * 60] * 20)})


class NamesTest(UploadCase):
    @unittest.expectedFailure
    def test_a_folder_name_with_a_dash_is_kept(self):
        """'Bank - 2025/a.pdf' looks like tdl's own default caption, '<name> - <mime type>'."""
        self.assertEqual(pipeline.describe("doc", 7, {"text": "Bank - 2025/a.pdf", "name": "a.pdf"}),
                         {"folder": "Bank - 2025", "name": "a.pdf"})
        m = {"text": crypt.hide(K, "Bank - 2025/a.pdf"), "name": "0123456789abcdef.osc"}
        self.assertEqual(pipeline.describe("doc", 7, m, K), {"folder": "Bank - 2025", "name": "a.pdf", "enc": 1})

    @unittest.expectedFailure
    def test_a_caption_typed_in_telegram_is_not_a_folder(self):
        self.assertEqual(pipeline.describe("doc", 7, {"text": "Bill due 12/2025", "name": "bill.pdf"}),
                         {"folder": "", "name": "bill.pdf"})

    @unittest.expectedFailure
    def test_a_year_in_the_title(self):
        self.assertEqual(pipeline.parse_title("Blade.Runner.2049.2017.1080p.mkv"), ("Blade Runner 2049", 2017))

    @unittest.expectedFailure
    def test_audio_tags_are_not_an_episode(self):
        self.assertEqual(pipeline.kind_for("Heat.1995.1080p.DDP5.1x264.mkv"), "movie")

    @unittest.expectedFailure
    def test_a_picture_dated_before_1970_is_still_a_photo(self):
        f = self.make("scan.png")
        os.utime(f, (-86400, -86400))
        cap = app._job({"path": str(f), "kind": "photo"}, False)["caption"]
        self.assertEqual(pipeline.describe("doc", 7, {"text": cap, "name": "scan.png"}).get("kind"), "photo")

    @unittest.expectedFailure
    def test_searching_for_an_underscore(self):
        db = index.connect(self.home / "osc.db")
        index.replace_topic(db, 3, "doc", [{"msg_id": 1, "name": "a_b.pdf"}, {"msg_id": 2, "name": "axb.pdf"}])
        self.assertEqual([r["name"] for r in index.docs(db, "", "a_b", 1)[0]], ["a_b.pdf"])


class PlayingTest(MovieCase):
    @unittest.expectedFailure
    def test_the_next_episode_is_from_the_same_folder(self):
        db = self.a._db()
        for topic, first in ((2, 50), (4, 60)):  # the same show in two Stream folders, listed as two shows
            index.replace_topic(db, topic, "series", [{"msg_id": first + n, "name": f"{n}.mkv", "title": "Friends", "season": 1,
                                                       "episode": n} for n in (1, 2)])
        self.assertEqual(self.a._next_episode(index.get(db, 51))["msg_id"], 52)


class StartTest(HomeCase):
    @unittest.expectedFailure
    def test_an_encrypted_file_cut_to_its_header_is_damaged(self):
        """osc never uploads an empty file, yet this 'decrypts' to one without an error."""
        (self.home / "cut").write_bytes(crypt.MAGIC + bytes(8))
        with self.assertRaises(crypt.CryptError):
            crypt.decrypt_file(K, self.home / "cut", self.home / "out")

    def server(self):
        srv = app.serve()
        srv.handle_error = lambda *_: None  # the traceback is the bug, not test output
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        srv.app.stream = app.Stream(free_port())
        app.LOCAL.mkdir(parents=True, exist_ok=True)
        return srv

    def req(self, srv, method, path, body=None):
        c = http.client.HTTPConnection(*srv.server_address, timeout=20)
        self.addCleanup(c.close)
        c.request(method, path, headers={"Host": srv.host, "X-Token": srv.token}, body=body)
        r = c.getresponse()
        return r.status, json.loads(r.read())

    @unittest.expectedFailure
    def test_the_500_files_an_upload_allows_fit_in_a_request(self):
        config.save(42, [{"topic": 3, "name": "Documents", "stream": False}])
        folder = self.home / ("Pictures from the family trip to the mountains " + "x" * 40)
        folder.mkdir()
        files = []
        for i in range(500):
            f = folder / f"IMG_20251224_{i:06}.jpg"
            f.write_bytes(b"x")
            files.append({"path": str(f), "kind": "photo", "folder": ""})
        srv = self.server()
        with mock.patch.object(app.App, "_enqueue"):
            code, answer = self.req(srv, "POST", "/api/upload", json.dumps({"remove_local": False, "files": files}))
        self.assertEqual((code, answer), (200, {"ok": True}))

    @unittest.expectedFailure
    def test_a_settings_file_in_the_wrong_encoding_is_a_config_error(self):
        (self.home / "osc.toml").write_bytes('tg_chat = "42"\n[[folders]]\ntopic = 3\nname = "Caf\xe9"\n'.encode("cp1252"))
        with self.assertRaises(config.ConfigError):
            config.load()

    @unittest.expectedFailure
    def test_an_absurd_id_is_not_found(self):
        self.assertEqual(self.req(self.server(), "GET", "/photo/" + "9" * 30)[0], 404)


if __name__ == "__main__":
    unittest.main()

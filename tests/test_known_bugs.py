"""Known bugs, found by the December 2026 test pass and not fixed yet. Each test states the right behaviour, so it
fails today: expectedFailure keeps the suite (and a release) green. Fixing a bug turns its test into an "unexpected
success", which fails the run: then delete the decorator and move the test next to the others for that code."""
import http.client
import json
import os
import threading
import unittest
from pathlib import Path
from unittest import mock

from osc import app, config, crypt, index, pipeline, tools
from tests.test_app import HomeCase
from tests.test_crypt import K
from tests.test_movies import MovieCase
from tests.test_upload import UploadCase
from tests.test_view import free_port


class LosesDataTest(UploadCase):
    @unittest.expectedFailure
    def test_an_edited_file_of_the_same_size_is_not_mistaken_for_the_old_one(self):
        """pipeline.upload finds 'already there' by caption + size only, then removes the PC copy."""
        pipeline.upload(self.cfg, self.job(self.make("budget.csv", b"total,100"), remove=False))
        edited = self.make("budget.csv", b"total,999")
        pipeline.upload(self.cfg, self.job(edited))
        sent = [Path(f"{self.state}.{m['id']}").read_bytes() for m in self.remote()]
        self.assertTrue(edited.exists() or b"total,999" in sent, "the edited version is nowhere: not on Telegram, not here")

    @unittest.expectedFailure
    def test_moving_a_locked_document_keeps_its_name(self):
        """A document encrypted with another key is listed as 'Locked document N'; a move writes that as its name."""
        crypt.save_key(K)
        pipeline.upload(self.cfg, self.job(self.make("will.pdf"), folder="Legal", remove=False))
        crypt.key_path().unlink()
        crypt.save_key(bytes(32))  # a second PC where encryption was turned on anew, not with the first PC's code
        a = app.App()
        a.refresh({"force": 1})
        (item,) = a.docs({})["items"]
        with self.assertRaises(ValueError):
            a.move({"ids": [item["id"]], "folder": "X"})
        self.assertEqual(crypt.reveal(K, self.remote()[0]["text"]), "Legal/will.pdf")


class TwoCopiesOfABigMovieTest(MovieCase):
    @unittest.expectedFailure
    def test_deleting_one_copy_leaves_the_other(self):
        """Parts are joined by a hash of the PC file, so two uploads of one file share it: index.group mixes them."""
        path = self.make("Big.Movie.2020.mkv", bytes(range(256)) * 4)
        with mock.patch.object(pipeline, "TG_LIMIT", 400):
            for cat in ("Anime", "Cartoon"):
                pipeline.upload(self.cfg, app._job({"path": str(path), "kind": "movie", "category": cat}, False))
        self.a.refresh({"force": 1})
        copies = [m for m in self.a.movies({})["items"] if m["title"] == "Big Movie"]
        self.assertEqual(len(copies), 2)
        self.a.delete({"ids": [copies[0]["id"]]})
        self.assertEqual(len([m for m in self.remote() if "osc-part" in m["text"]]), 3, "the other copy's three parts")


class QueueTest(UploadCase):
    def finish(self, a):
        worker = a._worker
        with mock.patch.object(threading, "excepthook"):  # a dying worker's traceback is the bug, not test output
            if worker:
                worker.join(120)
        return [(j["name"], j["state"]) for j in a.uploads_poll()["jobs"]]

    @unittest.expectedFailure
    def test_a_folder_added_while_uploading_can_be_uploaded_to(self):
        """_work reads the settings once; a topic it doesn't know raises ValueError, which kills the worker."""
        a, real = app.App(), pipeline.upload

        def upload(cfg, job):
            if job["name"] == "a.pdf":  # while this one uploads, a folder is added and used
                config.save(123, [*self.cfg["folders"], {"topic": 4, "name": "Work", "stream": False}])
                a.upload({"files": [{"path": str(self.make("b.pdf")), "kind": "doc", "topic": 4}]})
            real(cfg, job)
        with mock.patch.object(pipeline, "upload", upload):
            a.upload({"files": [{"path": str(self.make("a.pdf")), "kind": "doc"}]})
            self.assertEqual(self.finish(a), [("a.pdf", "done"), ("b.pdf", "done")])

    @unittest.expectedFailure
    def test_one_unexpected_error_does_not_stop_the_queue(self):
        a, real = app.App(), pipeline.upload

        def upload(cfg, job):
            if job["name"] == "a.pdf":
                raise RuntimeError("anything")
            real(cfg, job)
        with mock.patch.object(pipeline, "upload", upload):
            a.upload({"files": [{"path": str(self.make(n)), "kind": "doc"} for n in ("a.pdf", "b.pdf")]})
            self.assertEqual(self.finish(a), [("a.pdf", "failed"), ("b.pdf", "done")])
        self.assertFalse(a.uploads_poll()["running"])

    @unittest.expectedFailure
    def test_closing_osc_lets_the_current_re_encryption_finish(self):
        """App.stop empties %LOCALAPPDATA%\\osc\\temp before it waits for the job that works there."""
        a, started, go, seen = app.App(), threading.Event(), threading.Event(), []

        def reencrypt(_cfg, job):
            f = app.LOCAL / "temp" / "reencrypt-1" / "plain"
            f.parent.mkdir(parents=True)
            f.write_bytes(b"x")
            started.set()
            go.wait(10)
            seen.append(f.exists())
        with mock.patch.object(a, "_reencrypt", side_effect=reencrypt):
            a._enqueue([{"id": "1", "replaces": 1, "name": "a", "state": "waiting", "error": None}], "replaces")
            self.assertTrue(started.wait(10))
            threading.Timer(1, go.set).start()
            a.stop()
        self.assertEqual(seen, [True])


class TelegramSideTest(UploadCase):
    @unittest.expectedFailure
    def test_downloading_a_file_deleted_in_the_telegram_app_says_so(self):
        """tdl skips a deleted message and exits 0 without a file (tdl 0.20.4, app/dl/iter.go)."""
        pipeline.upload(self.cfg, self.job(self.make("a.pdf"), remove=False))
        self.state.write_text('{"next_id": 2, "messages": []}', encoding="utf-8")
        with self.assertRaises(tools.ToolError):
            tools.download("123", 1, "a.pdf", self.pc / "out")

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
    def test_a_broken_stream_ends_the_connection(self):
        """The relay keeps connections open (HTTP/1.1): after a failure midway the player would wait for the rest."""
        s = self.a.stream
        s.chat, s.parts = "123", ((1, 100),)

        def breaks(_first, _last):
            yield b"x" * 10
            raise ConnectionError("Telegram's stream stopped.")
        s._relay_up()
        with mock.patch.object(s, "read", breaks):
            c = http.client.HTTPConnection("127.0.0.1", s.port, timeout=4)
            self.addCleanup(c.close)
            c.request("GET", "/123/1")
            with self.assertRaises(http.client.IncompleteRead):  # not TimeoutError: the end is known at once
                c.getresponse().read()

    @unittest.expectedFailure
    def test_the_stream_stops_when_the_player_cannot_start(self):
        with mock.patch.object(tools, "mpv_exe", return_value=None), self.assertRaises(tools.ToolError):
            self.a.play({"id": self.ids["Dune"]})
        self.assertIsNone(self.a.stream.proc)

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
    def test_a_damaged_catalog_is_rebuilt(self):
        """The catalog is disposable (index.py), but a damaged osc.db makes every page fail until it's deleted by hand."""
        (self.home / "osc.db").write_bytes(b"not a database, just noise " * 200)
        self.assertEqual(index.counts(index.connect(self.home / "osc.db")), {})

    @unittest.expectedFailure
    def test_an_absurd_id_is_not_found(self):
        self.assertEqual(self.req(self.server(), "GET", "/photo/" + "9" * 30)[0], 404)


if __name__ == "__main__":
    unittest.main()

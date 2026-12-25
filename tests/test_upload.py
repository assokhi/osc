"""Upload, confirm, remove, and the catalog, against the fake tdl (docs/plan 09; T-10, T-20, NFR-1, NFR-2)."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from osc import app, config, crypt, index, pipeline, tg, tools

FAKE = str(Path(__file__).parent / "fakes" / "tdl_fake.py")


class ParseTest(unittest.TestCase):
    def test_titles_from_file_names(self):  # T-10
        cases = {
            "The.Wolf.Of.Wall.Street.2013.720p.BRRip.Hindi.English.MoviesVerse.B.mkv": ("The Wolf Of Wall Street", 2013),
            "Tom.And.Jerry.Shiver.Me.Whiskers.2006.Shiver.Me.Whiskers.720P.Web-Dl.mkv": ("Tom And Jerry Shiver Me Whiskers", 2006),
            "1917.2019.1080p.mkv": ("1917", 2019),
            "Dune Part Two (2024) [1080p].mp4": ("Dune Part Two", 2024),
            "Movie_Name.1080p.WEB-DL.mkv": ("Movie Name", None),
            "birthday party.mp4": ("birthday party", None),
        }
        for name, want in cases.items():
            self.assertEqual(pipeline.parse_title(name), want, name)

    def test_routing_folders_and_captions(self):
        self.assertEqual([pipeline.kind_for(n) for n in ("a.MKV", "b.mp4", "c.pdf", "d")], ["movie", "movie", "doc", "doc"])
        self.assertEqual(pipeline.clean_folder(" Taxes\\2025//Q1 "), "Taxes/2025/Q1")
        self.assertEqual(pipeline.clean_folder("../../.."), "")
        self.assertEqual(pipeline.caption("doc", "a.pdf"), "/a.pdf")
        self.assertEqual([pipeline.clean_category(x) for x in (" Anime ", "web_series", "#Holly-wood!!", "हिंदी फ़िल्में",
                                                               "x" * 40, "../..", None)],
                         ["Anime", "web series", "Holly wood", "हिंदी फ़िल्में", "x" * 30, "", ""])
        self.assertEqual(pipeline.caption("movie", "n.mkv", title="Naruto", tags=("Web Series",)), "Naruto\nn.mkv\n#Web_Series")
        for kind, cap, want in (
            ("doc", "Taxes/2025/a & b.pdf", {"folder": "Taxes/2025", "name": "a & b.pdf"}),
            ("doc", "/top.pdf", {"folder": "", "name": "top.pdf"}),
            ("doc", "Scan - application/pdf", {"folder": "", "name": "file.bin"}),  # uploaded outside osc
            ("movie", "Dune (2021)\nDune.2021.mkv", {"title": "Dune", "year": 2021, "name": "Dune.2021.mkv", "tags": []}),
            ("movie", "Home video\nclip.mp4", {"title": "Home video", "year": None, "name": "clip.mp4", "tags": []}),
            ("movie", "Tom.And.Jerry.2006.720P - video/matroska",
             {"title": "Tom And Jerry", "year": 2006, "name": "Tom.And.Jerry.2006.720P", "tags": []}),
            ("movie", "Naruto (2002)\nNaruto.mkv\n#Web_Series #Anime #Anime",
             {"title": "Naruto", "year": 2002, "name": "Naruto.mkv", "tags": ["Web Series", "Anime"]}),
            ("movie", "Sholay (1975)\nSholay.mkv\n#हिंदी_फ़िल्में",
             {"title": "Sholay", "year": 1975, "name": "Sholay.mkv", "tags": ["हिंदी फ़िल्में"]}),
        ):
            sent_as = "file.pdf" if cap.startswith("Taxes") else "top.pdf" if cap == "/top.pdf" else "file.bin"
            self.assertEqual(pipeline.describe(kind, 7, {"text": cap, "name": sent_as}), want, cap)

    def test_a_folder_name_with_a_dash_is_kept(self):
        self.assertEqual(pipeline.describe("doc", 7, {"text": "Bank - 2025/a.pdf", "name": "a.pdf"}),
                         {"folder": "Bank - 2025", "name": "a.pdf"})
        m = {"text": crypt.hide(bytes(32), "Bank - 2025/a.pdf"), "name": "0123456789abcdef.osc"}
        self.assertEqual(pipeline.describe("doc", 7, m, bytes(32)), {"folder": "Bank - 2025", "name": "a.pdf", "enc": 1})

    def test_a_caption_typed_in_telegram_is_not_a_folder(self):
        self.assertEqual(pipeline.describe("doc", 7, {"text": "Bill due 12/2025", "name": "bill.pdf"}),
                         {"folder": "", "name": "bill.pdf"})

    def test_a_year_in_the_title(self):
        self.assertEqual(pipeline.parse_title("Blade.Runner.2049.2017.1080p.mkv"), ("Blade Runner 2049", 2017))
        self.assertEqual(pipeline.parse_title("Wonder Woman 1984 (2020) [1080p].mkv"), ("Wonder Woman 1984", 2020))
        self.assertEqual(pipeline.parse_title("Heat.1995.Remastered.2017.mkv"), ("Heat", 1995), "only years side by side")

    def test_audio_tags_are_not_an_episode(self):
        self.assertEqual(pipeline.kind_for("Heat.1995.1080p.DDP5.1x264.mkv"), "movie")
        self.assertEqual(pipeline.parse_episode("the office 3x07.mp4"), ("the office", 3, 7))



    def test_captions_read_back_as_written(self):
        """What osc writes on Telegram is the only record of a file's folder, name and title."""
        names = ("a.pdf", "R&D, 📄 ünï.pdf", "#tag.txt", "no extension", "a - b.txt", "100% (final) [v2].mkv", "हिंदी.mkv")
        for name in names:
            for folder in ("", "Taxes", "A/B/C", "R&D #1", "(2024)"):
                got = pipeline.describe("doc", 7, {"text": pipeline.caption("doc", name, folder), "name": name})
                self.assertEqual(got, {"folder": folder, "name": name})
            for title, year, tags in (("Dune", 2021, ()), ("1917", None, ("Web Series",)), ("What? (Part 2)", 1999, ("Anime",))):
                cap = pipeline.caption("movie", name, title=title, year=year, tags=tags)
                want = {"title": title, "year": year, "name": name, "tags": list(tags)}
                self.assertEqual(pipeline.describe("movie", 7, {"text": cap, "name": name}), want)
                part = pipeline.describe("movie", 7, {"text": cap + pipeline.part_line(2, 3, "0123abcd", 99), "name": name})
                self.assertEqual(part, {**want, "part": 2, "parts": 3, "grp": "0123abcd", "total": 99})

    def test_big_files_split_into_parts_that_fit(self):
        for size in (1, pipeline.TG_LIMIT, pipeline.TG_LIMIT + 1, 5 * pipeline.TG_LIMIT - 1):
            sizes = pipeline.split(size)
            self.assertEqual((sum(sizes), len(sizes)), (size, -(-size // pipeline.TG_LIMIT)))
            self.assertLessEqual(max(sizes), pipeline.TG_LIMIT)

    def test_what_the_upload_sheet_shows(self):
        with tempfile.TemporaryDirectory() as d:
            for name, data, want in (("Friends.S02E05.mkv", b"v", ("series", "Friends", 2, 5, None, False)),
                                     ("bank statement.pdf", b"x", ("doc", "bank statement", 1, 1, None, True)),
                                     ("empty.txt", b"", ("doc", "empty", 1, 1, "It's empty.", False))):
                (Path(d) / name).write_bytes(data)
                p = pipeline.plan(str(Path(d) / name))
                self.assertEqual(tuple(p[k] for k in ("kind", "show", "season", "episode", "problem", "sensitive")), want)
            with mock.patch.object(pipeline, "TG_LIMIT", 3):
                for name, parts, problem in (("big.pdf", 2, True), ("big.mkv", 2, False)):
                    (Path(d) / name).write_bytes(b"12345")
                    p = pipeline.plan(str(Path(d) / name))
                    self.assertEqual((p["parts"], bool(p["problem"])), (parts, problem), "only a movie can go in parts")


class UploadCase(unittest.TestCase):
    def tg_delete(self, chat, ids):
        """osc.tg on the fake Telegram."""
        state = json.loads(self.state.read_text(encoding="utf-8"))
        state["messages"] = [m for m in state["messages"] if m["id"] not in set(ids)]
        self.state.write_text(json.dumps(state), encoding="utf-8")

    def tg_edit(self, chat, captions, done):
        for msg_id, caption in captions.items():
            state = json.loads(self.state.read_text(encoding="utf-8"))
            next(m for m in state["messages"] if m["id"] == msg_id)["text"] = caption
            self.state.write_text(json.dumps(state), encoding="utf-8")
            done(msg_id)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self._tmp.name).resolve()
        self.home, self.pc = root / "home", root / "pc"
        self.home.mkdir()
        self.pc.mkdir()
        self.state = root / "tdl_state.json"
        env = {"OSC_HOME": str(self.home), "OSC_TDL": json.dumps([sys.executable, FAKE]), "FAKE_TDL_STATE": str(self.state)}
        for patcher in (mock.patch.dict(os.environ, env), mock.patch.object(app, "LOCAL", root / "local"),
                        mock.patch.object(app.tools, "LOCAL", root / "local"),
                        mock.patch.object(app.tools, "TDL_DATA", root / "no-login"),  # never this PC's real sign-in
                        mock.patch.object(app.tools, "pdf_jpeg", side_effect=app.tools.ToolError("not in tests")),  # PowerShell is slow
                        mock.patch.multiple(tg, delete=self.tg_delete, edit=self.tg_edit)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        config.save(123, [{"topic": 3, "name": "Documents", "stream": False}, {"topic": 2, "name": "Movies", "stream": True}])
        self.cfg = config.load()

    def make(self, name, data=b"hello"):
        p = self.pc / name
        p.write_bytes(data)
        return p

    def remote(self):
        return json.loads(self.state.read_text(encoding="utf-8"))["messages"] if self.state.exists() else []

    def job(self, path, kind="doc", folder="", remove=True):
        return app._job({"path": str(path), "kind": kind, "folder": folder}, remove)


class UploadTest(UploadCase):
    def test_upload_confirm_remove(self):
        a = self.make("R&D notes, 📄 ünï.pdf", b"x" * 50)  # T-20: &, comma (tdl -p is CSV), emoji, unicode
        j = self.job(a, folder="Work/2026")
        pipeline.upload(self.cfg, j)
        self.assertEqual([(m["topic"], m["text"]) for m in self.remote()], [(3, "Work/2026/R&D notes, 📄 ünï.pdf")])
        self.assertEqual((j["msg_id"], j["kept"]), (1, None))
        self.assertFalse(a.exists(), "removed from the PC after Telegram confirmed it")
        self.assertIsInstance(j["pid"], int, "tdl's pid is kept for the progress bar")

    def test_signed_out_is_told_apart_from_other_failures(self):
        a = app.App()
        with mock.patch.object(tools, "_tdl", return_value=["no-such-tdl"]):
            self.assertFalse(a.account({"fresh": 1})["signed_out"])
        Path(f"{self.state}.signed_out").touch()
        self.assertEqual(a.account({"fresh": 1}), {"ok": False, "error": tools.SIGNED_OUT, "signed_out": True})
        f = self.make("a.pdf")
        a.upload({"files": [{"path": str(f), "kind": "doc"}], "remove_local": True})
        while a.uploads_poll()["running"]:
            time.sleep(0.05)
        self.assertEqual((a.uploads[-1]["state"], a.uploads[-1]["error"]), ("failed", tools.SIGNED_OUT))
        self.assertTrue(f.exists())

    def test_progress_counts_bytes_read(self):
        big = self.make("big.bin", b"z" * 4_000_000)
        before = tools.bytes_read(os.getpid())
        with open(big, "rb", buffering=0) as f:
            while f.read(65536):
                pass
        self.assertGreaterEqual(tools.bytes_read(os.getpid()) - before, 4_000_000)
        self.assertEqual(tools.bytes_read(0), 0, "no such process: 0, not an error")
        j = {"state": "uploading", "pid": os.getpid(), "bytes": 1}
        self.assertEqual(app._pct(j), 99, "never 100 until Telegram confirms")
        self.assertEqual(app._pct({**j, "state": "waiting"}), 0)

    def test_keep_when_asked_and_movies_go_to_movies(self):
        m = self.make("Dune.2021.1080p.mkv", b"v" * 10)
        j = app._job({"path": str(m), "kind": "movie", "title": "Dune", "year": 2021}, False)
        pipeline.upload(self.cfg, j)
        self.assertEqual([(r["topic"], r["text"]) for r in self.remote()], [(2, "Dune (2021)\nDune.2021.1080p.mkv")])
        self.assertTrue(m.exists())

    def test_retry_after_crash_does_not_upload_twice(self):  # NFR-2
        a = self.make("a.pdf")
        pipeline.upload(self.cfg, self.job(a, remove=False))
        j = self.job(a)
        pipeline.upload(self.cfg, j)  # e.g. osc died after the upload, before recording it
        self.assertEqual(len(self.remote()), 1)
        self.assertEqual((j["msg_id"], a.exists()), (1, True), "same name and size isn't proof of the same content: kept")
        self.assertIn("nothing was sent", j["kept"])

    def test_an_edited_file_of_the_same_size_goes_up_as_a_new_version(self):
        a = self.make("budget.csv", b"total,100")
        os.utime(a, (1_700_000_000, 1_700_000_000))
        pipeline.upload(self.cfg, self.job(a, remove=False))
        a.write_bytes(b"total,999")
        later = time.time() + 60  # edited after Telegram got the first version
        os.utime(a, (later, later))
        j = self.job(a)
        pipeline.upload(self.cfg, j)
        self.assertEqual(Path(f"{self.state}.2").read_bytes(), b"total,999")
        self.assertEqual((j["msg_id"], j["kept"], a.exists()), (2, None, False), "sent, confirmed, then removed")
        self.assertEqual(len(self.remote()), 2, "the first version stays")

    def test_an_older_message_never_confirms_a_new_version(self):
        a = self.make("a.pdf")
        pipeline.upload(self.cfg, self.job(a, remove=False))
        later = time.time() + 60
        os.utime(a, (later, later))
        with mock.patch.object(pipeline.tools, "upload"), self.assertRaises(pipeline.UploadError):
            pipeline.upload(self.cfg, self.job(a))  # nothing arrived: the first version must not stand in for it
        self.assertTrue(a.exists())

    def test_changed_after_picking_is_refused(self):
        a = self.make("a.pdf")
        j = self.job(a)
        a.write_bytes(b"edited meanwhile")
        with self.assertRaises(pipeline.UploadError):
            pipeline.upload(self.cfg, j)
        self.assertEqual(self.remote(), [])
        a.unlink()
        with self.assertRaises(pipeline.UploadError):
            pipeline.upload(self.cfg, j)

    def test_failed_upload_keeps_the_file(self):  # NFR-1
        a = self.make("a.pdf")
        with mock.patch.dict(os.environ, {"FAKE_TDL_FAIL_UP": "a.pdf"}), self.assertRaises(tools.ToolError):
            pipeline.upload(self.cfg, self.job(a))
        self.assertTrue(a.exists())

    def test_not_confirmed_keeps_the_file(self):
        a = self.make("a.pdf")
        with mock.patch.object(pipeline.tools, "upload"), self.assertRaises(pipeline.UploadError):
            pipeline.upload(self.cfg, self.job(a))  # "uploaded" but nothing arrived on Telegram
        self.assertTrue(a.exists())

    def test_free_local_guards(self):  # the only delete: every branch
        a = self.make("a.pdf")
        st = a.stat()
        good = {"size": st.st_size, "text": "/a.pdf"}
        self.assertEqual(pipeline.free_local(str(a), st.st_size, st.st_mtime_ns, None, "/a.pdf"),
                         "the Telegram copy is missing or different")
        self.assertIsNotNone(pipeline.free_local(str(a), st.st_size, st.st_mtime_ns, {**good, "size": 1}, "/a.pdf"))
        self.assertIsNotNone(pipeline.free_local(str(a), st.st_size, st.st_mtime_ns, good, "/b.pdf"))
        self.assertEqual(pipeline.free_local(str(a), st.st_size, st.st_mtime_ns + 1, good, "/a.pdf"),
                         "it changed during the upload")
        self.assertTrue(a.exists())
        self.assertIsNone(pipeline.free_local(str(a), st.st_size, st.st_mtime_ns, good, "/a.pdf"))
        self.assertFalse(a.exists())
        self.assertEqual(pipeline.free_local(str(a), st.st_size, st.st_mtime_ns, good, "/a.pdf"),
                         "it was already gone from this PC")

    def test_downloading_a_file_deleted_in_the_telegram_app_says_so(self):
        """tdl skips a deleted message and exits 0 without a file (tdl 0.20.4, app/dl/iter.go)."""
        pipeline.upload(self.cfg, self.job(self.make("a.pdf"), remove=False))
        self.state.write_text('{"next_id": 2, "messages": []}', encoding="utf-8")
        with self.assertRaisesRegex(tools.ToolError, "any more"):
            tools.download("123", 1, "a.pdf", self.pc / "out")

    def test_a_caption_too_long_for_telegram_is_refused_before_the_upload(self):
        with self.assertRaises(ValueError):
            self.job(self.make("a.pdf"), folder="/".join(["f" * 60] * 20))
        self.assertFalse(pipeline.too_long("x" * 1024))
        self.assertTrue(pipeline.too_long("x" * 1023 + "📄"), "Telegram counts an emoji as two")




class CatalogTest(UploadCase):
    def test_refresh_builds_and_replaces_the_catalog(self):
        pipeline.upload(self.cfg, self.job(self.make("a.pdf"), folder="Taxes", remove=False))
        pipeline.upload(self.cfg, app._job({"path": str(self.make("Dune.2021.mkv")), "kind": "movie"}, False))
        db = index.connect(self.home / "osc.db")
        pipeline.refresh(db, self.cfg)
        self.assertEqual([dict(r)["name"] for r in index.docs(db, "Taxes", "", 1)[0]], ["a.pdf"])
        movie = index.movies(db, "")[0]
        self.assertEqual((movie["title"], movie["year"], movie["topic"]), ("Dune", 2021, 2))
        self.state.write_text(json.dumps({"next_id": 9, "messages": []}), encoding="utf-8")  # deleted in Telegram
        pipeline.refresh(db, self.cfg)
        self.assertEqual(index.counts(db), {})

    def test_categories_filter_and_count(self):
        for name, cat in (("Naruto.mkv", "Anime"), ("Heat.1995.mkv", "Hollywood"), ("Akira.1988.mkv", "Anime"),
                          ("Clip.mp4", "")):
            app.pipeline.upload(self.cfg, app._job({"path": str(self.make(name, name.encode())), "kind": "movie",
                                                    "category": cat}, False))
        a = app.App()
        a.refresh({"force": 1})
        self.assertEqual(a.movies({})["categories"], [{"name": "Anime", "count": 2}, {"name": "Hollywood", "count": 1}])
        self.assertEqual(sorted(m["title"] for m in a.movies({"category": "anime"})["items"]), [],
                         "names are exact (as listed), not case-folded")
        self.assertEqual(sorted(m["title"] for m in a.movies({"category": "Anime"})["items"]), ["Akira", "Naruto"])
        self.assertEqual([m["title"] for m in a.movies({"category": ""})["items"]], ["Clip"])
        self.assertEqual(next(m for m in a.movies({})["items"] if m["title"] == "Heat")["tags"], ["Hollywood"])

    def test_app_queue_uploads_then_lists(self):
        a = app.App()
        a.upload({"files": [{"path": str(self.make("x.pdf")), "kind": "doc", "folder": "Inbox"},
                            {"path": str(self.make("y.pdf")), "kind": "doc"}], "remove_local": True})
        worker = a._worker  # the worker clears a._worker itself when it finishes
        if worker:
            worker.join(60)  # each fake upload starts several processes: slow when the PC is busy
        self.assertEqual([(j["state"], j["pct"]) for j in a.uploads_poll()["jobs"]], [("done", 100), ("done", 100)])
        self.assertEqual([i["name"] for i in a.docs({"folder": "Inbox"})["items"]], ["x.pdf"])
        self.assertEqual(a.folders()["folders"], ["Inbox"])
        self.assertEqual(os.listdir(self.pc), [], "both PC copies removed after confirmation")

    def test_searching_for_an_underscore(self):
        db = index.connect(self.home / "osc.db")
        index.replace_topic(db, 3, "doc", [{"msg_id": 1, "name": "a_b.pdf"}, {"msg_id": 2, "name": "axb.pdf"}])
        self.assertEqual([r["name"] for r in index.docs(db, "", "a_b", 1)[0]], ["a_b.pdf"])
        for wild in ("%", "\\"):
            self.assertEqual((index.docs(db, "", wild, 1)[1], index.recent(db, wild), index.movies(db, wild), index.episodes(db, None, wild)),
                             (0, [], [], []), wild)
        self.assertEqual([r["name"] for r in index.recent(db, "B.PDF")], ["axb.pdf", "a_b.pdf"], "any case")



class QueueTest(UploadCase):
    def finish(self, a):
        worker = a._worker
        if worker:
            worker.join(120)
        return [(j["name"], j["state"]) for j in a.uploads_poll()["jobs"]]

    def test_a_folder_added_while_uploading_can_be_uploaded_to(self):
        """The worker reads the settings for each file."""
        a, real = app.App(), pipeline.upload

        def upload(cfg, job):
            if job["name"] == "a.pdf":  # while this one uploads, a folder is added and used
                config.save(123, [*self.cfg["folders"], {"topic": 4, "name": "Work", "stream": False}])
                a.upload({"files": [{"path": str(self.make("b.pdf")), "kind": "doc", "topic": 4}]})
            real(cfg, job)
        with mock.patch.object(pipeline, "upload", upload):
            a.upload({"files": [{"path": str(self.make("a.pdf")), "kind": "doc"}]})
            self.assertEqual(self.finish(a), [("a.pdf", "done"), ("b.pdf", "done")])

    def test_one_unexpected_error_does_not_stop_the_queue(self):
        a, real = app.App(), pipeline.upload

        def upload(cfg, job):
            if job["name"] == "a.pdf":
                raise RuntimeError("anything")
            real(cfg, job)
        with mock.patch.object(pipeline, "upload", upload):
            a.upload({"files": [{"path": str(self.make(n)), "kind": "doc"} for n in ("a.pdf", "b.pdf")]})
            self.assertEqual(self.finish(a), [("a.pdf", "failed"), ("b.pdf", "done")])
        self.assertIn("app-error.log", a.uploads_poll()["jobs"][0]["error"])
        self.assertIn("RuntimeError: anything", (app.LOCAL / "app-error.log").read_text(encoding="utf-8"))
        self.assertFalse(a.uploads_poll()["running"])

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
        self.assertFalse((app.LOCAL / "temp").exists())


class FoldersTest(UploadCase):
    def test_uploads_go_to_the_picked_folder_and_removed_folders_leave_the_catalog(self):
        folders = [*self.cfg["folders"], {"topic": 4, "name": "Work", "stream": False}]
        config.save(123, folders)
        cfg = config.load()
        pipeline.upload(cfg, app._job({"path": str(self.make("a.pdf")), "kind": "doc", "topic": 4}, False))
        pipeline.upload(cfg, app._job({"path": str(self.make("b.pdf")), "kind": "doc"}, False))
        self.assertEqual([(m["topic"], m["text"]) for m in self.remote()], [(4, "/a.pdf"), (3, "/b.pdf")],
                         "the picked folder, else the first with Stream off")
        for bad in (2, 9, "4", True):  # a Stream folder, not in the Library, not a number
            with self.assertRaises(ValueError, msg=bad):
                app._job({"path": str(self.make("c.pdf")), "kind": "doc", "topic": bad}, False)
        with self.assertRaises(ValueError):
            app._job({"path": str(self.make("Dune.mkv")), "kind": "movie", "topic": 4}, False)
        db = index.connect(self.home / "osc.db")
        pipeline.refresh(db, cfg)
        self.assertEqual(sorted((r["topic"], r["name"]) for r in index.docs(db, "", "", 1)[0]), [(3, "b.pdf"), (4, "a.pdf")])
        config.save(123, self.cfg["folders"])  # Work removed from the Library: its file stays on Telegram
        pipeline.refresh(db, config.load())
        self.assertEqual([r["name"] for r in index.docs(db, "", "", 1)[0]], ["b.pdf"])
        self.assertEqual(len(self.remote()), 2)


class DeleteTest(UploadCase):
    def setUp(self):
        super().setUp()
        for name, folder in (("a.pdf", "Taxes"), ("b.pdf", "Taxes/2025"), ("c.pdf", "Tax"), ("top.pdf", "")):
            pipeline.upload(self.cfg, app._job({"path": str(self.make(name)), "kind": "doc", "folder": folder}, False))
        self.a = app.App()
        self.a.refresh({"force": 1})

    def ids(self, names):
        return [i["id"] for i in self.a.docs({"q": "."})["items"] if i["name"] in names]

    def test_upload_suggests_every_folder(self):
        self.assertEqual(self.a.folders({"all": "1"})["folders"], ["Tax", "Taxes", "Taxes/2025"])

    def test_folder_rows_sum_their_files(self):
        info = self.a.docs({})["folder_info"]
        self.assertEqual((info["Taxes"]["files"], info["Tax"]["files"]), (2, 1), "subfolders count, lookalikes don't")
        self.assertTrue(info["Taxes"]["size"] and info["Taxes"]["date"])

    def test_move_edits_captions_only(self):
        c = self.ids(["c.pdf"])
        self.assertEqual(self.a.move({"ids": c, "folder": "New/../Sub"}), {"moved": 1})
        self.assertIn("New/Sub/c.pdf", [m["text"] for m in self.remote()], "cleaned like an upload folder")
        self.assertEqual([i["name"] for i in self.a.docs({"folder": "New/Sub"})["items"]], ["c.pdf"])
        self.assertEqual(len(self.remote()), 4, "nothing uploaded or deleted")
        movie = self.make("Tom.And.Jerry.2006.mkv", b"t")
        pipeline.upload(self.cfg, app._job({"path": str(movie), "kind": "movie"}, False))
        self.a.refresh({"force": 1})
        tom = [m["id"] for m in self.a.movies({})["items"]]
        self.a.move({"ids": tom, "category": "Cartoon"})
        self.assertEqual(self.a.movies({})["categories"], [{"name": "Cartoon", "count": 1}])
        self.assertEqual(self.a.movies({})["items"][0]["title"], "Tom And Jerry", "title and year survive a move")
        for bad in ({"ids": tom, "folder": "X"}, {"ids": c, "category": "X"}, {"ids": [999], "folder": "X"},
                    {"ids": c}, {"ids": []}):
            with self.assertRaises(ValueError):
                self.a.move(bad)

    def test_folder_delete_takes_subfolders_but_not_lookalikes(self):
        self.assertEqual(self.a.delete({"folder": "Taxes"}), {"deleted": 2})
        self.assertEqual(sorted(m["text"] for m in self.remote()), ["/top.pdf", "Tax/c.pdf"])
        self.assertEqual(sorted(i["name"] for i in self.a.docs({"q": "."})["items"]), ["c.pdf", "top.pdf"])

    def test_only_listed_files_and_never_everything(self):
        for bad in ({"folder": ".."}, {"folder": ""}, {"ids": []}, {"ids": [999]}, {"ids": [True]}, {"ids": "1"}, {}):
            with self.assertRaises(ValueError, msg=bad):
                self.a.delete(bad)
        self.assertEqual(len(self.remote()), 4, "nothing deleted by bad requests")
        self.assertEqual(self.a.delete({"ids": self.ids({"top.pdf"})}), {"deleted": 1})
        self.assertEqual(len(self.remote()), 3)

    def test_a_move_too_long_for_telegram_moves_nothing(self):
        before = self.remote()
        with self.assertRaisesRegex(ValueError, "Nothing was moved"):
            self.a.move({"ids": self.ids(["a.pdf", "top.pdf"]), "folder": "/".join(["f" * 60] * 20)})
        self.assertEqual(self.remote(), before)

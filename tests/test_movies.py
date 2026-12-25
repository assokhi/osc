"""The movie shelf (docs/plan 09, G-7): posters, resume points, playback life cycle."""
import hashlib
import http.client
import json
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from osc import app
from tests.test_upload import UploadCase
from tests.test_view import free_port


class MovieCase(UploadCase):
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
        for name in ("Dune.2021.1080p.mkv", "Home.Video.mp4"):
            app.pipeline.upload(self.cfg, app._job({"path": str(self.make(name, b"v" * 64)), "kind": "movie"}, False))
        self.a = app.App()
        self.a.stream = app.Stream(free_port())
        self.addCleanup(self.a.stream.close)
        self.a.refresh({"force": 1})
        self.ids = {m["title"]: m["id"] for m in self.a.movies({})["items"]}

    def url(self, mid):
        return self.a._url(self.cfg["tg_chat"], mid)


class ShelfTest(MovieCase):
    def test_resume_points_and_lengths(self):
        dune = self.ids["Dune"]
        self.a.watch_later.mkdir(parents=True)
        (self.a.watch_later / hashlib.md5(self.url(dune).encode()).hexdigest().upper()).write_text(
            "# resume\nstart=1930.250000\nvolume=80\n", encoding="utf-8")
        self.a.posters.mkdir(parents=True)
        (self.a.posters / f"{dune}.json").write_text('{"duration": 3981.1}', encoding="utf-8")
        (self.a.posters / f"{dune}.jpg").write_bytes(b"\xff\xd8jpeg")
        items = {m["title"]: m for m in self.a.movies({})["items"]}
        self.assertEqual((items["Dune"]["resume"], items["Dune"]["duration"], items["Dune"]["poster"]), (1930.25, 3981.1, True))
        self.assertEqual((items["Home Video"]["resume"], items["Home Video"]["poster"]), (None, False))

    def test_poster_worker_makes_missing_posters_then_stops_the_stream(self):
        def fake_grab(url, out):
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"\xff\xd8" + url.encode())
            return 42.0
        with mock.patch.object(app.tools, "grab_poster", side_effect=fake_grab) as grab:
            self.a.posters_start()
            self.a._poster_worker.join(60)
        self.assertEqual(grab.call_count, 2)
        self.assertTrue(all(m["poster"] and m["duration"] == 42.0 for m in self.a.movies({})["items"]))
        self.assertIsNone(self.a.stream.proc, "stream stopped when the posters are done")
        self.assertFalse(self.a.stream.login.exists())

    def test_a_poster_that_fails_is_not_retried_in_a_loop(self):
        with mock.patch.object(app.tools, "grab_poster", side_effect=app.tools.ToolError("no frame")) as grab:
            self.a.posters_start()
            self.a._poster_worker.join(60)
        self.assertEqual(grab.call_count, 2)
        self.assertEqual(self.a.movies({})["poster_error"], "no frame")

    def test_category_folders_and_pages(self):
        d = self.a.movies({})
        self.assertEqual([(f["name"], f["count"]) for f in d["folders"]], [("", 2)], "no categories yet: one Other")
        self.a.move({"ids": [self.ids["Dune"]], "category": "Sci Fi"})
        d = self.a.movies({})
        self.assertEqual([(f["name"], f["count"]) for f in d["folders"]], [("Sci Fi", 1), ("", 1)])
        self.assertEqual([[m["title"] for m in f["items"]] for f in d["folders"]], [["Dune"], ["Home Video"]], "a row has its movies")
        with mock.patch.object(app, "MOVIE_PAGE", 1), mock.patch.object(app, "SHELF", 1):
            self.a.move({"ids": [self.ids["Home Video"]], "category": "Sci Fi"})
            p1, p2 = (self.a.movies({"category": "Sci Fi", "page": n}) for n in ("1", "2"))
            self.assertEqual((p1["pages"], p1["total"], len(p1["items"]), len(p2["items"])), (2, 2, 1, 1))
            self.assertNotEqual(p1["items"][0]["id"], p2["items"][0]["id"])
            self.assertEqual(self.a.movies({"category": "Sci Fi", "page": "99"})["page"], 2, "clamped to the last page")
            row = self.a.movies({})["folders"][0]
            self.assertEqual((row["count"], [m["id"] for m in row["items"]]), (2, [p1["items"][0]["id"]]), "a long row stops at SHELF")

    def test_deleting_a_movie_removes_its_poster(self):
        dune = self.ids["Dune"]
        self.a.posters.mkdir(parents=True)
        for ext in ("jpg", "json"):
            (self.a.posters / f"{dune}.{ext}").write_text("x", encoding="utf-8")
        self.a.delete({"ids": [dune]})
        self.assertEqual(list(self.a.posters.iterdir()), [])


class PlayTest(MovieCase):
    def fake_player(self, seconds):
        return mock.patch.object(app.tools, "play", side_effect=lambda url, title, wl: subprocess.Popen(
            [sys.executable, "-c", f"import time; time.sleep({seconds})"]))

    def test_one_movie_at_a_time_and_the_stream_stops_after(self):
        with self.fake_player(2) as play:
            self.a.play({"id": self.ids["Dune"]})
            self.assertEqual(play.call_args[0][:2], (self.url(self.ids["Dune"]), "Dune (2021)"))
            self.assertIsNotNone(self.a.stream.proc, "streaming while mpv plays")
            self.assertTrue(next(m for m in self.a.movies({})["items"] if m["title"] == "Dune")["playing"])
            with self.assertRaises(ValueError):
                self.a.play({"id": self.ids["Home Video"]})
            with self.assertRaises(ValueError):  # the stream belongs to the movie
                self.a.view({"id": self.ids["Home Video"]})
            self.a.player.wait(30)
        for _ in range(100):
            if self.a.stream.proc is None:
                break
            time.sleep(0.1)
        self.assertIsNone(self.a.stream.proc)
        self.assertIsNone(self.a.player_msg)

    def test_only_movies_play(self):
        doc = self.make("a.pdf")
        app.pipeline.upload(self.cfg, app._job({"path": str(doc), "kind": "doc"}, False))
        self.a.refresh({"force": 1})
        pdf = self.a.docs({})["items"][0]["id"]
        for bad in (pdf, 999, "1", True):
            with self.assertRaises(ValueError, msg=bad):
                self.a.play({"id": bad})

    def test_missing_mpv_is_a_clear_error(self):
        with mock.patch.object(app.tools, "mpv_exe", return_value=None), self.assertRaises(app.tools.ToolError) as e:
            self.a.play({"id": self.ids["Dune"]})
        self.assertIn("install line", str(e.exception))

    def test_a_broken_stream_ends_the_connection(self):
        """The relay keeps connections open (HTTP/1.1): without a hang-up the player would wait for the rest."""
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

    def test_the_stream_stops_when_the_player_cannot_start(self):
        with mock.patch.object(app.tools, "mpv_exe", return_value=None), self.assertRaises(app.tools.ToolError):
            self.a.play({"id": self.ids["Dune"]})
        self.assertIsNone(self.a.stream.proc)




class PosterRouteTest(MovieCase):
    def test_poster_route(self):
        srv = app.serve()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        srv.app.posters.mkdir(parents=True)
        (srv.app.posters / "7.jpg").write_bytes(b"\xff\xd8poster")

        def get(path):
            c = http.client.HTTPConnection(*srv.server_address, timeout=10)
            c.request("GET", path, headers={"Host": srv.host})
            r = c.getresponse()
            try:
                return r.status, r.getheader("Content-Type"), r.read()
            finally:
                c.close()
        self.assertEqual(get(f"/poster/7.jpg?t={srv.token}"), (200, "image/jpeg", b"\xff\xd8poster"))
        self.assertEqual(get("/poster/7.jpg")[0], 403)
        self.assertEqual(get(f"/poster/..%5C..%5Cosc.toml?t={srv.token}")[0], 404)
        self.assertEqual(get(f"/poster/8.jpg?t={srv.token}")[0], 404)


class ResumePointTest(MovieCase):
    def test_resume_point_reads_mpv_files(self):
        wl = self.a.watch_later
        self.assertIsNone(app.tools.resume_point(wl, "http://x/1"))
        wl.mkdir(parents=True)
        (wl / hashlib.md5(b"http://x/1").hexdigest().upper()).write_text("start=12.5\n", encoding="utf-8")
        self.assertEqual(app.tools.resume_point(wl, "http://x/1")[0], 12.5)


class PartsTest(MovieCase):
    """A movie over Telegram's limit: byte-for-byte parts that list, play, move and delete as one movie."""

    def setUp(self):
        super().setUp()
        self.data = bytes(range(256)) * 4 + b"end"  # 1027 bytes: 3 parts of 343, 342, 342 under a 400-byte limit
        limit = mock.patch.object(app.pipeline, "TG_LIMIT", 400)
        limit.start()
        self.addCleanup(limit.stop)
        self.path = self.make("Big.Movie.2020.mkv", self.data)
        app.pipeline.upload(self.cfg, app._job({"path": str(self.path), "kind": "movie", "category": "Anime"}, True))
        self.a.refresh({"force": 1})
        self.big = next(m for m in self.a.movies({})["items"] if m["title"] == "Big Movie")

    def parts(self):
        return [m for m in self.remote() if "osc-part" in m["text"]]

    def test_upload_in_parts_then_the_pc_copy_goes(self):
        parts = self.parts()
        self.assertEqual([p["size"] for p in parts], [343, 342, 342])
        self.assertEqual([p["text"].rsplit("\n", 1)[1].split()[1] for p in parts], ["1/3", "2/3", "3/3"])
        self.assertTrue(all(p["text"].endswith(" 1027") and "#Anime" in p["text"] for p in parts))
        self.assertFalse(self.path.exists(), "removed only after every part was confirmed")
        self.assertFalse((app.tools.LOCAL / "parts").exists() and any((app.tools.LOCAL / "parts").iterdir()),
                         "no temporary parts left behind")
        self.assertEqual((self.big["size"], self.big["missing"]), (app.pipeline.human(1027), False))
        self.assertEqual(self.a.movies({})["categories"], [{"name": "Anime", "count": 1}], "one movie, not three")
        self.assertEqual(self.a.state()["counts"]["movie"]["n"], 3, "Dune, Home Video and Big Movie")

    def test_a_retry_sends_nothing_twice(self):
        again = self.make("Again.2021.mkv", self.data)
        for _ in range(2):
            app.pipeline.upload(self.cfg, app._job({"path": str(again), "kind": "movie"}, False))
        self.assertEqual(len(self.parts()), 6)

    def test_relay_joins_the_parts_byte_for_byte(self):
        chat = self.cfg["tg_chat"]
        self.a.stream.ensure(chat, self.a._parts(app.index.get(self.a._db(), self.big["id"])))
        host, path = self.url(self.big["id"]).removeprefix("http://").split("/", 1)
        d, n = self.data, len(self.data)
        for rng, code, want in ((None, 200, d), ("bytes=0-", 206, d), ("bytes=300-450", 206, d[300:451]),
                                ("bytes=343-343", 206, d[343:344]), ("bytes=342-343", 206, d[342:344]),
                                ("bytes=684-685", 206, d[684:686]), ("bytes=-5", 206, d[-5:]),
                                ("bytes=1000-99999", 206, d[1000:]), (f"bytes={n}-", 416, b"")):
            c = http.client.HTTPConnection(host, timeout=30)
            c.request("GET", "/" + path, headers={"Range": rng} if rng else {})
            r = c.getresponse()
            self.assertEqual((r.status, r.read()), (code, want), rng)
            c.close()

    def test_move_and_delete_take_every_part(self):
        self.a.move({"ids": [self.big["id"]], "category": "Cartoon"})
        self.assertTrue(all("#Cartoon" in p["text"] and "osc-part" in p["text"] for p in self.parts()))
        self.assertEqual(next(m for m in self.a.movies({})["items"] if m["title"] == "Big Movie")["tags"], ["Cartoon"])
        self.a.delete({"ids": [self.big["id"]]})
        self.assertEqual(self.parts(), [])

    def test_two_copies_of_one_file_stay_apart(self):
        """Parts are joined by a hash of the PC file, so both copies share it."""
        path = self.make("Again.2021.mkv", self.data)
        for cat in ("Anime", "Cartoon"):
            app.pipeline.upload(self.cfg, app._job({"path": str(path), "kind": "movie", "category": cat}, False))
        self.a.refresh({"force": 1})
        copies = [m for m in self.a.movies({})["items"] if m["title"] == "Again"]
        self.assertEqual([m["missing"] for m in copies], [False, False])
        for move_first in (True, False):  # the same caption on both, then different ones
            groups = [app.index.group(self.a._db(), app.index.get(self.a._db(), m["id"])) for m in copies]
            self.assertEqual([[r["part"] for r in g] for g in groups], [[1, 2, 3], [1, 2, 3]])
            self.assertEqual(len({r["msg_id"] for g in groups for r in g}), 6)
            if move_first:
                self.a.move({"ids": [m["id"] for m in copies], "category": "Same"})
        self.a.delete({"ids": [copies[0]["id"]]})
        left = [m for m in self.parts() if "Again" in m["text"]]
        self.assertEqual(len(left), 3, "the other copy's three parts")
        self.assertEqual(self.a._parts(app.index.get(self.a._db(), copies[1]["id"])), [(m["id"], m["size"]) for m in left])

    def test_a_missing_part_shows_and_does_not_play(self):
        state = json.loads(self.state.read_text(encoding="utf-8"))
        state["messages"] = [m for m in state["messages"] if "osc-part 2/3" not in m["text"]]
        self.state.write_text(json.dumps(state), encoding="utf-8")
        self.a.refresh({"force": 1})
        self.assertTrue(next(m for m in self.a.movies({})["items"] if m["title"] == "Big Movie")["missing"])
        with self.assertRaises(ValueError) as e:
            self.a.play({"id": self.big["id"]})
        self.assertIn("Part 2 of 3", str(e.exception))

    def test_progress_counts_parts_already_sent(self):
        self.assertEqual(app._pct({"state": "preparing", "done": 343, "bytes": 1027}), 33)

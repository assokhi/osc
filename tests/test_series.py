"""Series (docs/plan 09, after D3): episodes in the movies topic, shows, Continue, watched and 'play next?'."""
import hashlib
import os
import subprocess
import sys
import time

from osc import app, pipeline
from tests.test_upload import UploadCase


class ParseTest(UploadCase):
    def test_episode_names(self):
        for name, want in (("Friends.S02E05.720p.mkv", ("Friends", 2, 5)), ("Doctor.Who.2005.S01E01.mkv", ("Doctor Who", 1, 1)),
                           ("the office 3x07 hdtv.mp4", ("the office", 3, 7)), ("Show - s1 e3.mkv", ("Show", 1, 3)),
                           ("Naruto Episode 12.mkv", ("Naruto", 1, 12)), ("Random Clip.mp4", ("Random Clip", 1, 1))):
            self.assertEqual(pipeline.parse_episode(name), want, name)
        self.assertEqual([pipeline.kind_for(n) for n in ("Friends.S02E05.mkv", "Star.Wars.Episode.4.1977.mkv", "a.pdf")],
                         ["series", "movie", "doc"], "only SxxEyy / NxNN suggest Series; 'Episode 4' could be a film")

    def test_caption_round_trip_and_show_names_stay_on_one_line(self):
        cap = pipeline.caption("series", "x.mkv", title="Grey's: Anatomy", season=2, episode=5)
        self.assertEqual({k: v for k, v in pipeline.describe("movie", 1, {"text": cap, "name": "x"}).items()
                          if k in ("kind", "title", "season", "episode", "name")},
                         {"kind": "series", "title": "Grey's: Anatomy", "season": 2, "episode": 5, "name": "x.mkv"})
        self.assertEqual(pipeline.clean_show("  Evil\nosc-ep 9 9\tshow "), "Evil osc-ep 9 9 show")

    def test_the_page_is_a_trust_boundary(self):
        f = self.make("Friends.S01E01.mkv", b"v")
        for bad in ({"season": -1}, {"season": "2"}, {"episode": True}, {"episode": 10000}, {"show": "  \n "}):
            with self.assertRaises(ValueError, msg=bad):
                app._job({"path": str(f), "kind": "series", **bad}, False)
        job = app._job({"path": str(f), "kind": "series", "show": "Friends\nosc-ep 7 7", "season": 3, "episode": 4}, False)
        self.assertEqual(job["caption"], "Friends osc-ep 7 7\nFriends.S01E01.mkv\nosc-ep 3 4", "one line: no fake marker")


class SeriesTest(UploadCase):
    def setUp(self):
        super().setUp()
        for name in ("Friends.S01E02.mkv", "Friends.S01E01.mkv", "Friends.S02E01.mkv", "Office.S01E01.mkv"):
            pipeline.upload(self.cfg, app._job({"path": str(self.make(name, name.encode())), "kind": "series"}, False))
        pipeline.upload(self.cfg, app._job({"path": str(self.make("Dune.2021.mkv", b"d")), "kind": "movie"}, False))
        self.a = app.App()
        self.a.refresh({"force": 1})
        self.eps = {e["label"]: e for e in self.a.series({"show": "Friends"})["episodes"]}

    def test_shows_and_episodes_in_order_apart_from_movies(self):
        shows = self.a.series({})["shows"]
        self.assertEqual([(s["name"], s["count"], s["seasons"]) for s in shows], [("Friends", 3, 2), ("Office", 1, 1)])
        self.assertEqual(list(self.eps), ["S1 E1", "S1 E2", "S2 E1"])
        self.assertEqual([m["title"] for m in self.a.movies({})["items"]], ["Dune"], "episodes aren't movies")
        self.assertEqual(self.a.state()["counts"]["series"]["n"], 4)

    def test_continue_follows_watched_and_resume_points(self):
        self.assertEqual(self.a.series({"show": "Friends"})["continue"]["label"], "Play S1 E1")
        self.a._mark_watched(self.eps["S1 E1"]["id"])
        self.assertEqual(self.a.series({"show": "Friends"})["continue"]["label"], "Play S1 E2")
        self.a.watch_later.mkdir(parents=True)
        url = self.a._url(self.cfg["tg_chat"], self.eps["S2 E1"]["id"])
        (self.a.watch_later / hashlib.md5(url.encode()).hexdigest().upper()).write_text("start=61\n", encoding="utf-8")
        self.assertEqual(self.a.series({"show": "Friends"})["continue"]["label"], "Continue S2 E1")
        for e in self.eps.values():
            self.a._mark_watched(e["id"])
        (self.a.watch_later / hashlib.md5(url.encode()).hexdigest().upper()).unlink()
        self.assertEqual(self.a.series({"show": "Friends"})["continue"]["label"], "Watch again from S1")

    def finish(self, label, seconds_ago, resume=False):
        row = app.index.get(self.a._db(), self.eps[label]["id"])
        url = self.a._url(self.cfg["tg_chat"], row["msg_id"])
        if resume:
            self.a.watch_later.mkdir(parents=True, exist_ok=True)
            (self.a.watch_later / hashlib.md5(url.encode()).hexdigest().upper()).write_text("start=9\n", encoding="utf-8")
        self.a.player = subprocess.Popen([sys.executable, "-c", "pass"])
        self.a._after_play(self.a.player, row, url, time.time() - seconds_ago)
        return row

    def test_home_continues_movies_and_episodes_last_stopped_first(self):
        self.assertEqual(self.a.home()["continue"], [])
        dune = self.a.movies({})["items"][0]["id"]
        self.a.watch_later.mkdir(parents=True)
        for n, mid in enumerate((dune, self.eps["S1 E2"]["id"])):  # Dune stopped first, the episode later
            f = self.a.watch_later / hashlib.md5(self.a._url(self.cfg["tg_chat"], mid).encode()).hexdigest().upper()
            f.write_text("start=61\n", encoding="utf-8")
            os.utime(f, (1_800_000_000 + n, 1_800_000_000 + n))
        h = self.a.home()
        self.assertEqual([(c["id"], c.get("label"), c["resume"]) for c in h["continue"]],
                         [(self.eps["S1 E2"]["id"], "S1 E2", 61.0), (dune, None, 61.0)])
        self.assertEqual([(f["name"], f["files"]) for f in h["library"]], [("Documents", 0), ("Movies", 5)], "a card per folder")
        self.assertEqual([(r["name"], r["where"]) for r in h["recent"]][:2],
                         [("Dune.2021.mkv", "Movies"), ("Office.S01E01.mkv", "Movies / Office")], "newest first, with its folder")
        self.assertEqual([r["name"] for r in self.a.home({"q": "friends"})["recent"]],
                         ["Friends.S02E01.mkv", "Friends.S01E01.mkv", "Friends.S01E02.mkv"], "search: every folder")

    def test_episodes_sent_from_the_telegram_app_join_their_show_in_their_folder(self):
        from osc import config
        st = self.state.read_text(encoding="utf-8")
        st = st.replace('"messages": [', '"messages": [{"id": 90, "topic": 4, "file": "Friends.S03E01.mkv", "size": 5, "text": ""}, '
                                         '{"id": 91, "topic": 2, "file": "Friends.S03E02.mkv", "size": 5, "text": "Friends.S03E02.mkv - video/x-matroska"}, ', 1)
        self.state.write_text(st, encoding="utf-8")  # no osc caption: the file name says it's an episode
        config.save(123, [*self.cfg["folders"], {"topic": 4, "name": "Series", "stream": True}])
        self.a.refresh({"force": 1})
        self.assertEqual([(s["name"], s["topic"], s["count"]) for s in self.a.series({})["shows"]],
                         [("Friends", 2, 4), ("Friends", 4, 1), ("Office", 2, 1)], "a show per Stream folder")
        self.assertEqual([e["label"] for e in self.a.series({"show": "Friends", "topic": "4"})["episodes"]], ["S3 E1"])
        self.assertEqual([s["name"] for s in self.a.series({"topic": "4"})["shows"]], ["Friends"])

    def test_played_to_the_end_marks_watched_and_offers_the_next(self):
        self.finish("S1 E2", 1500)
        up = self.a.series({"show": "Friends"})["up_next"]
        self.assertEqual((up["finished"], up["label"], up["id"]), ("S1 E2", "S2 E1", self.eps["S2 E1"]["id"]))
        self.assertTrue(next(e for e in self.a.series({"show": "Friends"})["episodes"] if e["label"] == "S1 E2")["watched"])
        self.a.upnext_clear()
        self.assertIsNone(self.a.series({})["up_next"])

    def test_closed_midway_or_a_glance_is_not_watched(self):
        self.finish("S1 E1", 1500, resume=True)  # mpv kept a resume point: closed midway
        self.finish("S1 E2", 5)  # a few seconds: not a real watch
        self.assertEqual([e["watched"] for e in self.a.series({"show": "Friends"})["episodes"]], [False, False, False])
        self.assertIsNone(self.a.up_next)
        self.finish("S2 E1", 1500)  # the last episode: watched, nothing next
        self.assertIsNone(self.a.up_next)

    def test_edit_details_moves_episodes_between_shows_and_seasons(self):
        self.a.move({"ids": [self.eps["S2 E1"]["id"]], "series": {"season": 1, "episode": 3}})
        self.assertEqual([e["label"] for e in self.a.series({"show": "Friends"})["episodes"]], ["S1 E1", "S1 E2", "S1 E3"])
        self.a.move({"ids": [self.eps["S1 E1"]["id"], self.eps["S1 E2"]["id"]], "series": {"show": "Friends (US)"}})
        self.assertEqual([(s["name"], s["count"]) for s in self.a.series({})["shows"]],
                         [("Friends", 1), ("Friends (US)", 2), ("Office", 1)])
        self.assertEqual(len(self.remote()), 5, "captions edited, nothing uploaded again")
        two = [self.eps["S1 E1"]["id"], self.eps["S1 E2"]["id"]]
        dune = self.a.movies({})["items"][0]["id"]
        for bad in ({"ids": two, "series": {"episode": 4}}, {"ids": [dune], "series": {"season": 1}},
                    {"ids": two, "series": {"season": "x"}}, {"ids": two, "series": {"show": ""}},
                    {"ids": two, "category": "Anime"}):
            with self.assertRaises(ValueError, msg=bad):
                self.a.move(bad)

    def test_deleting_a_season(self):
        self.a.delete({"ids": [self.eps["S1 E1"]["id"], self.eps["S1 E2"]["id"]]})
        self.assertEqual([e["label"] for e in self.a.series({"show": "Friends"})["episodes"]], ["S2 E1"])

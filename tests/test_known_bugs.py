"""Known bugs, found by the December 2026 test pass and not fixed yet. Each test states the right behaviour, so it
fails today: expectedFailure keeps the suite (and a release) green. Fixing a bug turns its test into an "unexpected
success", which fails the run: then delete the decorator and move the test next to the others for that code."""
import os
import unittest

from osc import app, crypt, index, pipeline
from tests.test_crypt import K
from tests.test_movies import MovieCase
from tests.test_upload import UploadCase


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


if __name__ == "__main__":
    unittest.main()

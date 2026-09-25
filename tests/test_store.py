"""Store pipeline end to end against the fake tdl (T-01..T-07, T-20..T-22 from docs/plan 06)."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from osc import cli, config, index, pipeline, tools

FAKE = str(Path(__file__).parent / "fakes" / "tdl_fake.py")


class StoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self._tmp.name).resolve()  # CI's temp is an 8.3 short path; osc stores resolved paths
        self.home, self.docs = root / "home", root / "Docs"
        self.home.mkdir()
        (self.docs / "2019").mkdir(parents=True)
        self.state = root / "tdl_state.json"
        env = {"OSC_HOME": str(self.home), "OSC_TDL": json.dumps([sys.executable, FAKE]),
               "FAKE_TDL_STATE": str(self.state)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        self.write_config()

    def write_config(self, extra=""):
        (self.home / "osc.toml").write_text(f'tg_chat = "-100123"\ndocs_topic = 3\n{extra}', encoding="utf-8")

    def osc(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(list(argv))
        return code, out.getvalue()

    def remote(self):
        return json.loads(self.state.read_text(encoding="utf-8"))["messages"] if self.state.exists() else []

    def db(self):
        return index.connect(self.home / "osc.db")

    def make(self, rel, data=b"hello"):
        p = self.docs / rel
        p.write_bytes(data)
        return p

    # --- happy path ------------------------------------------------------------------

    def test_upload_verify_free(self):
        a = self.make("2019/tax form.pdf")
        b = self.make("R&D notes, 📄 ünï.txt", b"x" * 50)  # T-20: &, comma (tdl -p is CSV), emoji, unicode
        self.assertEqual(self.osc("add", str(self.docs), "--kind", "docs")[0], 0)
        code, out = self.osc("sync")
        self.assertEqual(code, 0, out)
        captions = sorted(m["text"] for m in self.remote())
        self.assertEqual(captions, ["Docs/2019/tax form.pdf", "Docs/R&D notes, 📄 ünï.txt"])
        self.assertTrue(a.exists() and b.exists(), "plain sync must not delete anything")

        code, out = self.osc("sync", "--free", "--yes")
        self.assertEqual(code, 0, out)
        self.assertFalse(a.exists() or b.exists())
        self.assertEqual(len(index.in_state(self.db(), "FREED")), 2)

    def test_second_sync_does_not_reupload(self):  # T-07
        self.make("a.pdf")
        self.osc("add", str(self.docs), "--kind", "docs")
        self.osc("sync")
        self.osc("sync")
        self.assertEqual(len(self.remote()), 1)

    def test_missing_folder_is_reported(self):
        self.make("a.pdf")
        self.osc("add", str(self.docs), "--kind", "docs")
        self.docs.rename(self.docs.with_name("Renamed"))
        code, out = self.osc("sync")
        self.assertEqual(code, 1, out)
        self.assertIn("Folder not found", out)

    def test_crash_after_upload_is_not_reuploaded(self):  # T-05: uploaded, but osc died before recording it
        p = self.make("a.pdf")
        self.osc("add", str(self.docs), "--kind", "docs")
        tools.upload("-100123", 3, str(p), "Docs/a.pdf")
        code, _ = self.osc("sync")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.remote()), 1)
        self.assertEqual(len(index.in_state(self.db(), "TG_OK")), 1)

    # --- safety: nothing leaves the disk unless Telegram has it -----------------------

    def test_failed_upload_is_never_freed(self):  # T-01
        p = self.make("a.pdf")
        self.osc("add", str(self.docs), "--kind", "docs")
        with mock.patch.dict(os.environ, {"FAKE_TDL_FAIL_UP": "a.pdf"}):
            code, out = self.osc("sync", "--free", "--yes")
        self.assertEqual(code, 1, out)
        self.assertTrue(p.exists())
        self.assertEqual(len(index.in_state(self.db(), "NEW")), 1)

    def test_dry_run_period_deletes_nothing(self):  # T-04
        self.write_config("dry_run_until = 2999-01-01\n")
        p = self.make("a.pdf")
        self.osc("add", str(self.docs), "--kind", "docs")
        code, out = self.osc("sync", "--free", "--yes")
        self.assertEqual(code, 3, out)
        self.assertIn("would delete 1", out)
        self.assertTrue(p.exists())

    def test_message_deleted_on_telegram_is_reuploaded(self):  # T-03
        p = self.make("a.pdf")
        self.osc("add", str(self.docs), "--kind", "docs")
        self.osc("sync")
        self.state.write_text(json.dumps({"next_id": 50, "messages": []}), encoding="utf-8")
        code, out = self.osc("sync")
        self.assertEqual(code, 0, out)
        self.assertEqual([m["id"] for m in self.remote()], [50], "must upload again")
        self.assertTrue(p.exists())

    def test_empty_and_too_big_stay_local(self):
        e = self.make("empty.txt", b"")
        big = self.make("big.bin", b"y" * 100)
        self.osc("add", str(self.docs), "--kind", "docs")
        with mock.patch.object(pipeline, "TG_LIMIT", 99):
            _code, out = self.osc("sync", "--free", "--yes")
        self.assertTrue(e.exists() and big.exists())
        self.assertEqual(self.remote(), [])
        self.assertIn("over 2 GB", out)

    def test_sensitive_names_warned(self):
        self.make("Passport scan.pdf")
        self.osc("add", str(self.docs), "--kind", "docs")
        self.assertIn("Looks sensitive", self.osc("sync")[1])

    # --- free_local: every guard branch (100% branch target) --------------------------

    def _uploaded_row(self):
        p = self.make("a.pdf")
        self.osc("add", str(self.docs), "--kind", "docs")
        self.osc("sync")
        db = self.db()
        return db, index.get_file(db, str(p)), p

    def test_free_local_guards(self):
        db, row, p = self._uploaded_row()
        remote = tools.export("-100123", 3)
        self.assertEqual(pipeline.free_local(db, row, remote, dry_run=True), "dry-run")
        self.assertEqual(pipeline.free_local(db, row, {}, dry_run=False), "Telegram copy missing or different")
        wrong = {row["tg_msg_id"]: dict(remote[row["tg_msg_id"]], size=1)}
        self.assertEqual(pipeline.free_local(db, row, wrong, dry_run=False), "Telegram copy missing or different")
        p.write_bytes(b"edited after upload")  # T-02
        self.assertEqual(pipeline.free_local(db, row, remote, dry_run=False), "changed since upload")
        p.unlink()
        self.assertEqual(pipeline.free_local(db, row, remote, dry_run=False), "already gone from disk")
        index.set_state(db, row["path"], "NEW")
        self.assertEqual(pipeline.free_local(db, index.get_file(db, row["path"]), remote, dry_run=False),
                         "not confirmed on Telegram")

    def test_unknown_export_shape_never_verifies(self):
        self.assertIsNone(tools.raw_size({"Media": {"Photo": {}}}))
        self.assertIsNone(tools.raw_size(None))

    # --- config and folders (T-21, T-22) ------------------------------------------------

    def test_bad_config_names_the_field(self):
        (self.home / "osc.toml").write_text('tg_chat = "mygroup"\ndocs_topic = 3\n', encoding="utf-8")
        with self.assertRaisesRegex(config.ConfigError, "tg_chat"):
            config.load()
        (self.home / "osc.toml").write_text('tg_chat = "-100123"\ndocs_topic = 0\n', encoding="utf-8")
        with self.assertRaisesRegex(config.ConfigError, "docs_topic"):
            config.load()
        (self.home / "osc.toml").unlink()
        self.assertEqual(self.osc("sync")[0], 2)

    def test_add_rejects_overlap_and_duplicate_names(self):
        self.assertEqual(self.osc("add", str(self.docs), "--kind", "docs")[0], 0)
        self.assertEqual(self.osc("add", str(self.docs / "2019"), "--kind", "docs")[0], 2)
        other = Path(self._tmp.name) / "elsewhere" / "Docs"
        other.mkdir(parents=True)
        self.assertEqual(self.osc("add", str(other), "--kind", "docs")[0], 2)

    def test_second_run_is_locked_out(self):
        self.make("a.pdf")
        self.osc("add", str(self.docs), "--kind", "docs")
        with cli._run_lock(), self.assertRaises(SystemExit):
            self.osc("sync")


if __name__ == "__main__":
    unittest.main()

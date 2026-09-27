"""Static guards: deletes may only happen in approved functions (docs/plan 05, delete-call guard)."""
import ast
import json
import re
import unittest
from pathlib import Path

from osc import tools

SRC = Path(__file__).parent.parent / "osc"
ALLOWED = {("pipeline.py", "free_local"),  # the only function that deletes a user file
           ("tools.py", "remove_own")}  # osc's own leftovers, refused outside %LOCALAPPDATA%\osc
DELETE_CALLS = {"remove", "unlink", "rmtree", "rmdir", "removedirs"}
FIXTURE = Path(__file__).parent / "fixtures" / "export_real.json"


class DeleteGuard(unittest.TestCase):
    def test_deletes_only_in_allowed_functions(self):
        found = []
        for f in SRC.glob("*.py"):
            tree = ast.parse(f.read_text(encoding="utf-8"))
            for fn in ast.walk(tree):
                if not isinstance(fn, ast.FunctionDef):
                    continue
                for node in ast.walk(fn):
                    if isinstance(node, ast.Call) and getattr(node.func, "attr", None) in DELETE_CALLS:
                        found.append((f.name, fn.name))
        self.assertTrue(found, "guard is not seeing any calls, check it")
        self.assertEqual(set(found) - ALLOWED, set(), "delete call outside an approved function")


class ExportContract(unittest.TestCase):
    @unittest.skipUnless(FIXTURE.exists(), "needs a real `tdl chat export --raw` capture from M0")
    def test_real_export_sizes_parse(self):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        media = [m for m in data["messages"] if m.get("file")]
        self.assertTrue(media)
        for m in media:
            self.assertIsInstance(tools.raw_size(m.get("raw")), int, f"message {m['id']}")


if __name__ == "__main__":
    unittest.main()


class ReleasePins(unittest.TestCase):
    def test_installer_downloads_match_tools_lock(self):
        root = SRC.parent
        lock = {m[1]: (m[2], m[3]) for m in re.finditer(r"^(\w+)\s+(\S+)\s.*?([0-9a-f]{64})\s*$",
                                                          (root / "tools.lock").read_text(encoding="utf-8"), re.MULTILINE)}
        install = (root / "release" / "install.ps1").read_text(encoding="utf-8")
        release = (root / "release" / "release.ps1").read_text(encoding="utf-8")
        self.assertIn(f"/v{lock['tdl'][0]}/tdl_Windows_64bit.zip", install)
        self.assertIn(lock["tdl"][1], install)
        self.assertIn(f"/{lock['python'][0]}/python-{lock['python'][0]}-embed-amd64.zip", release)
        self.assertIn(lock["python"][1], release)
        self.assertIn(f"/mpv-{lock['mpv'][0]}-x86_64.7z", install)
        self.assertIn(lock["mpv"][1], install)
        gomod = (root / "ext" / "tdl-osc" / "go.mod").read_text(encoding="utf-8")
        self.assertIn(f"github.com/iyear/tdl/extension v{lock['tdl'][0]}", gomod, "rebuild tdl-osc for the pinned tdl")


class TelegramDeleteGuard(unittest.TestCase):
    def test_telegram_deletes_have_one_door(self):
        """Only tools.delete_messages runs `tdl osc delete`, and only App.delete calls it."""
        builders, callers = [], []
        for f in SRC.glob("*.py"):
            tree = ast.parse(f.read_text(encoding="utf-8"))
            for fn in ast.walk(tree):
                if not isinstance(fn, ast.FunctionDef):
                    continue
                for node in ast.walk(fn):
                    if isinstance(node, ast.List) and [getattr(e, "value", None) for e in node.elts[:2]] == ["osc", "delete"]:
                        builders.append((f.name, fn.name))
                    if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "delete_messages":
                        callers.append((f.name, fn.name))
        self.assertEqual(set(builders), {("tools.py", "delete_messages")})
        self.assertEqual(set(callers), {("app.py", "delete")})

    def test_telegram_edits_have_one_door(self):
        """Only tools.edit_caption runs `tdl osc edit`, and only App.move calls it."""
        builders, callers = [], []
        for f in SRC.glob("*.py"):
            for fn in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if not isinstance(fn, ast.FunctionDef):
                    continue
                for node in ast.walk(fn):
                    if isinstance(node, ast.List) and [getattr(e, "value", None) for e in node.elts[:2]] == ["osc", "edit"]:
                        builders.append((f.name, fn.name))
                    if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "edit_caption":
                        callers.append((f.name, fn.name))
        self.assertEqual(set(builders), {("tools.py", "edit_caption")})
        self.assertEqual(set(callers), {("app.py", "move")})

"""Static guards: deletes may only happen in approved functions (docs/plan 05, delete-call guard)."""
import ast
import json
import unittest
from pathlib import Path

from osc import tools

SRC = Path(__file__).parent.parent / "osc"
ALLOWED = {("pipeline.py", "free_local"), ("cli.py", "_setup_log")}  # user files / osc's own old logs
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

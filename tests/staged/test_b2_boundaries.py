"""Hosted operation ownership, mechanically. Written by Claude Code, held on the host.

hosted.py owns the hosted operation lifecycle; watch.py only observes a run. The runner orchestrates and
never talks to GitHub Actions itself. Import and interval-writer rules are in tests/test_boundaries.py.
"""
import ast
from pathlib import Path
import unittest

import codeos2

PACKAGE = Path(codeos2.__file__).parent


def strings(name):
    return {node.value for node in ast.walk(ast.parse((PACKAGE / f"{name}.py").read_text()))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)}


class HostedOwnership(unittest.TestCase):
    def test_only_hosted_and_watch_invoke_github_actions(self):
        for path in sorted(PACKAGE.glob("*.py")):
            with self.subTest(module=path.stem):
                if path.stem not in ("hosted", "watch"):
                    self.assertNotIn("gh", strings(path.stem), "Only hosted.py dispatches, observes or cancels runs")
        self.assertIn("gh", strings("hosted"))

    def test_hosted_lifecycle_lives_in_hosted(self):
        defined = {node.name for node in ast.parse((PACKAGE / "hosted.py").read_text()).body
                   if isinstance(node, ast.FunctionDef)}
        self.assertTrue({"dispatch", "resume"} <= defined)
        imports = {alias.name for node in ast.walk(ast.parse((PACKAGE / "runner.py").read_text()))
                   if isinstance(node, ast.ImportFrom) and node.module == "watch" for alias in node.names}
        self.assertEqual(imports, set(), "The runner reaches hosted runs only through hosted.py")


if __name__ == "__main__":
    unittest.main()

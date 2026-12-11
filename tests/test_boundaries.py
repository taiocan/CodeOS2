"""Mechanically protected module boundaries. Written by Claude Code, held on the host.

QEMU supervision is its own module and the only writer of guest intervals. Lower modules never
depend on orchestration.
"""
import ast
from pathlib import Path
import unittest

import codeos2

PACKAGE = Path(codeos2.__file__).parent
# Internal imports each module may use. runner orchestrates and may use any of them.
ALLOWED = {
    "accept": set(),
    "dashboard": set(),
    "budget": {"dashboard"},
    "relay": {"budget", "dashboard"},
    "watch": {"dashboard"},
    "vm": {"accept", "budget", "dashboard", "relay"},
    "hosted": {"accept", "budget", "dashboard", "relay", "watch"},
}


def tree(name):
    return ast.parse((PACKAGE / f"{name}.py").read_text())


def internal_imports(name):
    found = set()
    for node in ast.walk(tree(name)):
        if isinstance(node, ast.ImportFrom):
            if node.level == 1:
                found |= {node.module} if node.module else {alias.name for alias in node.names}
            elif (node.module or "").startswith("codeos2"):
                found |= {node.module.split(".")[1]} if "." in node.module else {a.name for a in node.names}
        elif isinstance(node, ast.Import):
            found |= {a.name.split(".")[1] for a in node.names if a.name.startswith("codeos2.")}
    return found


class Boundaries(unittest.TestCase):
    def test_modules_import_only_their_allowed_dependencies(self):
        modules = {path.stem for path in PACKAGE.glob("*.py")} - {"__init__"}
        self.assertTrue(set(ALLOWED) - {"hosted"} <= modules, set(ALLOWED) - modules)  # hosted.py arrives with the next commit.
        for name in sorted(modules - {"runner"}):
            with self.subTest(module=name):
                self.assertIn(name, ALLOWED, "A new module needs an approved boundary")
                self.assertLessEqual(internal_imports(name), ALLOWED[name])

    def test_qemu_supervision_lives_in_vm(self):
        defined = {node.name for node in tree("vm").body if isinstance(node, (ast.ClassDef, ast.FunctionDef))}
        self.assertTrue({"GuestActivity", "lock_holder", "threads_stopped"} <= defined)
        runner = {node.name for node in tree("runner").body if isinstance(node, (ast.ClassDef, ast.FunctionDef))}
        self.assertFalse({"GuestActivity", "lock_holder", "threads_stopped", "proc_stat"} & runner)

    def test_only_vm_writes_guest_intervals(self):
        for path in sorted(PACKAGE.glob("*.py")):
            if path.stem in ("budget", "vm", "hosted"):
                continue
            calls = [node for node in ast.walk(ast.parse(path.read_text())) if isinstance(node, ast.Call)
                     and getattr(node.func, "id", getattr(node.func, "attr", None)) == "reconcile_interval"]
            with self.subTest(module=path.stem):
                self.assertEqual(calls, [], "Guest time is charged only by QEMU supervision")


if __name__ == "__main__":
    unittest.main()

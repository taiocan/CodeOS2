"""Mechanically protected module boundaries. Written by Claude Code, held on the host.

QEMU supervision is its own module and the only writer of guest intervals. Lower modules never
depend on orchestration.
"""
import ast
from pathlib import Path
import unittest

import codeos2

PACKAGE = Path(codeos2.__file__).parent
# Allowed module dependencies are defined once in codeos2/architecture.json and enforced by
# tests/test_architecture.py (CO2-006-A, owner-authorized); this file keeps the QEMU and guest-interval boundaries.


def tree(name):
    return ast.parse((PACKAGE / f"{name}.py").read_text())


class Boundaries(unittest.TestCase):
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

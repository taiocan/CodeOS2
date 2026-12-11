"""Production runner cancellation with a real child and a controlled guest reply.

Stopping the local SSH client does not establish guest termination. Only a guest
reply about the same execution attempt does. test_b1_guest_termination.py
establishes what that reply means in the real guest.
"""
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from codeos2 import budget, runner


class CancellationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "contract.json").write_text(json.dumps({
            "intent": "pilot", "interface": "fixture", "checks": ["journey"],
        }))
        self.state = self.root / ".codeos2"
        self.state.mkdir()
        self.enterContext(patch("codeos2.dashboard.DATABASE", self.state / "events.sqlite3"))
        self.processes = []
        self.confirmations = 0
        self.addCleanup(self.kill_children)

    def kill_children(self):
        for process in self.processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=2)

    def operation(self):
        with sqlite3.connect(self.state / "events.sqlite3") as db:
            (identity,), = db.execute("SELECT operation_id FROM intervals").fetchall()
        return identity

    def resume(self, guest_state):
        real_popen = subprocess.Popen

        def local_child(command, *args, **kwargs):
            ssh = command.index("ssh")
            self.assertIn(self.operation(), command[-1], "The guest must know which attempt it runs")
            process = real_popen([*command[:ssh], "/bin/sleep", "12"], *args, **kwargs)
            self.processes.append(process)
            return process

        def guest(vm, *args, **kwargs):
            if guest_state == "unreachable":
                raise subprocess.CalledProcessError(255, "ssh")
            if any(self.operation() in str(arg) for arg in args):
                self.confirmations += 1
                if guest_state == "running":
                    raise subprocess.CalledProcessError(1, "guest")
            return SimpleNamespace(stdout=b"")

        args = SimpleNamespace(project=self.project, vm="pilot", guest_repo="/guest", resume=True)
        with (
            patch.object(runner, "Path", side_effect=lambda path: self.root / path),
            patch.object(runner, "git", side_effect=["base", "base refs/heads/main", ""]),
            patch.object(runner, "guest", side_effect=guest),
            patch.object(runner.subprocess, "Popen", side_effect=local_child),
            self.assertRaises((ValueError, TimeoutError, subprocess.SubprocessError)),
        ):
            runner.run(args, lambda: None)

    def expire(self, guest_state):
        expiry = time.time() + 3
        budget.ledger(initialize=True, durable=True, expiry=expiry)
        runner.save_session(self.state / "session.json", {
            "project": str(self.project), "base": "base", "vm": "pilot",
            "guest_repo": "/guest", "deadline": expiry, "freehand_session": "native", "attempt": 0,
        })
        before = time.monotonic()
        self.resume(guest_state)
        self.assertEqual(len(self.processes), 1)
        self.assertIsNotNone(self.processes[0].poll(), "The local child must stop")
        self.assertLess(time.monotonic() - before, 9)

    def assert_closed(self):
        active = budget.snapshot()["active"]
        self.assertGreater(active, 0)
        time.sleep(0.1)
        self.assertEqual(budget.snapshot()["active"], active)
        return active

    def test_expiry_stops_running_child_and_closes_interval(self):
        self.expire("stopped")
        self.assertGreater(self.confirmations, 0, "Closure needs a guest reply about this attempt")
        self.assert_closed()

    def test_unestablished_guest_termination_keeps_charging_until_confirmed(self):
        for guest_state in ("unreachable", "running"):
            with self.subTest(guest=guest_state):
                self.doCleanups()
                self.setUp()
                self.expire(guest_state)
                active = budget.snapshot()["active"]
                self.assertGreater(active, 0)
                time.sleep(0.1)
                unresolved = budget.snapshot()["active"]
                self.assertGreater(unresolved, active, "Unconfirmed guest work must stay charged")
                # Expiry blocks new work. It must not block reconciling the old work.
                self.resume("stopped")
                self.assertEqual(len(self.processes), 1, "Reconciliation must not launch work")
                self.assertGreaterEqual(self.assert_closed(), unresolved,
                                        "Late confirmation must not refund uncertain time")

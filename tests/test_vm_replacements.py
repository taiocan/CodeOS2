"""Replacement checks for B1 guarantees that were expressed through per-attempt intervals.

Written by Claude Code, held on the host. A real process stands in for QEMU and holds the
pidfile lock, as in test_b1_vm_accounting.py. Guest time is charged only through it.
"""
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from codeos2 import budget, runner
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal

# Wherever QEMU supervision is defined (runner today, vm after extraction).
supervision = sys.modules[runner.GuestActivity.__module__]

MONTH = 30 * 24 * 3600
VM = """
import fcntl, os, sys, time
stream = open(sys.argv[-1], "a+")
fcntl.lockf(stream, fcntl.LOCK_EX)
stream.truncate(0)
stream.write(f"{os.getpid()}\\n")
stream.flush()
time.sleep(60)
"""


def state(pid):
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]


class Replacements(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(root)
        Path(".codeos2/guest").mkdir(parents=True)
        Path(".codeos2/live-approved-base").write_text("base\n")
        self.enterContext(patch(f"{JOURNAL}.DATABASE", root / ".codeos2/events.sqlite3"))
        self.pidfile = root / ".codeos2/guest/qemu.pid"
        self.vm = subprocess.Popen(["qemu-system-x86_64", "-c", VM, "-pidfile", str(self.pidfile)],
                                   executable=sys.executable)
        self.addCleanup(self.vm.wait)
        self.addCleanup(self.vm.kill)
        for _ in range(200):
            if self.pidfile.exists() and self.pidfile.read_text().endswith("\n"):
                break
            time.sleep(0.02)
        self.vm.send_signal(signal.SIGSTOP)
        while state(self.vm.pid) != "T":
            time.sleep(0.01)

    def start(self, body=lambda *args: time.sleep(0.05)):
        with (patch.object(runner, "ensure_dashboard", return_value="fixture"),
              patch.object(runner, "git", return_value="base"),
              patch.object(runner, "run", side_effect=body)):
            runner.start(SimpleNamespace(vm="pilot", guest_repo="/guest", project="project", resume=True))

    def intervals(self):
        with sqlite3.connect(".codeos2/events.sqlite3") as db:
            return db.execute("SELECT observation_id, operation_id, started_at, ended_at FROM intervals "
                              "ORDER BY started_at").fetchall()

    def test_each_guest_run_has_its_own_interval_and_observations_replay(self):
        """Replaces test_retry_uses_distinct_interval_and_old_observations_replay."""
        budget.ledger(initialize=True, durable=True)
        self.start()
        self.start()
        intervals = self.intervals()
        self.assertEqual(len(intervals), 2, "Each guest run needs a distinct interval")
        self.assertNotEqual(intervals[0][0], intervals[1][0])
        self.assertTrue(all(row[1].startswith("qemu:") and row[3] is not None for row in intervals))
        active = budget.snapshot()["active"]
        with sqlite3.connect(".codeos2/events.sqlite3") as db:
            observations = db.execute("SELECT observation_id, operation_id, started_at, ended_at "
                                      "FROM interval_terminations").fetchall()
        self.assertEqual(len(observations), 2)
        for observation in observations:
            budget.reconcile_interval(*observation)
        self.assertEqual((self.intervals(), budget.snapshot()["active"]), (intervals, active))

    def test_durable_authorization_resumes_after_a_long_pause(self):
        """Replaces test_durable_authorization_resumes_after_a_long_pause (per-attempt form)."""
        for age in (0, MONTH):
            with self.subTest(age=age):
                Path(".codeos2/events.sqlite3").unlink(missing_ok=True)
                with patch("time.time", return_value=time.time() - age):
                    started, _ = budget.ledger(initialize=True, durable=True)
                budget.reconcile_interval("earlier", "earlier", started, started + 100)
                cutoffs = []
                real_timer = supervision.Timer

                def timer(seconds, *args, **kwargs):
                    cutoffs.append(seconds)
                    return real_timer(seconds, *args, **kwargs)

                with patch.object(supervision, "Timer", side_effect=timer):
                    self.start()
                self.assertEqual(len(cutoffs), 1)
                self.assertGreater(cutoffs[0], budget.SECONDS - 110)
                self.assertLessEqual(cutoffs[0], budget.SECONDS - 100,
                                     "The guest is bounded by the remaining active allowance")
                self.assertTrue(all(row[3] is not None for row in self.intervals()))
                self.assertLess(budget.snapshot()["active"], 105, "The pause itself is not charged")

    def test_unconfirmed_suspension_keeps_charging_until_confirmed(self):
        """Replaces test_unestablished_guest_termination_keeps_charging_until_confirmed and
        test_expiry_stops_running_child_and_closes_interval (charging part)."""
        budget.ledger(initialize=True, durable=True)
        with patch.object(supervision, "threads_stopped", return_value=False):
            with self.assertRaises(ValueError):
                self.start()
        (open_interval,) = [row for row in self.intervals() if row[3] is None]
        before = budget.snapshot()["active"]
        time.sleep(0.1)
        unresolved = budget.snapshot()["active"]
        self.assertGreater(unresolved, before, "An unconfirmed stop must stay charged")
        self.start()
        closed = {row[0]: row for row in self.intervals()}[open_interval[0]]
        self.assertGreaterEqual(closed[3] - closed[2], unresolved, "Late confirmation must not refund")
        self.assertEqual(state(self.vm.pid), "T")

    def test_backward_clock_does_not_block_later_reconciliation(self):
        """Replaces the per-attempt backward clock checks."""
        budget.ledger(initialize=True, durable=True)
        real_time, offset = time.time, [0]

        def backward(*args):
            time.sleep(0.05)
            offset[0] = -3600

        with patch("time.time", side_effect=lambda: real_time() + offset[0]):
            with self.assertRaises(ValueError):
                self.start(backward)
            self.assertEqual(state(self.vm.pid), "T", "The guest stops even if its interval cannot close")
            offset[0] = 0
            (open_interval,) = [row for row in self.intervals() if row[3] is None]
            unresolved = budget.snapshot()["active"]
            self.start()
        closed = {row[0]: row for row in self.intervals()}[open_interval[0]]
        self.assertIsNotNone(closed[3], "A corrected clock reconciles the open interval")
        self.assertGreaterEqual(closed[3] - closed[2], unresolved, "Uncertain time is not refunded")
        self.assertTrue(all(row[3] is not None for row in self.intervals()))
        self.assertEqual(state(self.vm.pid), "T")


if __name__ == "__main__":
    unittest.main()

"""Independent checks for the pre-B2 runner objective. Written by Claude Code, held on the host.

One accounting path: guest time is charged only through the host-observed QEMU interval.
A failed local verification is recorded as a trusted failure. A finished objective's
checkpoint keeps no history of other objectives.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from codeos2 import budget, dashboard, runner
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal

CANDIDATE = "c" * 40
BASE = "b" * 40  # CO2-015-A migration: a real-format baseline instead of the placeholder "base"
SPEC = {"title": "x", "direction": [], "upgrades": [
    {"id": "ZED-9", "title": "Synthetic", "outcome": "o", "capabilities": [], "depends_on": [], "objectives": [
        {"id": "ZED-9-Q", "title": "First", "outcome": "o", "depends_on": []}]}]}
VM = """
import fcntl, os, sys, time
stream = open(sys.argv[-1], "a+")
fcntl.lockf(stream, fcntl.LOCK_EX)
stream.truncate(0)
stream.write(f"{os.getpid()}\\n")
stream.flush()
time.sleep(60)
"""


def contract(intent="improve", rounds=0):
    return {"intent": intent, "interface": "compatible", "checks": ["test"], "scope": ["codeos2/"],
            "rounds": rounds, "verifier": "verify.sh", "mode": "framework"}


class Workspace(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.root)
        Path(".codeos2/guest").mkdir(parents=True)
        Path("spec").mkdir()
        Path("spec/project.json").write_text(json.dumps(SPEC))
        (self.root / "verify.sh").touch()
        self.enterContext(patch.object(journal, "DATABASE", self.root / ".codeos2/events.sqlite3"))
        budget.ledger(initialize=True, durable=True)
        journal.record("direction", authorization="open", upgrade="ZED-9", objective="ZED-9-Q")

    def framework(self, checkpoint=None, intent="improve", verdicts=None, candidate=(CANDIDATE, "tree")):
        """Run one framework objective with the guest, model and Git replaced."""
        activity = SimpleNamespace(resume=Mock(), suspend=Mock())
        verdicts = list(verdicts or [None, None])
        args = SimpleNamespace(project=str(self.root), vm="guest", guest_repo="/repo", resume=False)
        path = self.root / ".codeos2/session.json"
        with patch.object(runner, "git", side_effect=lambda *a: {
                    "rev-parse": BASE, "ls-remote": BASE + "\trefs/heads/main"}.get(a[0], "")), \
                patch.object(runner, "seed_guest"), patch.object(runner, "check_git_identity"), \
                patch.object(runner, "freehand_turn"), \
                patch.object(runner, "framework_candidate",
                             **({"side_effect": candidate} if isinstance(candidate, Exception) else {"return_value": candidate})), \
                patch.object(runner, "verify_local", side_effect=lambda *_: verdicts.pop(0)):
            runner.run_framework(args, path, contract(intent), checkpoint, activity, Mock(), Mock(), Mock())
        return json.loads(path.read_text())

    def verification(self):
        objective = dashboard.overview()["upgrades"][0]["objectives"][0]
        return objective["verification"]["verdict"], objective["verification"]["candidate"]


class FailedLocalVerification(Workspace):
    def test_offline_or_guest_rejection_is_a_trusted_failure(self):
        for verdicts in (["offline failure"], [None, "guest failure"]):
            with self.subTest(verdicts=verdicts):
                with self.assertRaisesRegex(ValueError, "feedback rounds exhausted"):
                    self.framework(verdicts=verdicts)
                self.assertEqual(self.verification(), ("fail", CANDIDATE))
                Path(".codeos2/session.json").unlink()
                journal.record("trust", source="check", verdict="pass", candidate="d" * 40)

    def test_no_candidate_is_not_a_verification(self):
        with self.assertRaisesRegex(ValueError, "feedback rounds exhausted"):
            self.framework(candidate=ValueError("No usable candidate"))
        self.assertEqual(self.verification(), ("none", None))

    def test_success_is_still_a_trusted_pass(self):
        self.framework()
        self.assertEqual(self.verification(), ("pass", CANDIDATE))


class FinishedObjectives(Workspace):
    def test_checkpoint_keeps_no_history_and_a_finished_objective_does_not_restart(self):
        checkpoint = self.framework()
        self.assertEqual(checkpoint["outcome"], "verified")
        self.assertNotIn("completed", checkpoint)
        with self.assertRaisesRegex(ValueError, "already finished"):
            self.framework(checkpoint)
        following = self.framework(checkpoint, intent="another")
        self.assertEqual(following["outcome"], "verified")
        self.assertNotIn("completed", following)


class OneAccountingPath(Workspace):
    def test_attempt_termination_charges_no_interval_of_its_own(self):
        session = {"operation": {"id": "attempt", "started": time.time() - 5}}
        path = self.root / ".codeos2/session.json"
        with patch.object(runner, "guest"):
            runner.save_session(path, session)
            runner.settle(SimpleNamespace(vm="vm", guest_repo="repo"), path, session)
        self.assertEqual(self.intervals(), [])
        self.assertEqual(json.loads(path.read_text()), {})

    def test_freehand_turn_charges_no_interval_of_its_own(self):
        events = [{"type": "session", "id": "native"}, {"type": "result", "status": "done"}]
        process = SimpleNamespace(stdout=[json.dumps(e) for e in events], wait=lambda: 0, poll=lambda: 0)
        args = SimpleNamespace(vm="guest", guest_repo="/repo", resume=False)
        session = {"attempt": 0}
        with patch.object(runner, "record"), patch.object(runner, "guest"), \
                patch.object(runner.subprocess, "Popen") as start:
            start.return_value.__enter__.return_value = process
            runner.freehand_turn(args, self.root / ".codeos2/session.json", session, "fix", lambda: 60, None,
                                 framework=True)
        self.assertEqual(self.intervals(), [])
        self.assertTrue(session["turn_finished"])

    def qemu(self):
        pidfile = self.root / ".codeos2/guest/qemu.pid"
        process = subprocess.Popen(["qemu-system-x86_64", "-c", VM, "-pidfile", str(pidfile)],
                                   executable=sys.executable)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        for _ in range(200):
            if pidfile.exists() and pidfile.read_text().endswith("\n"):
                return pidfile
            time.sleep(0.02)
        self.fail("Stand-in QEMU did not start")

    def intervals(self):
        with journal.connect() as db:
            return db.execute("SELECT operation_id FROM intervals").fetchall()

    def open_intervals(self):
        with journal.connect() as db:
            return db.execute("SELECT operation_id FROM intervals WHERE ended_at IS NULL "
                              "ORDER BY operation_id").fetchall()

    def test_an_unreconciled_attempt_interval_is_refused_and_kept(self):
        pidfile = self.qemu()
        budget.reconcile_interval("attempt:open", "codeos2-attempt", time.time() - 5, None)
        activity = runner.GuestActivity(pidfile, time.time())
        with self.assertRaises(ValueError):
            activity.discover()
        if activity.timer:
            activity.timer.cancel()
        self.assertEqual(self.open_intervals(), [("codeos2-attempt",)], "Refuse without charging or closing")

    def test_without_one_the_guest_is_charged_through_qemu(self):
        pidfile = self.qemu()
        activity = runner.GuestActivity(pidfile, time.time())
        activity.discover()
        self.addCleanup(activity.suspend)
        self.assertEqual([row[0].split(":")[0] for row in self.open_intervals()], ["qemu"])


if __name__ == "__main__":
    unittest.main()

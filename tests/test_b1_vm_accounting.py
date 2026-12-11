"""Host-controlled VM state is the authority for guest activity.

A real process stands in for QEMU. Like QEMU it holds a lock on its pidfile. The guest
may run only while an interval is open, whatever guest processes report or escape to.
Suspension establishes inactivity. It does not establish that guest work terminated.
"""
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from codeos2 import budget, runner

VM = """
import fcntl, os, sys, time
stream = open(sys.argv[-1], "a+")
fcntl.lockf(stream, fcntl.LOCK_EX)
stream.truncate(0)
stream.write(f"{os.getpid()}\\n")
stream.flush()
beats = open(sys.argv[-1] + ".beats", "a")
end = time.time() + 60
while time.time() < end:
    print(time.time(), file=beats, flush=True)
    time.sleep(0.002)
"""


def state(pid):
    """Return the kernel's state letter for a process."""
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]


class VmAccountingTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(root)
        Path(".codeos2/guest").mkdir(parents=True)
        Path(".codeos2/live-approved-base").write_text("base\n")
        self.pidfile = root / ".codeos2/guest/qemu.pid"
        self.vm = self.process(["qemu-system-x86_64", "-c", VM, "-pidfile", str(self.pidfile)])
        self.wait(lambda: self.pidfile.exists() and self.pidfile.read_text().endswith("\n"))

    def process(self, command):
        process = subprocess.Popen(command, executable=sys.executable)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def wait(self, condition):
        for _ in range(200):
            if condition():
                return
            time.sleep(0.02)
        self.fail("Fixture condition was not reached")

    def suspend(self):
        self.vm.send_signal(signal.SIGSTOP)
        self.wait(lambda: state(self.vm.pid) == "T")

    def start(self, body, resume=True):
        with (patch.object(runner, "ensure_dashboard", return_value="fixture"),
              patch.object(runner, "git", return_value="base"),
              patch.object(runner, "run", side_effect=body)):
            runner.start(SimpleNamespace(vm="pilot", guest_repo="/guest", project="project", resume=resume))

    def charging(self):
        before = budget.snapshot()["active"]
        time.sleep(0.1)
        return budget.snapshot()["active"] > before

    def running(self, *_):
        self.assertNotEqual(state(self.vm.pid), "T", "The guest must run for the session")
        self.assertTrue(self.charging(), "A running guest must be charged")

    def test_guest_runs_only_while_charged(self):
        def fail(*args):
            self.running()
            raise ValueError("fixture")

        def interrupt(*args):
            self.running()
            raise KeyboardInterrupt

        budget.ledger(initialize=True, durable=True)
        self.suspend()
        for body, error in ((self.running, None), (fail, ValueError), (interrupt, KeyboardInterrupt)):
            with self.subTest(error=error):
                if error:
                    with self.assertRaises(error):
                        self.start(body)
                else:
                    self.start(body)
                self.assertEqual(state(self.vm.pid), "T", "The guest must be suspended on exit")
                self.assertFalse(self.charging(), "Verified suspension is not active time")

    def test_guest_never_executes_outside_a_recorded_interval(self):
        """Charge before resuming, and stop charging only after suspension is verified."""
        budget.ledger(initialize=True, durable=True)
        self.suspend()
        beats = Path(f"{self.pidfile}.beats")
        before = len(beats.read_text().splitlines())
        for _ in range(3):
            self.start(lambda *args: time.sleep(0.05))
        executed = [float(line) for line in beats.read_text().splitlines()[before:]]
        self.assertGreater(len(executed), 3)
        with sqlite3.connect(".codeos2/events.sqlite3") as db:
            intervals = db.execute("SELECT started_at, ended_at FROM intervals").fetchall()
        self.assertTrue(all(end is not None for _, end in intervals))
        # The first instruction after resuming may finish a timestamp taken before suspension.
        for moment in executed[1:]:
            self.assertTrue(any(begin <= moment <= end for begin, end in intervals), moment)

    def test_fresh_start_is_charged_and_suspended(self):
        def body(*args):
            budget.ledger(initialize=True)
            self.running()

        self.start(body, resume=False)
        self.assertEqual(state(self.vm.pid), "T")
        self.assertFalse(self.charging())

    def test_framework_objective_never_extends_an_expiring_authorization(self):
        contract = {"mode": "framework", "intent": "x", "interface": "x", "checks": ["x"], "scope": ["codeos2/"],
                    "verifier": "verify.sh", "rounds": 1}
        Path("objective").mkdir()
        Path("objective/contract.json").write_text(json.dumps(contract))
        Path("objective/verify.sh").write_text("exit 1\n")
        self.suspend()
        for expiry in (time.time() + 600, time.time() - 1):
            with self.subTest(expired=expiry < time.time()):
                Path(".codeos2/events.sqlite3").unlink(missing_ok=True)
                budget.ledger(initialize=True, expiry=expiry)
                before = self.authorization()
                with (patch.object(runner, "ensure_dashboard", return_value="fixture"),
                      patch.object(runner, "git", side_effect=lambda *a: "" if a[0] == "status" else "base"),
                      patch.object(runner, "guest", side_effect=subprocess.CalledProcessError(1, "ssh")),
                      self.assertRaises((ValueError, TimeoutError, subprocess.SubprocessError))):
                    runner.start(SimpleNamespace(vm="pilot", guest_repo="/guest", project="objective", resume=False))
                self.assertEqual(self.authorization(), before)
                self.assertEqual(state(self.vm.pid), "T")

    def authorization(self):
        with sqlite3.connect(".codeos2/events.sqlite3") as db:
            return db.execute("SELECT started, spend, expiry, durable FROM budget").fetchall()

    def test_terminated_guest_stops_charging(self):
        def body(*args):
            self.vm.kill()
            self.vm.wait()

        budget.ledger(initialize=True, durable=True)
        self.start(body)
        self.assertGreater(budget.snapshot()["active"], 0)
        self.assertFalse(self.charging())

    def test_uncertain_guest_keeps_charging(self):
        budget.ledger(initialize=True, durable=True)
        try:
            self.start(lambda *args: self.pidfile.unlink())
        except (OSError, ValueError):
            pass
        self.assertTrue(self.charging(), "Lost VM identity is uncertainty, not termination")

    def test_stale_pidfile_never_signals_another_process(self):
        budget.ledger(initialize=True, durable=True)
        self.vm.kill()
        self.vm.wait()
        # Neither the recorded number nor a matching command line proves identity. Only the lock does.
        for extra in ([], ["-pidfile", str(self.pidfile)]):
            with self.subTest(arguments=extra):
                other = self.process(["qemu-system-x86_64", "-c", "import time; time.sleep(60)", *extra])
                self.pidfile.write_text(f"{other.pid}\n")
                entered = []
                with self.assertRaises((OSError, ValueError)):
                    self.start(lambda *args: entered.append(True))
                self.assertEqual(entered, [], "Work needs an identified guest")
                self.assertNotEqual(state(other.pid), "T")
                self.assertIsNone(other.poll())

    def test_runner_crash_keeps_charging_the_running_guest(self):
        budget.ledger(initialize=True, durable=True)
        child = os.fork()
        if not child:
            self.start(lambda *args: os.kill(os.getpid(), signal.SIGKILL))
            os._exit(1)
        os.waitpid(child, 0)
        self.assertNotEqual(state(self.vm.pid), "T")
        self.assertTrue(self.charging())
        time.sleep(0.5)
        unresolved = budget.snapshot()["active"]
        self.start(self.running)
        self.assertGreater(budget.snapshot()["active"], unresolved, "Recovery must not refund the gap")
        self.assertFalse(self.charging())

    def test_suspension_does_not_settle_external_operations(self):
        budget.ledger(initialize=True, durable=True)
        budget.reserve(380_000, request_id="in flight")
        budget.reconcile_interval("hosted:open", "hosted", time.time(), None)
        self.start(self.running)
        self.assertEqual(state(self.vm.pid), "T")
        self.assertTrue(self.charging(), "Hosted work continues while the guest is suspended")
        self.assertEqual(budget.snapshot()["spend"], 380_000)
        with sqlite3.connect(".codeos2/events.sqlite3") as db:
            self.assertEqual(db.execute(
                "SELECT ended_at FROM intervals WHERE operation_id='hosted'").fetchall(), [(None,)])

    def test_unconfirmed_attempt_stays_blocked_without_charging_suspension(self):
        Path("project").mkdir()
        Path("project/contract.json").write_text('{"intent": "i", "interface": "f", "checks": ["c"]}')
        started, _ = budget.ledger(initialize=True, durable=True)
        runner.save_session(Path(".codeos2/session.json"), {
            "project": "project", "base": "base", "vm": "pilot", "guest_repo": "/guest",
            "deadline": started + budget.SECONDS, "freehand_session": "native", "attempt": 0,
        })
        production, real_popen, launches = runner.run, subprocess.Popen, []

        def launch(command, *args, **kwargs):
            launches.append(command)
            return real_popen(["/bin/sh", "-c", "exit 255"], *args, **kwargs)

        def body(args, prepare):
            with (patch.object(runner, "git", side_effect=["base", "base refs/heads/main", ""]),
                  patch.object(runner, "guest", side_effect=subprocess.CalledProcessError(255, "ssh")),
                  patch.object(runner.subprocess, "Popen", side_effect=launch)):
                production(args, lambda: None)

        for _ in range(2):
            with self.assertRaises(ValueError):
                self.start(body)
            self.assertEqual(len(launches), 1, "An unconfirmed attempt must block another launch")
            self.assertEqual(state(self.vm.pid), "T")
            self.assertFalse(self.charging(), "A suspended guest cannot execute the attempt")

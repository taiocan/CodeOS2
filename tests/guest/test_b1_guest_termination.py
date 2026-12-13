"""Termination evidence from the real guest, through the production runner.

Runs on the host with SSH access to the isolated guest. A harmless fixture replaces
the FreeHand executable inside a temporary guest directory. No model is contacted.
"""
import importlib.util
import json
import os
import re
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from codeos2 import budget, runner

# CO2-006 migration: the journal moves from codeos2.dashboard to codeos2.journal.
JOURNAL = "codeos2.journal" if importlib.util.find_spec("codeos2.journal") else "codeos2.dashboard"

VM = os.environ.get("CODEOS2_CHECK_VM", "codeos2-pilot")
FREEHAND = "/home/pilot/.local/bin/freehand"
# Like a FreeHand tool, the survivor has its own session and no inherited descriptors.
# It also clears its environment and ignores SIGTERM.
AGENT = '''#!/usr/bin/env python3
import json, os, signal, subprocess, sys, time
from pathlib import Path
here = Path(__file__).parent
signal.signal(signal.SIGTERM, signal.SIG_IGN)
survivor = subprocess.Popen(["/usr/bin/env", "-i", sys.executable, "-c",
    "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(90)"],
    start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(0.3)
(here / "pids").write_text(f"{os.getpid()} {survivor.pid}")
print(json.dumps({"type": "session", "id": "native"}), flush=True)
if (here / "hang").exists():
    time.sleep(90)
'''


def ssh(script, *args, **kwargs):
    command = ["ssh", "-o", "BatchMode=yes", "-o", "ForwardAgent=no", "--", VM,
               runner.shlex.join(["sh", "-c", script, "sh", *args])]
    return subprocess.run(command, capture_output=True, text=True, timeout=20, **kwargs)


class StopHere(Exception):
    """Stops a resume after reconciliation and before another launch."""


class GuestTerminationTests(unittest.TestCase):
    def setUp(self):
        self.repo = ssh("mktemp -d /tmp/codeos2-check.XXXXXX", check=True).stdout.strip()
        self.assertRegex(self.repo, r"^/tmp/codeos2-check\.\w+$")
        self.addCleanup(ssh, 'test ! -f "$1/pids" || kill -9 $(cat "$1/pids") 2>/dev/null; rm -rf "$1"', self.repo)
        ssh('mkdir "$1/.git" && cat > "$1/agent" && chmod 700 "$1/agent"', self.repo, input=AGENT, check=True)
        self.root = Path(self.enterContext(TemporaryDirectory()))
        project = self.root / "project"
        project.mkdir()
        (project / "contract.json").write_text(json.dumps({
            "intent": "pilot $HOME %n 'quoted'", "interface": "fixture", "checks": ["journey"],
        }))
        self.state = self.root / ".codeos2"
        self.state.mkdir()
        self.enterContext(patch(f"{JOURNAL}.DATABASE", self.state / "events.sqlite3"))
        self.args = SimpleNamespace(project=project, vm=VM, guest_repo=self.repo, resume=True)
        self.launches = []

    def authorize(self, expiry=None):
        started, _ = budget.ledger(initialize=True, durable=True, expiry=expiry)
        runner.save_session(self.state / "session.json", {
            "project": str(self.args.project), "base": "base", "vm": VM, "guest_repo": self.repo,
            "deadline": started + budget.SECONDS if expiry is None else expiry,
            "freehand_session": "native", "attempt": 0,
        })

    def resume(self, launch=None, reachable=True, prepare=lambda: None):
        real_popen, real_guest = subprocess.Popen, runner.guest

        def popen(command, *args, **kwargs):
            if FREEHAND not in command[-1]:
                return real_popen(command, *args, **kwargs)
            command = [*command[:-1], command[-1].replace(FREEHAND, self.repo + "/agent")]
            self.launches.append(command)
            process = real_popen(launch or command, *args, **kwargs)
            if not reachable:
                self.wait_for_agent()
                process.terminate()  # The timeout wrapper forwards this to ssh.
            return process

        def guest(*args, **kwargs):
            if not reachable:
                raise subprocess.CalledProcessError(255, "ssh")
            return real_guest(*args, **kwargs)

        with (
            patch.object(runner, "Path", side_effect=lambda path: self.root / path),
            patch.object(runner, "git", side_effect=["base", "base refs/heads/main", ""]),
            patch.object(runner, "guest", side_effect=guest),
            patch.object(runner.subprocess, "Popen", side_effect=popen),
            self.assertRaises((ValueError, TimeoutError, subprocess.SubprocessError, StopHere)),
        ):
            runner.run(self.args, prepare)

    def wait_for_agent(self):
        for _ in range(40):
            if ssh('test -s "$1/pids"', self.repo).returncode == 0:
                return
            time.sleep(0.2)
        self.fail("The guest fixture did not start")

    def alive(self):
        """Count live fixture processes. Fail if the fixture never ran."""
        pids = ssh('cat "$1/pids"', self.repo, check=True).stdout.split()
        self.assertEqual(len(pids), 2)
        return len(ssh('for pid; do kill -0 "$pid" 2>/dev/null && echo "$pid"; done; true', *pids,
                       check=True).stdout.split())

    def attempt(self):
        """The identity the runner gave the guest for its last launch."""
        (identity,) = set(re.findall(r"codeos2-[0-9a-f]{32}", " ".join(self.launches[-1])))
        return identity

    def stopped(self):
        """Positive guest evidence for this attempt: its stopped marker and its inactive scope."""
        return ssh('test -e "$1/.git/$2.stopped" && '
                   'test "$(systemctl --user show -p ActiveState --value "$2.scope")" = inactive',
                   self.repo, self.attempt()).returncode == 0

    def unresolved(self):
        """The checkpoint still holds this attempt, unended, and the guest has not stopped it."""
        operation = json.loads((self.state / "session.json").read_text()).get("operation") or {}
        return operation.get("id") == self.attempt() and "ended" not in operation and not self.stopped()

    def assert_terminated(self):
        self.assertEqual(self.alive(), 0, "A closed interval must leave no surviving process")
        self.assertTrue(self.stopped(), "Termination needs the guest's evidence for this attempt")

    def test_normal_exit_leaves_no_detached_process(self):
        self.authorize()
        self.resume()
        self.assert_terminated()

    def test_expiry_terminates_the_whole_attempt(self):
        ssh('touch "$1/hang"', self.repo, check=True)
        self.authorize(time.time() + 6)
        before = time.monotonic()
        self.resume()
        self.assertLess(time.monotonic() - before, 25)
        self.assert_terminated()

    def test_disconnected_attempt_is_reconciled_before_new_work(self):
        ssh('touch "$1/hang"', self.repo, check=True)
        self.authorize()
        self.resume(reachable=False)
        self.assertEqual(self.alive(), 2, "The fixture must outlive the SSH client")
        self.assertTrue(self.unresolved(), "SSH failure is not termination")

        def prepare():
            raise StopHere

        self.resume(prepare=prepare)
        self.assertEqual(len(self.launches), 1)
        self.assert_terminated()

    def test_attempt_confirmed_stopped_cannot_start_late(self):
        self.authorize()
        self.resume(launch=["/bin/sh", "-c", "exit 255"])
        self.assertTrue(self.stopped())
        late = subprocess.run(self.launches[0], capture_output=True, timeout=30)
        self.assertNotEqual(late.returncode, 0)
        self.assertNotEqual(ssh('test -e "$1/pids"', self.repo).returncode, 0,
                            "A delayed start must not run after its interval closed")

"""Hosted dispatch, accounting, cancellation, promotion cutoff and recovery through the production runner.

Written by Claude Code, held on the host. Git, SQLite, the checkpoint, candidate admission and receipts are
real. Only the external world is controlled: the clock, GitHub (the gh commands the contract names), the
guest's SSH replies and the FreeHand launch. The host can crash before or after any external call or
checkpoint write. No runner or hosted-module internals are patched.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from codeos2 import accept, budget, runner

PROJECT = "projects/demo"
DAY = 86400
REAL_RUN, REAL_POPEN, REAL_REPLACE = subprocess.run, subprocess.Popen, os.replace


class Crash(BaseException):
    """The host stops here. Nothing after it takes effect."""


def stamp(moment):
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


class GitHub:
    """One repository's hosted runs. A run promotes when it succeeds before its cutoff."""

    def __init__(self, world):
        self.world = world
        self.runs, self.attempts, self.cancels, self.activity = [], 0, [], []
        self.reply = "ok"           # ok, lost (created, client sees an error), dropped (never created)
        self.duration = 60          # None never finishes by itself
        self.cancel_delay = 20      # None never confirms cancellation
        self.receipt = True
        self.outcome = "success"    # or failure: the journey check fails
        self.promotion_delay = 0    # seconds between finishing and the recorded main update
        self.outage = False
        self.race = False           # the run promotes just before its cutoff, as cancellation arrives

    def create(self, candidate, deadline, dispatch=""):
        now = self.world.now
        self.runs.append({"id": 100 + len(self.runs), "candidate": candidate, "deadline": deadline, "dispatch": dispatch,
                          "created": now, "finish": self.duration and now + self.duration,
                          "outcome": self.outcome, "ended": None, "conclusion": None})

    def tick(self):
        for run in self.runs:
            if run["ended"] or not run["finish"] or run["finish"] > self.world.now:
                continue
            run.update(ended=run["finish"], conclusion=run["outcome"])
            if run["outcome"] == "success":
                if run["deadline"] and run["ended"] >= run["deadline"]:
                    run["conclusion"] = "failure"
                    continue
                self.world.git("--git-dir", self.world.remote, "update-ref", "refs/heads/main", run["candidate"])
                self.activity.insert(0, {"ref": "refs/heads/main", "before": self.world.base,
                                         "after": run["candidate"], "activity_type": "push",
                                         "timestamp": stamp(run["ended"] + self.promotion_delay)})

    def cancel(self, run):
        self.cancels.append(self.world.now)
        if self.race:
            run["finish"] = run["deadline"] - 2
            self.tick()
        if run["ended"]:
            return 1, "Cannot cancel a completed run"
        if self.cancel_delay is not None:
            run.update(finish=self.world.now + self.cancel_delay, outcome="cancelled")
        return 0, ""

    def fields(self, run):
        status = "completed" if run["ended"] else "in_progress"
        url = f"https://github.com/example/demo/actions/runs/{run['id']}"
        title = f"Verify {run['candidate']} {run['dispatch']}".strip()
        ended, begun = stamp(run["ended"]), stamp(run["created"])
        camel = {"databaseId": run["id"], "status": status, "conclusion": run["conclusion"] or "",
                 "headSha": self.world.base, "displayTitle": title, "url": url, "attempt": 1,
                 "createdAt": begun, "startedAt": begun, "updatedAt": ended or stamp(self.world.now),
                 "jobs": [{"name": "verify", "status": status, "conclusion": run["conclusion"] or "",
                           "startedAt": begun, "completedAt": ended or "0001-01-01T00:00:00Z"}]}
        snake = {"id": run["id"], "status": status, "conclusion": run["conclusion"],
                 "head_sha": self.world.base, "display_title": title, "html_url": url, "run_attempt": 1,
                 "created_at": begun, "run_started_at": begun, "updated_at": ended or stamp(self.world.now)}
        return camel, snake

    def find(self, identity):
        return next(run for run in self.runs if str(run["id"]) == str(identity))

    def handle(self, argv):
        if self.outage:
            return 1, "error connecting to api.github.com"
        self.tick()
        if argv[1:3] == ["workflow", "run"]:
            self.attempts += 1
            inputs = dict(item.split("=", 1) for item in argv if re.match(r"\w+=", item))
            if self.reply != "dropped":
                self.create(inputs["candidate"], int(inputs["deadline"]) if inputs.get("deadline") else None,
                            inputs.get("dispatch", ""))
            return (0, "") if self.reply == "ok" else (1, "connection reset")
        if argv[1] == "run":
            run = self.find(argv[3])
            if argv[2] == "cancel":
                return self.cancel(run)
            if argv[2] == "view":
                camel = self.fields(run)[0]
                if "--jq" in argv:
                    return 0, camel[argv[argv.index("--jq") + 1].lstrip(".")]
                return 0, json.dumps({key: camel[key] for key in argv[argv.index("--json") + 1].split(",")})
            if argv[2] == "download":
                if not self.receipt or not run["ended"]:
                    return 1, "no valid artifacts found to download"
                target = Path(argv[argv.index("--dir") + 1]) / "acceptance-1"
                target.mkdir()
                expected = accept.inspect(PROJECT, self.world.base, run["candidate"], "product")[3]
                verdict = "pass" if run["outcome"] == "success" else "fail"
                (target / "receipt.json").write_text(json.dumps({**expected, "results": {"approved/journey": verdict}}))
                return 0, ""
        if argv[1] == "api":
            endpoint = next(item for item in argv[2:] if item.startswith(("repos/", "/repos/")))
            if "/activity" in endpoint:
                return 0, json.dumps(self.activity)
            if "/runs" in endpoint:
                return 0, json.dumps({"workflow_runs": [self.fields(run)[1] for run in self.runs]})
        raise AssertionError(f"The GitHub fixture does not know {argv}")


class World:
    """A host checkout, its protected remote, a guest that returns one patch and a clock that moves when told."""

    def __init__(self, case, template, kind="durable", used=0, start=None, allowance=600, change=None, patch_name="candidate"):
        self.now = self.start = float(start or int(time.time()))
        self.root = Path(case.enterContext(TemporaryDirectory())) / "world"
        shutil.copytree(template, self.root)
        self.host, self.remote = self.root / "host", str(self.root / "remote.git")
        os.chdir(self.host)
        self.git("remote", "set-url", "origin", self.remote)
        if change:
            Path(change).write_text("# changed\n")
            self.git("commit", "-qam", "changed baseline")
            self.git("push", "-q", "origin", "main")
        self.base = self.git("rev-parse", "HEAD")
        self.diff = (self.root / f"{patch_name}.patch").read_bytes()
        self.github = GitHub(self)
        self.launches, self.launched_after_push, self.prompts = 0, 0, []
        self.trace, self.crash_at, self.crash_on, self.crashed = [], None, None, False
        for target, name, value in (
            (time, "time", lambda: self.now), (time, "monotonic", lambda: self.now), (time, "sleep", self.sleep),
            (subprocess, "run", self.run), (subprocess, "Popen", self.popen), (os, "replace", self.replace),
        ):
            case.enterContext(patch.object(target, name, value))
        expiry = self.now + allowance if kind == "explicit expiry" else None
        started, _ = budget.ledger(initialize=True, durable=kind != "legacy", expiry=expiry)
        if used:
            budget.reconcile_interval("earlier", "earlier", self.now - used, self.now)
        self.opening = used
        Path(".codeos2/session.json").write_text(json.dumps({
            "project": PROJECT, "base": self.base, "vm": "pilot", "guest_repo": "/guest",
            "deadline": expiry or started + budget.SECONDS, "freehand_session": "native", "attempt": 0,
        }))

    def git(self, *args):
        return REAL_RUN(["git", *args], check=True, capture_output=True, text=True).stdout.strip()

    def step(self, name, action, *args, **kwargs):
        """A boundary where the host can crash just before or just after the effect."""
        result = error = None
        for phase in ("before", "after"):
            if self.crashed or len(self.trace) == self.crash_at or (name, phase) == self.crash_on:
                self.crashed = True
                raise Crash
            self.trace.append((name, phase))
            if phase == "before":
                try:
                    result = action(*args, **kwargs)
                except Exception as failure:
                    error = failure
        if error:
            raise error
        return result

    def sleep(self, seconds):
        self.now += max(seconds, 0.01)
        if self.now > self.start + 40 * DAY:
            raise Crash("The runner waits without a bound")

    def replace(self, source, target, *args, **kwargs):
        if self.crashed:
            raise Crash
        if str(target).endswith("session.json"):
            return self.step("save", REAL_REPLACE, source, target, *args, **kwargs)
        return REAL_REPLACE(source, target, *args, **kwargs)

    def run(self, argv, *args, **kwargs):
        if self.crashed:
            raise Crash
        argv = list(argv)
        if argv[0] == "gh":
            name = "dispatch" if argv[1:3] == ["workflow", "run"] else "github"
            return self.step(name, self.gh, argv, **kwargs)
        if argv[0] == "ssh":
            return self.step("guest", self.ssh, argv, **kwargs)
        if argv[:2] == ["git", "push"]:
            return self.step("push", REAL_RUN, argv, *args, **kwargs)
        return REAL_RUN(argv, *args, **kwargs)

    def reply(self, argv, code, output, check=False, text=False, **kwargs):
        if code and check:
            raise subprocess.CalledProcessError(code, argv, output)
        if not text and isinstance(output, str):
            output = output.encode()
        return subprocess.CompletedProcess(argv, code, output, b"" if not text else "")

    def gh(self, argv, **kwargs):
        self.now += 1
        code, output = self.github.handle(argv)
        return self.reply(argv, code, output, **kwargs)

    def ssh(self, argv, **kwargs):
        return self.reply(argv, 0, self.diff if " diff " in argv[-1] else b"", **kwargs)

    def popen(self, command, *args, **kwargs):
        if "freehand" not in str(command[-1]):
            return REAL_POPEN(command, *args, **kwargs)
        self.launches += 1
        self.launched_after_push += bool(self.candidates())
        self.prompts.append(command[-1])
        self.now += 5
        return REAL_POPEN(["/bin/sh", "-c", "exit 0"], *args, **kwargs)

    def resume(self):
        """Run the production runner once. Return its error, if any."""
        self.crashed = False
        try:
            runner.run(SimpleNamespace(project=PROJECT, vm="pilot", guest_repo="/guest", resume=True), lambda: None)
        except (Crash, ValueError, TimeoutError, OSError, subprocess.SubprocessError) as error:
            return error

    def stop_after_dispatch(self):
        """Lose the host immediately after GitHub accepts the dispatch."""
        self.crash_on = ("dispatch", "after")
        error = self.resume()
        self.crash_on = None
        if not isinstance(error, Crash) or not self.github.runs:
            raise AssertionError(f"The runner did not reach dispatch: {error!r}")

    def candidates(self):
        return self.git("--git-dir", self.remote, "for-each-ref", "--format=%(objectname)",
                        "refs/heads/candidates").split()

    def main(self):
        return self.git("--git-dir", self.remote, "rev-parse", "refs/heads/main")

    def events(self, status):
        with sqlite3.connect(".codeos2/events.sqlite3") as db:
            return [json.loads(body) for body, in db.execute(
                "SELECT body FROM events WHERE layer='trust' AND json_extract(body, '$.status')=?", (status,))]

    def integrated(self):
        return len(self.events("Integrated"))

    def incidents(self):
        return len(self.events("Authorization incident"))

    def active(self):
        return budget.snapshot()["active"] - self.opening

    def charging(self, seconds=100):
        before = self.active()
        self.now += seconds
        return self.active() > before


class HostedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = Path(cls.enterClassContext(TemporaryDirectory()))
        cls.enterClassContext(patch.dict(os.environ, {
            f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
            for field, value in (("NAME", "fixture"), ("EMAIL", "fixture@example.invalid"),
                                 ("DATE", "2026-01-01T00:00:00Z"))}))
        host, remote = cls.template / "host", cls.template / "remote.git"
        (host / PROJECT / "product").mkdir(parents=True)
        (host / PROJECT / "acceptance").mkdir()
        (host / ".codeos2").mkdir()
        (host / ".github/workflows").mkdir(parents=True)
        (host / ".github/workflows/accept.yml").write_text("# workflow\n")
        (host / "notes.md").write_text("# notes\n")
        (host / ".gitignore").write_text(".codeos2/\n")
        (host / PROJECT / "acceptance/check.py").write_text("pass\n")
        product = host / PROJECT / "product/server.py"
        product.write_text("# baseline\n")
        (host / PROJECT / "contract.json").write_text(json.dumps({
            "intent": "demo", "interface": "fixture", "checks": ["journey"], "entry": "server.py",
            "runtime": "python@sha256:example", "maintainer_signers": ""}))

        def git(*args):
            return subprocess.run(["git", "-C", host, *args], check=True, capture_output=True).stdout

        git("init", "-q", "-b", "main")
        git("add", ".")
        git("commit", "-qm", "baseline")
        subprocess.run(["git", "clone", "-q", "--bare", host, remote], check=True)
        git("remote", "add", "origin", remote)
        for name in ("candidate", "other"):
            product.write_text(f"# {name}\n")
            (cls.template / f"{name}.patch").write_bytes(git("diff", "--binary"))
        git("checkout", "-q", ".")

    def setUp(self):
        self.addCleanup(os.chdir, Path.cwd())

    def world(self, *args, **kwargs):
        self.doCleanups()
        self.setUp()
        return World(self, self.template, *args, **kwargs)

    def assert_single_operation(self, world):
        self.assertLessEqual(world.github.attempts, 1, "One candidate is dispatched at most once")
        self.assertLessEqual(len(world.candidates()), 1, "Recovery keeps the same candidate")
        self.assertEqual(world.launched_after_push, 0, "A published candidate blocks another model launch")

    def assert_integrated(self, world):
        self.assert_single_operation(world)
        self.assertEqual([world.main()], world.candidates())
        self.assertGreaterEqual(world.integrated(), 1)
        self.assertEqual(world.incidents(), 0)

    def assert_not_integrated(self, world):
        self.assert_single_operation(world)
        self.assertEqual(world.integrated(), 0)

    def test_uninterrupted_delivery(self):
        for kind in ("legacy", "explicit expiry", "durable"):
            with self.subTest(kind=kind):
                world = self.world(kind)
                self.assertIsNone(world.resume())
                self.assert_integrated(world)
                self.assertFalse(world.charging(), "Completed hosted work is no longer charged")

    def test_crash_at_every_step_never_duplicates_work(self):
        world = self.world("explicit expiry")
        self.assertIsNone(world.resume())
        trace = world.trace
        dispatch = trace.index(("dispatch", "before"))
        intent = max(i for i, step in enumerate(trace[:dispatch]) if step == ("save", "after"))
        first = max(i for i, step in enumerate(trace[:trace.index(("push", "before"))]) if step == ("save", "before"))
        for point in range(first, len(trace)):
            with self.subTest(step=trace[point], point=point):
                world = self.world("explicit expiry")
                world.crash_at = point
                self.assertIsInstance(world.resume(), Crash)
                world.crash_at = None
                world.now += 30
                error = world.resume()
                if intent <= point <= dispatch:
                    # Dispatch may have been sent. Without a visible run the owner must decide.
                    self.assertIsInstance(error, ValueError)
                    self.assertEqual(world.github.attempts, 0)
                    self.assert_not_integrated(world)
                    self.assertTrue(world.charging(), "An unresolved dispatch stays charged")
                else:
                    self.assertIsNone(error)
                    self.assert_integrated(world)

    def test_ambiguous_dispatch_is_reconciled_not_repeated(self):
        for reply in ("lost", "dropped", "duplicate"):
            with self.subTest(reply=reply):
                world = self.world()
                if reply == "duplicate":
                    world.stop_after_dispatch()
                    world.github.create(world.candidates()[0], None)
                else:
                    world.github.reply = reply
                    world.resume()
                for _ in range(2):
                    error = world.resume()
                if reply == "lost":
                    self.assert_integrated(world)
                else:
                    self.assertIsInstance(error, ValueError)
                    self.assert_not_integrated(world)
                    self.assertTrue(world.charging())

    def test_recovery_reconciles_before_using_the_model(self):
        for outcome in ("success", "failure"):
            with self.subTest(outcome=outcome):
                world = self.world()
                world.github.outcome = outcome
                world.stop_after_dispatch()
                launches = world.launches
                world.github.outage = True
                self.assertIsNotNone(world.resume())
                self.assertEqual(world.launches, launches, "Unreconciled hosted work blocks the model")
                world.github.outage = False
                world.github.outcome = "success"
                error = world.resume()
                if outcome == "success":
                    self.assertIsNone(error)
                    self.assertEqual(world.launches, launches)
                    self.assert_integrated(world)
                else:
                    # The rejection is reconciled first. Owner-authorized 2026-12-14: the run may stop for failure
                    # classification before any model turn; an explicit resume then gives the next turn its feedback.
                    if "classify the failure" in str(error):
                        self.assertEqual(world.launches, launches, "No model turn before classification")
                        world.resume()
                    self.assertEqual(world.launches, launches + 1)
                    self.assertIn("journey", world.prompts[-1])
                    self.assertIn("--resume native", world.prompts[-1], "The native session survives recovery")

    def test_rejection_is_trusted_evidence_and_feedback(self):
        world = self.world()
        world.github.outcome = "failure"
        error = world.resume()
        if "classify the failure" in str(error):  # owner-authorized stop for classification (2026-12-14)
            self.assertEqual(world.launches, 1, "No model turn before classification")
            error = world.resume()
        self.assertIsInstance(error, ValueError, "The guest returns the same rejected tree")
        candidate, = world.candidates()
        rejected = world.events("Rejected by hosted verification")
        self.assertEqual([(event["candidate"], event.get("verdict")) for event in rejected], [(candidate, "fail")])
        self.assertIn("journey", rejected[0]["failures"])
        self.assertEqual(world.launches, 2)
        self.assertIn("journey", world.prompts[-1])
        self.assertEqual(world.github.attempts, 1, "The rejected tree is never dispatched again")
        self.assertFalse(world.charging(), "Rejected hosted work is closed at its recorded end")

    def test_dispatch_carries_one_cutoff_from_the_authorization(self):
        for kind, used in (("legacy", 0), ("explicit expiry", 0), ("durable", 100), ("durable", 7000)):
            with self.subTest(kind=kind, used=used):
                world = self.world(kind, used)
                limit = world.now + {"legacy": budget.SECONDS, "explicit expiry": 600}.get(kind, 0)
                world.resume()
                run, = world.github.runs
                self.assertIsNotNone(run["deadline"], "Every product dispatch needs a cutoff")
                if kind == "durable":
                    # No local work is charged in this fixture: the remaining allowance runs from dispatch.
                    limit = run["created"] + budget.SECONDS - used
                self.assertTrue(limit - 3 <= run["deadline"] <= limit, (run["deadline"], limit))

    def test_dispatch_identity_binds_every_authority(self):
        """Candidate, baseline, workflow and authorization each change the identity."""
        start = float(int(time.time()))

        def identity(**options):
            world = self.world("explicit expiry", start=start, **options)
            world.stop_after_dispatch()
            run, = world.github.runs
            self.assertRegex(run["dispatch"], r"^[0-9a-f]{64}$")
            self.assertIsNone(world.resume())
            self.assertEqual(len(world.github.runs), 1)
            return run["candidate"], run["dispatch"]

        original = identity()
        self.assertEqual(identity(), original, "The same inputs give the same identity")
        same_candidate, other_authorization = identity(allowance=601)
        self.assertEqual(same_candidate, original[0])
        other_candidate, other = identity(patch_name="other")
        self.assertNotEqual(other_candidate, original[0])
        changed = [other_authorization, other, identity(change="notes.md")[1],
                   identity(change=".github/workflows/accept.yml")[1]]
        self.assertEqual(len({original[1], *changed}), 5)

    def test_identity_binds_the_exact_baseline_itself(self):
        """Through the public dispatch contract: only the baseline differs, so only it can change the identity."""
        from codeos2 import hosted
        start = float(int(time.time()))

        def identity(use_other):
            world = self.world("explicit expiry", start=start)
            Path("notes.md").write_text("# another baseline, same workflow\n")
            world.git("commit", "-qam", "another baseline")
            other = world.git("rev-parse", "HEAD")
            world.git("reset", "-q", "--hard", world.base)
            operation = hosted.dispatch(PROJECT, other, other if use_other else world.base, lambda operation: None)
            self.assertEqual([run["dispatch"] for run in world.github.runs], [operation["identity"]])
            return operation["identity"]

        self.assertEqual(identity(False), identity(False), "The same inputs give the same identity")
        self.assertNotEqual(identity(False), identity(True), "The baseline is bound in its own right")

    def test_run_with_another_identity_is_never_adopted(self):
        for dispatch in ("", "0" * 64):
            with self.subTest(dispatch=dispatch):
                world = self.world()
                world.github.reply = "dropped"
                world.resume()
                world.github.create(world.candidates()[0], None, dispatch)
                world.github.runs[0].update(outcome="failure")
                for _ in range(2):
                    self.assertIsInstance(world.resume(), ValueError)
                self.assert_not_integrated(world)
                self.assertTrue(world.charging())

    def test_hosted_work_is_charged_to_its_recorded_end(self):
        world = self.world()
        world.stop_after_dispatch()
        self.assertTrue(world.charging(30), "Hosted work continues while the host is stopped")
        world.now += 3 * DAY
        self.assertIsNone(world.resume())
        self.assert_integrated(world)
        self.assertGreaterEqual(world.active(), 60)
        self.assertLess(world.active(), 120, "The host's absence after completion is not active time")
        self.assertFalse(world.charging())

    def test_hosted_work_is_charged_in_the_ledger_before_dispatch(self):
        world = self.world()
        world.crash_on = ("dispatch", "before")
        self.assertIsInstance(world.resume(), Crash)
        with sqlite3.connect(".codeos2/events.sqlite3") as db:
            open_rows = db.execute("SELECT count(*) FROM intervals WHERE ended_at IS NULL").fetchone()[0]
        self.assertEqual(open_rows, 1, "The ledger charges the operation before it is dispatched")
        self.assertTrue(world.charging())

    def test_outage_is_uncertainty(self):
        world = self.world()
        world.stop_after_dispatch()
        world.github.outage = True
        self.assertIsNotNone(world.resume())
        self.assertTrue(world.charging())
        self.assert_not_integrated(world)
        world.github.outage = False
        self.assertIsNone(world.resume())
        self.assert_integrated(world)

    def test_cutoff_cancels_and_waits_for_confirmation(self):
        for confirmed in (True, False):
            with self.subTest(confirmed=confirmed):
                world = self.world("explicit expiry")
                world.github.duration = None
                world.github.cancel_delay = 20 if confirmed else None
                cutoff = world.now + 600
                self.assertIsNotNone(world.resume())
                self.assertTrue(world.github.cancels, "Exhaustion must cancel hosted work")
                self.assertGreaterEqual(world.github.cancels[0], cutoff - 1)
                self.assertLess(world.now, cutoff + 600, "Waiting for confirmation is bounded")
                run, = world.github.runs
                if not confirmed:
                    self.assertTrue(world.charging(), "A cancellation request is not termination")
                    run.update(finish=world.now, outcome="cancelled")
                    world.now += DAY
                    self.assertIsNotNone(world.resume())
                self.assertFalse(world.charging())
                self.assertLess(world.active(), run["ended"] - world.start + 10)
                self.assert_not_integrated(world)

    def test_promotion_that_wins_the_cancellation_race_is_recognized(self):
        world = self.world("explicit expiry")
        world.github.duration = None
        world.github.race = True
        self.assertIsNone(world.resume())
        self.assertTrue(world.github.cancels)
        self.assert_integrated(world)

    def test_late_remote_completion_is_an_authorization_incident(self):
        """Promotion started in time. GitHub completed it after the cutoff. The owner must reconcile it."""
        world = self.world("explicit expiry")
        world.github.promotion_delay = 700
        for _ in range(2):
            self.assertIsInstance(world.resume(), ValueError)
            self.assertEqual([world.main()], world.candidates())
            self.assert_not_integrated(world)
            self.assertGreaterEqual(world.incidents(), 1)

    def test_missing_promotion_record_stays_unresolved(self):
        world = self.world("explicit expiry")
        world.stop_after_dispatch()
        world.now += 120
        world.github.tick()
        world.github.activity.clear()
        for _ in range(2):
            self.assertIsInstance(world.resume(), ValueError)
            self.assert_not_integrated(world)

    def test_cancelled_run_without_receipt_does_not_restart_work(self):
        world = self.world()
        world.github.receipt = False
        world.stop_after_dispatch()
        world.github.cancel(world.github.runs[0])
        world.now += 60
        for _ in range(2):
            self.assertIsNotNone(world.resume())
            self.assert_not_integrated(world)
            self.assertFalse(world.charging(), "A run GitHub reports finished is no longer active")

    def test_hosted_record_from_before_b2_is_not_resumed(self):
        world = self.world()
        checkpoint = json.loads(Path(".codeos2/session.json").read_text())
        checkpoint["pending"] = {"candidate": "c" * 40, "tree": "t" * 40, "run_id": "100"}
        Path(".codeos2/session.json").write_text(json.dumps(checkpoint))
        with patch.object(subprocess, "run", side_effect=lambda argv, *a, **k: (
                self.fail(f"{argv[0]} called") if argv[0] in ("gh", "ssh") else world.run(argv, *a, **k))):
            self.assertIsInstance(world.resume(), ValueError)
        self.assertEqual((world.launches, world.github.attempts), (0, 0))


if __name__ == "__main__":
    unittest.main()

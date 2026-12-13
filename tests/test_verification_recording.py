"""Independent results use the existing journal and distinguish invalid environments."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from codeos2 import runner, verification
from codeos2.dashboard import _entry_state
from codeos2.objective import Objective, directory
from codeos2.objective.verify import CheckFailure, Sandbox, verify


BASE = "a" * 40
CANDIDATE = "b" * 40
ENVIRONMENT = {"mode": "all", "runtimes": {"python": "pinned-python"}}


class VerificationRecording(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.evidence = self.root / "evidence"
        self.evidence.mkdir()
        (self.evidence / "check.log").write_text("checked\n")

    def events(self):
        with sqlite3.connect(self.root / ".codeos2/events.sqlite3") as db:
            return [(ts, layer, json.loads(body)) for ts, layer, body in
                    db.execute("SELECT ts, layer, body FROM events ORDER BY id")]

    def test_only_complete_bindings_append_a_verdict(self):
        defaults = dict(candidate=CANDIDATE, outcome="pass", baseline=BASE, checks="pinned-checks",
                        environment=ENVIRONMENT, evidence_directory=self.evidence)
        with directory(self.root):
            for invalid in (dict(candidate="abc"), dict(baseline=BASE.upper()), dict(checks=" "),
                            dict(environment={"mode": "all"}), dict(evidence_directory=self.root / "missing"),
                            dict(corrects=[]), dict(outcome="unknown")):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    verification.record_result(**(defaults | invalid))
            self.assertFalse(Path(".codeos2/events.sqlite3").exists())
            verification.record_result(**defaults)
            (self.evidence / "check.log").write_text("new evidence\n")
            verification.record_result(**(defaults | {"outcome": "inconclusive", "corrects": ["old verdict / checks"]}))
        first, second = self.events()
        self.assertEqual(first[1:], ("trust", dict(source="Independent verification", candidate=CANDIDATE,
                         baseline=BASE, checks="pinned-checks", environment=ENVIRONMENT, verdict="pass",
                         status="Verified", evidence=first[2]["evidence"])))
        self.assertEqual(second[2]["status"], "Inconclusive")
        self.assertEqual(second[2]["corrects"], ["old verdict / checks"])
        self.assertNotEqual(first[2]["evidence"], second[2]["evidence"])
        state = _entry_state([first, second])
        self.assertEqual(state[0]["verdict"], "inconclusive")
        self.assertEqual(state[-1], ("pass", CANDIDATE))
        for missing in ("baseline", "checks", "environment", "evidence"):
            body = {key: value for key, value in first[2].items() if key != missing}
            self.assertEqual(_entry_state([(first[0], first[1], body)])[0]["verdict"], "none")

    def test_runner_appends_one_bound_result(self):
        path = self.root / ".codeos2/session.json"
        path.parent.mkdir()
        contract = {"scope": ["codeos2/"], "rounds": 0, "intent": "Fixture", "interface": "Fixture",
                    "checks": ["test"]}
        identity = {"project": str(self.root), "base": BASE, "vm": "guest", "verifier_digest": "pinned-checks"}
        checkpoint = {**identity, "round": 0, "seen": [], "turn_finished": True}
        with (directory(self.root),
              patch.object(runner, "framework_preflight", return_value=(identity, "verify.sh")),
              patch.object(runner, "framework_candidate", return_value=(CANDIDATE, "tree")),
              patch.object(runner, "verify_local", side_effect=[None, None]) as checks,
              patch.object(runner, "remaining_time", return_value=60),
              patch.object(runner, "git") as git):
            runner.run_framework(SimpleNamespace(resume=True), path, contract, checkpoint,
                                 Mock(), Mock(), Mock(), Mock())
        self.assertEqual([call.args[1] for call in checks.call_args_list], ["offline", "guest"])
        git.assert_called_once_with("update-ref", f"refs/heads/candidates/{CANDIDATE}", CANDIDATE)
        [body] = [body for _, layer, body in self.events() if layer == "trust"]
        [attempt] = (path.parent / "evidence" / CANDIDATE).iterdir()
        self.assertEqual(body["evidence"], verification.evidence_digest(attempt))
        self.assertEqual((body["source"], body["verdict"], body["baseline"], body["checks"]),
                         ("Independent verification", "pass", BASE, "pinned-checks"))

    def test_historical_candidate_opens_without_execution_approval(self):
        repo = self.root / "repo"
        repo.mkdir()
        origin = self.root / "origin"
        auth = self.root / "authorization"
        auth.mkdir()
        env = {**os.environ, **{f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER")
                                for key, value in (("NAME", "Owner"), ("EMAIL", "owner@example.test"))}}

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=repo, env=env, text=True).strip()

        git("init", "-qb", "main")
        git("init", "-q", "--bare", str(origin))
        git("remote", "add", "origin", str(origin))
        git("commit", "-qm", "Baseline", "--allow-empty")
        base = git("rev-parse", "HEAD")
        git("checkout", "-qb", "candidate")
        git("commit", "-qm", "Historical candidate", "--allow-empty")
        candidate = git("rev-parse", "HEAD")
        git("checkout", "-q", "main")
        (repo / "spec").mkdir()
        (repo / "spec/project.json").write_text(json.dumps({"upgrades": [
            {"id": "UP", "objectives": [{"id": "OBJECTIVE", "title": "Verification fixture"}]}]}))
        git("add", "spec")
        git("commit", "-qm", "Register the objective")
        git("push", "-q", "origin", "main")
        (repo / ".codeos2").mkdir()
        with sqlite3.connect(repo / ".codeos2/execution.sqlite3") as db:
            db.executescript("CREATE TABLE budget (id, started, spend); INSERT INTO budget VALUES (1, 50, 0);"
                             "CREATE TABLE events(id INTEGER PRIMARY KEY, layer, body);")
            db.execute("INSERT INTO events VALUES (NULL, 'direction', ?)",
                       (json.dumps({"authorization": "closed"}),))
        (auth / "checks").mkdir()
        (auth / "checks/test_owner.py").touch()
        contract = dict(mode="framework", objective="OBJECTIVE", intent="Verify", interface="Fixture",
                        checks=["Owner check"], scope=["value.py"], rounds=0,
                        authorization=dict(limit_usd=1, limit_seconds=60, model="gpt-5.4-mini-2026-03-17",
                                           previous="execution.sqlite3"), verification=dict(candidate=candidate))
        (auth / "contract.json").write_text(json.dumps(contract))
        objective = Objective(repo, auth)
        objective.pin()
        objective.open()
        objective.load()
        with objective.verification_time() as remaining:
            self.assertGreater(remaining, 0)
            self.assertLessEqual(remaining, 60)
        with sqlite3.connect(objective.db) as db:
            started, ended = db.execute("SELECT started_at, ended_at FROM intervals").fetchone()
            self.assertGreater(ended, started)
        self.assertEqual(objective.base, base)
        self.assertEqual(objective.authorization["purpose"], "verification")
        self.assertEqual(objective.authorization["candidate"], candidate)
        self.assertFalse((objective.state / "live-approved-base").exists())
        with self.assertRaisesRegex(ValueError, "differs from the verification authorization"):
            verify(objective, "all", git("rev-parse", "main"), 60)
        objective.close()
        with self.assertRaisesRegex(ValueError, "Authorization is not open"):
            objective.load()

    def test_combined_verification_runs_baseline_guest_before_candidate(self):
        objective = SimpleNamespace(base=BASE, verification_candidate=CANDIDATE, omission=None,
                                    path=self.root, checkout=self.root, digest="pinned-checks",
                                    contract={}, verification_time=lambda: nullcontext(60),
                                    verification_environment=lambda **kw: ENVIRONMENT)
        cases = [(None, True, True, "pass", 2), (CheckFailure("offline failed"), True, True, "fail", 2),
                 (None, True, False, "fail", 2), (None, False, True, "inconclusive", 1),
                 (FileNotFoundError("docker"), True, True, "inconclusive", 2)]
        attempts = []
        for offline_error, baseline_passes, candidate_passes, verdict, expected_guest_count in cases:
            with self.subTest(verdict=verdict, offline_error=offline_error):
                guest_versions = []

                def export(_, commit, path, *parts, remaining):
                    path.mkdir()
                    if parts == ("tests/guest",):
                        suite = path / "tests/guest/test_fixture.py"
                        suite.parent.mkdir(parents=True)
                        suite.touch()
                    else:
                        (path / "version").write_text(commit)

                def sandbox_run(_, runtime, mounts, workdir, env, command, log, *, user):
                    sources = {target: path for path, target in mounts}
                    guest_versions.append((sources["/candidate"] / "version").read_text())
                    self.assertEqual(command[-1], "/baseline/tests/guest")
                    self.assertEqual(env, {"PYTHONPATH": "/candidate"})
                    self.assertIn(f":{user}:", sources["/etc/passwd"].read_text())
                    log.write_text("guest checks\n")
                    return baseline_passes if len(guest_versions) == 1 else candidate_passes

                with (patch("codeos2.objective.verify.offline", side_effect=offline_error),
                      patch("codeos2.objective.verify.forwarded", return_value=nullcontext([])),
                      patch("codeos2.objective.verify.export", side_effect=export),
                      patch("codeos2.objective.verify.tree", return_value=[]),
                      patch.object(Sandbox, "run", sandbox_run)):
                    feedback = verify(objective, "all", CANDIDATE, 60)
                self.assertEqual(feedback is None, verdict == "pass")
                self.assertEqual(guest_versions, [BASE, CANDIDATE][:expected_guest_count])
                attempts.append(verdict)
                self.assertEqual([event[2]["verdict"] for event in self.events()], attempts)
        self.assertEqual(len(list((self.evidence / CANDIDATE).glob("all-*/all.log"))), len(cases))

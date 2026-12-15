"""Offline framework suites are omitted only for an established maintenance boundary."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from codeos2.objective.verify import CheckFailure, Sandbox, offline, verify


PROJECT = "projects/reference"
CONTRACT = f"{PROJECT}/contract.json"
CASE = f"{PROJECT}/acceptance/case.txt"
FRAMEWORK = ["candidate-python-0.log", "candidate-node.log", "baseline-python-0.log", "baseline-node.log"]
STRUCTURAL = ["objective-python-0.log", "objective-node.log"]
NOTE = "framework-not-applicable.log"


class OfflineMaintenanceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.test")
        self.write(CONTRACT, "not parsed by offline verification")
        self.write(CASE)
        self.write("tests/test_framework.py")
        self.write("tests/framework.mjs")
        self.commit()
        checks = self.root / "checks"
        (checks / "nested").mkdir(parents=True)
        files = [checks / "nested/test_owner.py", checks / "nested/owner.mjs"]
        for file in files:
            file.touch()
        self.objective = SimpleNamespace(root=self.repo, checkout=self.repo, path=self.root / "objective",
                                         base=self.git("rev-parse", "HEAD"), checks=checks, git=self.git,
                                         inputs=lambda: [None, *files], verification_candidate=None,
                                         contract={"scope": ["codeos2/", "tests/", "projects/"]})

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def write(self, name, text="fixture\n"):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "Fixture")
        return self.git("rev-parse", "HEAD")

    def run_offline(self, candidate, expected, *, skip=False, fails=False, stale=()):
        with TemporaryDirectory(dir=self.root) as tmp:
            root = Path(tmp)
            evidence = root / "evidence"
            evidence.mkdir()
            for name in stale:
                (evidence / name).write_text("old evidence\n")
            calls = []

            def run(runtime, mounts, workdir, env, command, log, *, user):
                calls.append(log.name)
                log.write_text("fixture check output\n")
                return not (fails and log.name == STRUCTURAL[0])

            with patch.object(Sandbox, "run", side_effect=run):
                if fails:
                    with self.assertRaisesRegex(CheckFailure, "objective-python-0 failed"):
                        offline(self.objective, candidate, Sandbox(root, 30), evidence, require_checks=True)
                else:
                    offline(self.objective, candidate, Sandbox(root, 30), evidence, require_checks=True)
            self.assertEqual(calls, expected)
            self.assertEqual({log.name for log in evidence.iterdir()}, set(expected) | ({NOTE} if skip else set()))
            if skip:
                note = (evidence / NOTE).read_text()
                self.assertIn("Candidate and baseline Python and Node framework suites are not applicable", note)
                self.assertIn(f"protected maintenance boundary of '{PROJECT}'", note)

    def test_maintenance_add_modify_and_delete_need_only_structural_checks(self):
        # The checkout is not the candidate tree, and the declaration is not the decision.
        (self.repo / CASE).rename(self.repo / f"{PROJECT}/acceptance/renamed.txt")
        self.write(CONTRACT, "not a valid proposed contract")
        candidate = self.commit()
        self.git("reset", "--hard", self.objective.base)
        self.run_offline(candidate, STRUCTURAL, skip=True, stale=FRAMEWORK)
        self.run_offline(candidate, STRUCTURAL, skip=True, fails=True)

    def test_contract_deletion_still_identifies_project_from_baseline(self):
        (self.repo / CONTRACT).unlink()
        self.run_offline(self.commit(), STRUCTURAL, skip=True)

    def test_outside_paths_keep_the_full_suite_even_when_scope_names_maintenance(self):
        self.objective.contract["scope"] = [f"{PROJECT}/acceptance/"]
        for name in ("codeos2/new.py", "tests/test_added.py", "README.md", f"{PROJECT}/acceptance-extra/check"):
            with self.subTest(name=name):
                self.git("reset", "--hard", self.objective.base)
                self.write(CASE, "maintenance edit")
                self.write(name)
                self.run_offline(self.commit(), FRAMEWORK + STRUCTURAL, stale=[NOTE])

    def test_move_from_outside_counts_the_deleted_source(self):
        self.write(f"{PROJECT}/product/entry.txt")
        self.objective.base = self.commit()
        (self.repo / f"{PROJECT}/product/entry.txt").rename(self.repo / f"{PROJECT}/acceptance/entry.txt")
        self.run_offline(self.commit(), FRAMEWORK + STRUCTURAL)

    def test_multiple_projects_and_overlapping_projects_keep_full_suite(self):
        base = self.objective.base
        for project in ("projects/other", f"{PROJECT}/acceptance/nested"):
            with self.subTest(project=project):
                self.git("reset", "--hard", base)
                self.write(f"{project}/contract.json")
                self.objective.base = self.commit()
                self.write(CASE, "maintenance edit")
                if project == "projects/other":
                    self.write(f"{project}/acceptance/case.txt")
                self.run_offline(self.commit(), FRAMEWORK + STRUCTURAL)

    def test_new_project_and_empty_delta_keep_full_suite(self):
        self.run_offline(self.objective.base, FRAMEWORK + STRUCTURAL)
        self.write("projects/new/contract.json")
        self.write("projects/new/acceptance/case.txt")
        self.run_offline(self.commit(), FRAMEWORK + STRUCTURAL)

    def test_no_runnable_structural_checks_keeps_full_suite_and_no_checks_guard(self):
        self.objective.inputs = lambda: [None]
        self.write(CASE, "maintenance edit")
        self.run_offline(self.commit(), FRAMEWORK)
        for file in (self.repo / "tests").iterdir():
            file.unlink()
        self.objective.base = self.commit()
        self.write(CASE, "another edit")
        candidate = self.commit()
        with TemporaryDirectory(dir=self.root) as tmp, patch.object(Sandbox, "run") as run:
            with self.assertRaisesRegex(ValueError, "No offline checks found"):
                offline(self.objective, candidate, Sandbox(Path(tmp), 30), self.root, require_checks=True)
            run.assert_not_called()

    def test_admission_rejects_maintenance_changes_outside_objective_scope_first(self):
        self.objective.contract["scope"] = ["codeos2/"]
        self.write(CASE, "not authorized")
        candidate = self.commit()
        with patch("codeos2.objective.verify.offline") as run:
            self.assertIn(f"Change not allowed: M {CASE}", verify(self.objective, "offline", candidate, 30))
            run.assert_not_called()

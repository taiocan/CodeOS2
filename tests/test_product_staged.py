"""Staged product checks: mandatory for product candidates, established before implementation, never dropped.

Written by Claude Code, held on the host. Git, SSH commit signing, contracts, receipts and promotion are real,
through the commands the protected workflow runs. Only the clock and Docker (the product check runs) are
controlled at the process boundary. The hosted case reuses the B2 hosted fixture.
"""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from codeos2 import accept
try:
    import test_b2_hosted as hosted_fixture
except ImportError:  # Run as a staged check from tests/staged, next to the permanent tests.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import test_b2_hosted as hosted_fixture

PROJECT = "projects/reservations"
REAL_RUN = subprocess.run


class Docker:
    """Product check runs succeed unless their case is listed as failing. Every other docker call succeeds."""

    def __init__(self, failing=()):
        self.failing, self.cases = set(failing), []

    def __call__(self, argv, *args, **kwargs):
        if str(argv[0]) != "docker":
            return REAL_RUN(argv, *args, **kwargs)
        argv = [str(item) for item in argv]
        if "/suite/check.py" in argv:
            case = argv[argv.index("/suite/check.py") + 1]
            self.cases.append(case)
            if case in self.failing:
                if kwargs.get("check"):
                    raise subprocess.CalledProcessError(1, argv)
                return subprocess.CompletedProcess(argv, 1, b"", b"")
        output = "" if kwargs.get("text") else b""
        return subprocess.CompletedProcess(argv, 0, output, output)


class StagedProductTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.addCleanup(os.chdir, Path.cwd())
        (self.root / "host").mkdir()
        os.chdir(self.root / "host")
        self.enterContext(patch.dict(os.environ, {
            f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
            for field, value in (("NAME", "fixture"), ("EMAIL", "fixture@example.invalid"))}))
        key = self.root / "maintainer"
        REAL_RUN(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "maintainer", "-f", str(key)], check=True)
        self.key = key
        self.signer = "maintainer " + key.with_suffix(".pub").read_text().strip()
        Path(PROJECT, "product").mkdir(parents=True)
        Path(PROJECT, "product/server.py").write_text("# baseline\n")
        Path(PROJECT, "acceptance").mkdir()
        Path(PROJECT, "acceptance/check.py").write_text("# journey and lookup cases\n")
        self.write_contract(staged=["lookup"])
        accept.git("init", "-q", "-b", "main")
        accept.git("add", ".")
        accept.git("commit", "-qm", "baseline")
        self.base = accept.git("rev-parse", "HEAD")
        accept.git("clone", "-q", "--bare", ".", str(self.root / "remote.git"))
        accept.git("remote", "add", "origin", str(self.root / "remote.git"))

    def write_contract(self, **fields):
        contract = {"checks": ["journey"], "entry": "server.py", "runtime": "python@sha256:example",
                    "maintainer_signers": self.signer, **fields}
        Path(PROJECT, "contract.json").write_text(json.dumps({k: v for k, v in contract.items() if v is not None}))

    def commit(self, message, sign=False):
        options = ["-c", "gpg.format=ssh", "-c", f"user.signingkey={self.key}"] if sign else []
        accept.git(*options, "commit", "-qam", message, *(["-S"] if sign else []))
        candidate = accept.git("rev-parse", "HEAD")
        accept.git("reset", "-q", "--hard", self.base)
        return candidate

    def product_candidate(self):
        Path(PROJECT, "product/server.py").write_text("# candidate with lookup\n")
        return self.commit("candidate")

    def accept(self, action, candidate, mode, docker, *options):
        receipt = self.root / f"{action}-{candidate[:8]}.json"
        if action == "promote":
            receipt = self.root / f"verify-{candidate[:8]}.json"
        argv = ["accept", action, PROJECT, self.base, candidate, str(receipt), "--mode", mode, *options]
        with patch("sys.argv", argv), patch.object(subprocess, "run", docker):
            accept.main()
        return json.loads(receipt.read_text())

    def main(self):
        return accept.git("ls-remote", "origin", "refs/heads/main").split()[0]

    def test_staged_cases_are_mandatory_and_recorded_for_product_candidates(self):
        candidate = self.product_candidate()
        docker = Docker(failing={"lookup"})
        with self.assertRaises((ValueError, SystemExit)):
            self.accept("verify", candidate, "product", docker)
        receipt = json.loads((self.root / f"verify-{candidate[:8]}.json").read_text())
        self.assertEqual(receipt["results"], {"approved/journey": "pass", "approved/lookup": "fail"})
        self.assertIn("lookup", docker.cases, "The staged case runs from the protected baseline suite")
        with self.assertRaises((ValueError, SystemExit)):
            self.accept("promote", candidate, "product", Docker(), "--deadline", str(int(time.time()) + 600))
        self.assertEqual(self.main(), self.base)
        receipt = self.accept("verify", candidate, "product", Docker())
        self.assertEqual(receipt["results"], {"approved/journey": "pass", "approved/lookup": "pass"})
        self.accept("promote", candidate, "product", Docker(), "--deadline", str(int(time.time()) + 600))
        self.assertEqual(self.main(), candidate)

    def test_a_receipt_without_the_staged_result_cannot_promote(self):
        candidate = self.product_candidate()
        expected = accept.inspect(PROJECT, self.base, candidate, "product")[3]
        (self.root / f"verify-{candidate[:8]}.json").write_text(
            json.dumps({**expected, "results": {"approved/journey": "pass"}}))
        with self.assertRaises((ValueError, SystemExit)):
            self.accept("promote", candidate, "product", Docker(), "--deadline", str(int(time.time()) + 600))
        self.assertEqual(self.main(), self.base)

    def test_product_candidates_cannot_change_staged_obligations(self):
        Path(PROJECT, "product/server.py").write_text("# candidate\n")
        self.write_contract(staged=None)
        candidate = self.commit("drops the staged case")
        with self.assertRaises((ValueError, SystemExit)):
            self.accept("verify", candidate, "product", Docker())

    def test_maintenance_stages_a_case_the_current_product_does_not_pass_yet(self):
        self.write_contract(staged=["lookup", "history"])
        candidate = self.commit("stage history", sign=True)
        docker = Docker(failing={"lookup", "history"})
        receipt = self.accept("verify", candidate, "maintenance", docker)
        self.assertNotIn("lookup", docker.cases)
        self.assertNotIn("history", docker.cases)
        self.assertEqual(set(receipt["results"]), {"approved/journey", "proposed/journey"})
        self.assertTrue(set(receipt["results"].values()) == {"pass"})

    def test_maintenance_cannot_drop_a_staged_case(self):
        self.write_contract(staged=None)
        candidate = self.commit("drop lookup", sign=True)
        with self.assertRaises((ValueError, SystemExit)):
            self.accept("verify", candidate, "maintenance", Docker())

    def test_transfer_into_permanent_checks_requires_the_case_to_pass(self):
        self.write_contract(checks=["journey", "lookup"], staged=None)
        candidate = self.commit("make lookup permanent", sign=True)
        with self.assertRaises((ValueError, SystemExit)):
            self.accept("verify", candidate, "maintenance", Docker(failing={"lookup"}))
        receipt = self.accept("verify", candidate, "maintenance", Docker())
        self.assertEqual(receipt["results"].get("proposed/lookup"), "pass")


class StagedGitHub(hosted_fixture.GitHub):
    """The B2 GitHub fixture, whose receipts also carry the staged lookup case."""

    lookup = "fail"

    def handle(self, argv):
        code, output = super().handle(argv)
        if argv[1:3] == ["run", "download"] and code == 0:
            path = Path(argv[argv.index("--dir") + 1]) / "acceptance-1/receipt.json"
            receipt = json.loads(path.read_text())
            receipt["results"] = {"approved/journey": "pass", "approved/lookup": self.lookup}
            path.write_text(json.dumps(receipt))
        return code, output


class StagedHostedTests(unittest.TestCase):
    """A hosted rejection on a staged case is feedback for the next turn, not an unexplained stop."""

    @classmethod
    def setUpClass(cls):
        hosted_fixture.HostedTests.setUpClass.__func__(cls)
        host = cls.template / "host"
        contract = json.loads((host / hosted_fixture.PROJECT / "contract.json").read_text())
        (host / hosted_fixture.PROJECT / "contract.json").write_text(json.dumps({**contract, "staged": ["lookup"]}))
        for args in (["commit", "-qam", "stage lookup"], ["push", "-q", "origin", "main"]):
            subprocess.run(["git", "-C", host, *args], check=True, capture_output=True)

    setUp = hosted_fixture.HostedTests.setUp
    world = hosted_fixture.HostedTests.world

    def test_staged_rejection_is_trusted_feedback(self):
        world = self.world()
        world.github = StagedGitHub(world)
        world.github.outcome = "failure"
        error = world.resume()
        if "classify the failure" in str(error):  # owner-authorized stop for classification (2026-12-14)
            self.assertEqual(len(world.prompts), 1, "No model turn before classification")
            error = world.resume()
        self.assertIsInstance(error, ValueError, "The guest returns the same rejected tree")
        rejected = world.events("Rejected by hosted verification")
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0].get("verdict"), "fail")
        self.assertIn("lookup", rejected[0]["failures"])
        self.assertNotIn("journey", rejected[0]["failures"])
        self.assertIn("lookup", world.prompts[-1])
        self.assertEqual(world.integrated(), 0)

    def test_passing_staged_case_integrates(self):
        world = self.world()
        world.github = StagedGitHub(world)
        world.github.lookup = "pass"
        self.assertIsNone(world.resume())
        self.assertEqual(world.integrated(), 1)


if __name__ == "__main__":
    unittest.main()

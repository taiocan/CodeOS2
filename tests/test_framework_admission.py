import json
import os
from pathlib import Path
from subprocess import CalledProcessError, check_output
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from codeos2.accept import inspect, promote, validate_receipt


class FrameworkAdmissionTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        old = Path.cwd()
        self.addCleanup(os.chdir, old)
        os.chdir(directory)
        self.git("init", "-q")
        self.git("config", "user.name", "Acceptance fixture")
        self.git("config", "user.email", "acceptance@example.invalid")
        for key in ("owner", "other"):
            check_output(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", directory / key])
        self.git("config", "gpg.format", "ssh")
        self.key = directory / "owner"
        self.project = "projects/reservations"
        source = Path(self.project)
        (source / "acceptance").mkdir(parents=True)
        (source / "acceptance/check.py").write_text("pass\n")
        contract = {
            "checks": ["journey"], "runtime": "python@sha256:example", "entry": "server.py",
            "maintainer_signers": "owner " + (directory / "owner.pub").read_text(),
        }
        (source / "contract.json").write_text(json.dumps(contract))
        for filename in ("codeos2/accept.py", "tests/check.py", "spec/project.json"):
            path = Path(filename)
            path.parent.mkdir(exist_ok=True)
            path.write_text("# baseline\n")
        self.git("add", "projects", "codeos2", "tests", "spec")
        self.git("commit", "-qm", "approved baseline")
        self.base = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return check_output(["git", *args], text=True).strip()

    def candidate(self, filename, signer=None, *more):
        for name in (filename, *more):
            path = Path(name)
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text("# proposed change\n")
            self.git("add", name)
        signing = ("-c", f"user.signingkey={signer}") if signer else ()
        self.git(*signing, "commit", "-qm", "candidate", "-S" if signer else "--no-gpg-sign")
        candidate = self.git("rev-parse", "HEAD")
        self.git("reset", "--hard", self.base)
        return candidate

    def test_only_approved_signer_can_change_framework(self):
        for signer in (None, self.key.with_name("other")):
            with self.subTest(signer=signer), self.assertRaises(CalledProcessError):
                inspect(self.project, self.base, self.candidate("codeos2/accept.py", signer), "framework")
        signed = self.candidate("codeos2/accept.py", self.key)
        contract, _, _, expected = inspect(self.project, self.base, signed, "framework")
        self.assertEqual(expected["verifier"], self.git("rev-parse", f"{self.base}:codeos2/accept.py"))
        with self.assertRaisesRegex(ValueError, "outside authorized scope"):
            inspect(self.project, self.base, signed, "product")
        receipt = {**expected, "results": {"approved/journey": "pass", "framework/baseline-tests": "pass"}}
        validate_receipt(contract, expected, receipt)
        for actual in (
            {**receipt, "framework_checks": "candidate-defined"},
            {**receipt, "candidate": self.base},
            {**receipt, "results": {"approved/journey": "pass"}},
        ):
            with self.assertRaises(ValueError):
                validate_receipt(contract, expected, actual)
        Path("receipt.json").write_text(json.dumps(receipt))
        with patch("codeos2.accept.git", return_value="advanced refs/heads/main") as remote:
            with self.assertRaisesRegex(ValueError, "baseline advanced"):
                promote(contract, expected, Path("receipt.json"))
            remote.assert_called_once_with("ls-remote", "origin", "refs/heads/main")

    def test_missing_approved_signer_fails_closed(self):
        path = Path(self.project) / "contract.json"
        contract = json.loads(path.read_text())
        contract["maintainer_signers"] = ""
        path.write_text(json.dumps(contract))
        self.git("commit", "-qam", "unconfigured authority")
        self.base = self.git("rev-parse", "HEAD")
        signed = self.candidate("codeos2/accept.py", self.key)
        with self.assertRaisesRegex(ValueError, "No approved maintainer signer"):
            inspect(self.project, self.base, signed, "framework")

    def test_framework_signature_does_not_authorize_product(self):
        signed = self.candidate(f"{self.project}/product/server.py", self.key)
        with self.assertRaisesRegex(ValueError, "outside authorized scope"):
            inspect(self.project, self.base, signed, "framework")

    def test_framework_signature_registers_only_a_genuinely_new_project(self):
        files = ("projects/atlas/contract.json", "projects/atlas/acceptance/check.py", "projects/atlas/intent.md")
        signed = self.candidate(*files[:1], self.key, *files[1:])
        _, _, _, expected = inspect(self.project, self.base, signed, "framework")
        self.assertEqual(expected["verifier"], self.git("rev-parse", f"{self.base}:codeos2/accept.py"))
        with self.assertRaises(CalledProcessError):
            inspect(self.project, self.base, self.candidate(*files[:1], None, *files[1:]), "framework")
        for refused in (
            (files[0], "codeos2/accept.py"),                       # registration mixed with framework change
            (files[0], f"{self.project}/acceptance/extra.py"),     # registration mixed with an existing project
            (files[0], "projects/other/contract.json"),            # two new projects at once
            ("projects/atlas/acceptance/check.py",),               # no contract: not a project
            (f"{self.project}/intent.md",),                        # existing project: not new
        ):
            with self.subTest(refused=refused), self.assertRaisesRegex(ValueError, "outside authorized scope"):
                inspect(self.project, self.base, self.candidate(refused[0], self.key, *refused[1:]), "framework")

    def test_signed_maintenance_can_evolve_project_intent(self):
        signed = self.candidate(f"{self.project}/intent.md", self.key)
        inspect(self.project, self.base, signed, "maintenance")

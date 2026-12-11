"""Promotion cutoff at the protected boundary, through the command the protected workflow runs, with a real Git remote.

Written by Claude Code, held on the host. Only the clock and the process boundary are observed or controlled.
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

PROJECT = "projects/reservations"
# A push may run for 30 seconds. It must start at least 60 seconds before the cutoff.
PUSH_LIMIT, MARGIN = 30, 60


class PromotionCutoffTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.addCleanup(os.chdir, Path.cwd())
        (root / "host").mkdir()
        os.chdir(root / "host")
        self.enterContext(patch.dict(os.environ, {
            f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
            for field, value in (("NAME", "fixture"), ("EMAIL", "fixture@example.invalid"))}))
        product = Path(PROJECT, "product/server.py")
        product.parent.mkdir(parents=True)
        product.write_text("# baseline\n")
        Path(PROJECT, "acceptance").mkdir()
        Path(PROJECT, "acceptance/check.py").write_text("pass\n")
        self.contract = {"checks": ["journey"], "entry": "server.py", "runtime": "python@sha256:example",
                         "maintainer_signers": ""}
        Path(PROJECT, "contract.json").write_text(json.dumps(self.contract))
        accept.git("init", "-q", "-b", "main")
        accept.git("add", ".")
        accept.git("commit", "-qm", "baseline")
        self.base = accept.git("rev-parse", "HEAD")
        accept.git("clone", "-q", "--bare", ".", str(root / "remote.git"))
        accept.git("remote", "add", "origin", str(root / "remote.git"))
        product.write_text("# candidate\n")
        accept.git("commit", "-qam", "candidate")
        self.candidate = accept.git("rev-parse", "HEAD")
        accept.git("reset", "-q", "--hard", self.base)
        expected = accept.inspect(PROJECT, self.base, self.candidate, "product")[3]
        self.receipt = root / "receipt.json"
        self.receipt.write_text(json.dumps({**expected, "results": {"approved/journey": "pass"}}))

    def promote(self, *options):
        """Run the command that the protected workflow runs. Return the push time limits."""
        real_run, limits = subprocess.run, []

        def run(argv, *args, **kwargs):
            if list(argv[:2]) == ["git", "push"]:
                limits.append(kwargs.get("timeout"))
            return real_run(argv, *args, **kwargs)

        argv = ["accept", "promote", PROJECT, self.base, self.candidate, str(self.receipt), *options]
        with patch("sys.argv", argv), patch.object(subprocess, "run", run):
            accept.main()
        return limits

    def main(self):
        return accept.git("ls-remote", "origin", "refs/heads/main").split()[0]

    def test_product_promotion_needs_a_usable_cutoff(self):
        now = int(time.time())
        for deadline in (None, "", "soon", now - 1, now + MARGIN - 5):
            with self.subTest(deadline=deadline):
                options = () if deadline is None else ("--deadline", str(deadline))
                with self.assertRaises((ValueError, TimeoutError, SystemExit)):
                    self.promote(*options)
                self.assertEqual(self.main(), self.base)

    def test_push_is_bounded_inside_the_authorization(self):
        limits = self.promote("--deadline", str(int(time.time()) + MARGIN + 60))
        self.assertEqual(self.main(), self.candidate)
        self.assertEqual(len(limits), 1)
        self.assertIsNotNone(limits[0])
        self.assertLessEqual(limits[0], PUSH_LIMIT)

    def test_cutoff_is_read_after_slow_validation(self):
        """Time spent validating must not be counted from an earlier check."""
        real_run, real_time, offset = subprocess.run, time.time, [0]

        def slow(argv, *args, **kwargs):
            if list(argv[:2]) == ["git", "ls-remote"]:
                offset[0] = 300
            return real_run(argv, *args, **kwargs)

        deadline = int(real_time()) + MARGIN + 60
        with (patch.object(subprocess, "run", slow),
              patch("time.time", side_effect=lambda: real_time() + offset[0]),
              self.assertRaises((ValueError, TimeoutError))):
            self.promote("--deadline", str(deadline))
        self.assertEqual(self.main(), self.base)


if __name__ == "__main__":
    unittest.main()

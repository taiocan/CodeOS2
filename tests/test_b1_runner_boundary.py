"""Independent prelaunch regression through the production runner."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from codeos2 import budget, runner
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal


class RunnerBoundaryTests(unittest.TestCase):
    def assert_prelaunch_denial(self, exhausted):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "contract.json").write_text(json.dumps({
                "intent": "pilot", "interface": "fixture", "checks": ["journey"],
            }))
            state = root / ".codeos2"
            state.mkdir()
            args = SimpleNamespace(project=project, vm="pilot", guest_repo="/guest", resume=True)
            now = time.time()
            with patch(f"{JOURNAL}.DATABASE", state / "events.sqlite3"):
                expiry = now - 1 if exhausted == "expiry" else None
                started, _ = budget.ledger(initialize=True, durable=True, expiry=expiry)
                if exhausted == "active":
                    budget.reconcile_interval("fixture", "fixture", now - budget.SECONDS - 1, now)
                runner.save_session(state / "session.json", {
                    "project": str(project), "base": "base", "vm": "pilot",
                    "guest_repo": "/guest", "deadline": expiry if expiry is not None else started + budget.SECONDS,
                    "attempt": 0,
                })
                prepare = Mock(side_effect=AssertionError("Model preparation after exhaustion"))
                with (
                    patch.object(runner, "Path", side_effect=lambda path: root / path),
                    patch.object(runner, "git", side_effect=["base", "base refs/heads/main", ""]),
                    patch.object(runner.subprocess, "Popen") as process,
                    self.assertRaises((ValueError, TimeoutError)),
                ):
                    runner.run(args, prepare)
                prepare.assert_not_called()
                process.assert_not_called()
                self.assertEqual(budget.snapshot()["spend"], 0)

    def test_explicit_expiry_denies_prelaunch(self):
        self.assert_prelaunch_denial("expiry")

    def test_active_exhaustion_denies_prelaunch(self):
        self.assert_prelaunch_denial("active")

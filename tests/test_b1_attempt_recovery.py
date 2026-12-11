"""Production runner recovery checks using real subprocess exit statuses."""
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from codeos2 import budget, runner


class AttemptRecoveryTests(unittest.TestCase):
    def exercise(self, root, disconnected):
        database = root / "events.sqlite3"
        project = root / "project"
        project.mkdir()
        (project / "contract.json").write_text(json.dumps({
            "intent": "pilot", "interface": "fixture", "checks": ["journey"],
        }))
        checkpoint = root / ".codeos2/session.json"
        checkpoint.parent.mkdir()
        args = SimpleNamespace(project=project, vm="pilot", guest_repo="/guest", resume=True)
        real_popen = subprocess.Popen
        launches = []

        def launch(command, *args, **kwargs):
            self.assertIn("ssh", command)
            launches.append(command)
            return real_popen(["/bin/sh", "-c", "exit 255" if disconnected else "exit 0"],
                              *args, **kwargs)

        def intervals():
            with sqlite3.connect(database) as db:
                return db.execute(
                    "SELECT operation_id, started_at, ended_at FROM intervals ORDER BY started_at"
                ).fetchall()

        def run_once():
            with (
                patch.object(runner, "Path", side_effect=lambda path: root / path),
                patch.object(runner, "git", side_effect=["base", "base refs/heads/main", ""]),
                patch.object(runner, "guest", side_effect=subprocess.CalledProcessError(255, "ssh"))
                    if disconnected else patch.object(runner, "guest", return_value=SimpleNamespace(stdout=b"")),
                patch.object(runner.subprocess, "Popen", side_effect=launch),
            ):
                try:
                    runner.run(args, lambda: None)
                except (ValueError, TimeoutError, subprocess.SubprocessError) as error:
                    return error
                self.fail("Fixture must stop before candidate submission")

        with patch("codeos2.dashboard.DATABASE", database):
            started, _ = budget.ledger(initialize=True)
            runner.save_session(checkpoint, {
                "project": str(project), "base": "base", "vm": "pilot",
                "guest_repo": "/guest", "deadline": started + budget.SECONDS,
                "freehand_session": "native", "attempt": 0,
            })
            run_once()
            first = intervals()
            self.assertEqual(len(first), 1)
            if disconnected:
                self.assertIsNone(first[0][2], "SSH failure is not a trusted guest terminal observation")
                run_once()
                self.assertEqual(len(launches), 1, "Unreconciled execution must block duplicate launch")
                self.assertEqual(intervals(), first)
            else:
                self.assertIsNotNone(first[0][2])
                run_once()
                second = intervals()
                self.assertEqual(len(launches), 2)
                self.assertEqual(len(second), 2, "A new execution needs a distinct interval")
                self.assertEqual(second[0], first[0])
                self.assertNotEqual(second[0][0], second[1][0])
                self.assertIsNotNone(second[1][2])
                with sqlite3.connect(database) as db:
                    observations = db.execute(
                        "SELECT observation_id, operation_id, started_at, ended_at FROM interval_terminations"
                    ).fetchall()
                self.assertTrue(observations)
                for observation in observations:
                    budget.reconcile_interval(*observation)
                self.assertEqual(intervals(), second)

    def test_disconnect_leaves_interval_unresolved_and_blocks_duplicate_execution(self):
        with TemporaryDirectory() as directory:
            self.exercise(Path(directory), disconnected=True)

    def test_retry_uses_distinct_interval_and_old_observations_replay(self):
        with TemporaryDirectory() as directory:
            self.exercise(Path(directory), disconnected=False)

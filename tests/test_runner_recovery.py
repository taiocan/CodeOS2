import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from codeos2 import runner


class RecoveryTests(unittest.TestCase):
    def test_resume_ambiguous_dispatch_does_not_dispatch_or_execute_again(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "contract.json").write_text(json.dumps({"intent": "pilot", "checks": ["journey"]}))
            state = root / ".codeos2"
            state.mkdir()
            runner.save_session(state / "session.json", {
                "project": str(project), "base": "base", "vm": "pilot", "guest_repo": "/guest",
                "deadline": 7300, "attempt": 1, "freehand_session": "native",
                "pending": {"candidate": "candidate", "tree": "tree"},
            })
            args = SimpleNamespace(project=project, vm="pilot", guest_repo="/guest", resume=True)
            with (
                patch.object(runner, "Path", side_effect=lambda path: root / path),
                patch.object(runner, "git", side_effect=["base", "base refs/heads/main", ""]),
                patch.object(runner, "ledger", return_value=(100, 0)),
                patch.object(runner, "record"),
                patch.object(runner.time, "monotonic", side_effect=[0, 0, 61]),
                patch.object(runner.time, "time", return_value=101),
                patch.object(runner.time, "sleep"),
                patch.object(runner, "call", return_value='{"workflow_runs": []}'),
                patch.object(runner, "command") as command,
                patch.object(runner.subprocess, "Popen") as process,
            ):
                with self.assertRaisesRegex(ValueError, "Dispatch outcome is unclear"):
                    runner.run(args)
                command.assert_not_called()
                process.assert_not_called()
            self.assertEqual(json.loads((state / "session.json").read_text())["freehand_session"], "native")

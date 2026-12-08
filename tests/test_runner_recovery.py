import json
from subprocess import CalledProcessError
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from codeos2 import runner


class RecoveryTests(unittest.TestCase):
    def test_git_preflight_checks_author_and_committer(self):
        with patch.object(runner, "git", side_effect=["author", CalledProcessError(128, "git")]) as git:
            with patch.object(runner, "record") as record:
                with self.assertRaisesRegex(ValueError, "host Git committer identity"):
                    runner.check_git_identity()
                self.assertEqual([call.args for call in git.call_args_list],
                                 [("var", "GIT_AUTHOR_IDENT"), ("var", "GIT_COMMITTER_IDENT")])
                self.assertEqual(record.call_args.kwargs["source"], "Host Git")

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
                    runner.run(args, Mock())
                command.assert_not_called()
                process.assert_not_called()
            self.assertEqual(json.loads((state / "session.json").read_text())["freehand_session"], "native")

    def test_pending_hosted_run_recovers_results_before_using_model(self):
        for promoted in (False, True):
            with self.subTest(promoted=promoted), TemporaryDirectory() as directory:
                self.check_pending_recovery(Path(directory), promoted)

    def check_pending_recovery(self, root, promoted):
        project = root / "project"
        project.mkdir()
        contract = {"intent": "pilot", "checks": ["journey"]}
        (project / "contract.json").write_text(json.dumps(contract))
        state = root / ".codeos2"
        state.mkdir()
        path = state / "session.json"
        expected = {"baseline": "base", "candidate": "candidate", "mode": "product"}
        runner.save_session(path, {
            "project": str(project), "base": "base", "vm": "pilot", "guest_repo": "/guest",
            "deadline": 7300, "attempt": 1, "freehand_session": "native",
            "pending": {"candidate": "candidate", "tree": "tree", "run_id": "42"},
        })
        args = SimpleNamespace(project=project, vm="pilot", guest_repo="/guest", resume=True)

        def download(command, **kwargs):
            self.assertEqual(command[:4], ["gh", "run", "download", "42"])
            receipt = Path(command[-1]) / "receipt.json"
            result = "pass" if promoted else "fail"
            receipt.write_text(json.dumps({**expected, "results": {"approved/journey": result}}))

        remote = "candidate" if promoted else "base"
        git = ["base", f"{remote} refs/heads/main", "", f"{remote} refs/heads/main"]
        prepare = Mock(side_effect=RuntimeError("stop before contacting model"))
        with (
            patch.object(runner, "Path", side_effect=lambda path: root / path),
            patch.object(runner, "git", side_effect=git),
            patch.object(runner, "ledger", return_value=(100, 8)),
            patch.object(runner, "record"),
            patch.object(runner, "inspect", return_value=(contract, None, None, expected)),
            patch.object(runner, "watch", return_value=promoted) as watch,
            patch.object(runner, "command", side_effect=download) as command,
            patch.object(runner, "call", return_value="https://github.com/example/run/42"),
            patch.object(runner.time, "time", return_value=101),
        ):
            if promoted:
                runner.run(args, prepare)
                prepare.assert_not_called()
            else:
                with self.assertRaisesRegex(RuntimeError, "stop before contacting model"):
                    runner.run(args, prepare)
                prepare.assert_called_once()
                saved = json.loads(path.read_text())
                self.assertNotIn("pending", saved)
                self.assertIn("approved/journey", saved["feedback"])
                self.assertEqual(saved["freehand_session"], "native")
                self.assertEqual(saved["deadline"], 7300)
            watch.assert_called_once_with("42", deadline=7300, baseline="base")
            command.assert_called_once()

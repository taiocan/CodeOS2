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
                # Owner-authorized 2026-12-14: the run may stop for classification before contacting the model.
                with self.assertRaisesRegex((RuntimeError, ValueError), "stop before contacting model|classify the failure") as stopped:
                    runner.run(args, prepare)
                if isinstance(stopped.exception, ValueError):
                    prepare.assert_not_called()
                else:
                    prepare.assert_called_once()
                saved = json.loads(path.read_text())
                self.assertNotIn("pending", saved)
                self.assertIn("approved/journey", saved["feedback"])
                self.assertEqual(saved["freehand_session"], "native")
                self.assertEqual(saved["deadline"], 7300)
            watch.assert_called_once_with("42", deadline=7300, baseline="base")
            command.assert_called_once()

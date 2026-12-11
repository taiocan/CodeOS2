import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from codeos2 import accept, budget, hosted


class HostedTests(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(budget, "connect", side_effect=lambda: sqlite3.connect(Path(directory) / "ledger")))
        self.clock = self.enterContext(patch.object(hosted.time, "time", return_value=100))
        budget.ledger(initialize=True, durable=True)
        self.operation = {"identity": "identity", "project": "project", "candidate": "candidate",
                          "baseline": "base", "cutoff": 160, "intent": 100, "run_id": "42"}

    def test_failed_dispatch_is_attempted_once_and_ambiguous_discovery_stays_charged(self):
        saved = []

        def git(command, *args):
            if command == "rev-parse":
                return "blob"
            self.assertEqual(len(saved), 1)
            self.clock.return_value = 101
            self.assertEqual(budget.snapshot()["active"], 1)

        error = subprocess.CalledProcessError(1, "gh")
        runs = {"workflow_runs": [{"id": 42, "display_title": "Verify candidate other-identity"}]}
        with (patch.object(hosted, "git", side_effect=git) as git_mock,
              patch.object(hosted, "gh", side_effect=[error, json.dumps(runs)]) as gh,
              patch.object(hosted, "watch") as watch):
            operation = hosted.dispatch("project", "candidate", "base", lambda op: saved.append(dict(op)))
            self.assertEqual(saved, [operation])
            self.assertEqual(operation["cutoff"], 100 + budget.SECONDS)
            self.assertRegex(operation["identity"], r"^[0-9a-f]{64}$")
            git_mock.assert_called_with("push", "origin", "candidate:refs/heads/candidates/candidate")
            gh.assert_called_once_with("workflow", "run", "accept.yml", "--ref", "main", "-f", "project=project",
                                       "-f", "candidate=candidate", "-f", f'deadline={operation["cutoff"]}',
                                       "-f", f'dispatch={operation["identity"]}', timeout=60)
            with self.assertRaisesRegex(ValueError, "Ambiguous hosted runs"):
                hosted.resume(operation, Mock())
            watch.assert_not_called()
            self.assertEqual(gh.call_count, 2)
        self.clock.return_value = 170
        self.assertEqual(budget.snapshot()["active"], 70)

    def test_cancellation_keeps_charging_until_github_records_completion(self):
        self.clock.return_value = 165
        del self.operation["run_id"]
        persist = Mock()
        runs = {"workflow_runs": [{"id": 42, "display_title": "Verify candidate identity"}]}
        with (patch.object(hosted, "watch", side_effect=TimeoutError) as watch,
              patch.object(hosted, "gh", side_effect=[json.dumps(runs), subprocess.CalledProcessError(1, "gh")]) as gh,
              self.assertRaises(TimeoutError)):
            hosted.resume(self.operation, persist)
        self.assertEqual(gh.call_args_list, [
            call("api", "repos/{owner}/{repo}/actions/workflows/accept.yml/runs"
                        "?branch=main&event=workflow_dispatch&head_sha=base&per_page=100"),
            call("run", "cancel", "42"),
        ])
        self.assertEqual(watch.call_args_list, [call("42", deadline=160, baseline="base"),
                                               call("42", deadline=285, baseline="base")])
        persist.assert_called_once_with({**self.operation, "run_id": "42"})
        self.assertEqual(budget.snapshot()["active"], 65)

        self.clock.return_value = 300
        completion = dict(status="completed", conclusion="cancelled", updatedAt="1970-01-01T00:02:55Z")
        # Crash after saving the end, but before closing the interval.
        with (patch.object(hosted, "watch"), patch.object(hosted, "gh", return_value=json.dumps(completion)),
              self.assertRaises(KeyboardInterrupt)):
            hosted.resume(self.operation, Mock(side_effect=KeyboardInterrupt))
        self.assertEqual(self.operation["ended"], 175)
        self.assertEqual(budget.snapshot()["active"], 200)
        with (patch.object(hosted, "watch") as watch,
              patch.object(hosted, "gh", side_effect=subprocess.CalledProcessError(1, "gh")),
              self.assertRaisesRegex(ValueError, "download")):
            hosted.resume(self.operation, persist)
        watch.assert_not_called()
        self.assertEqual(budget.snapshot()["active"], 75)

    def test_promotion_uses_earliest_push_and_rejects_late_integration(self):
        self.operation.update(ended=180, conclusion="success")
        expected = {"candidate": "candidate", "baseline": "base", "mode": "product"}
        receipt = {**expected, "results": {"approved/check": "pass"}}

        def gh(*args, **kwargs):
            if args[:2] == ("run", "download"):
                (Path(args[-1]) / "receipt.json").write_text(json.dumps(receipt))
            elif args[0] == "api":
                return json.dumps(activity)
            else:
                return "https://github.com/example/run/42"

        with (patch.object(hosted, "gh", side_effect=gh), patch.object(hosted, "record") as record,
              patch.object(hosted, "git", return_value="candidate refs/heads/main"),
              patch.object(hosted, "inspect", return_value=({"checks": ["check"]}, None, None, expected))):
            activity = [{"after": "candidate"}]
            with self.assertRaisesRegex(ValueError, "Could not establish when"):
                hosted.resume(self.operation, Mock())
            activity.append({"after": "candidate", "timestamp": "1970-01-01T00:02:41Z"})
            with self.assertRaisesRegex(ValueError, "after the authorized cutoff"):
                hosted.resume(self.operation, Mock())
            self.assertEqual([event.kwargs["status"] for event in record.call_args_list], ["Authorization incident"])
            activity.append({"after": "candidate", "timestamp": "1970-01-01T00:02:40Z"})
            self.assertIsNone(hosted.resume(self.operation, Mock()))
            self.assertEqual(record.call_args.kwargs["status"], "Integrated")

    def test_product_push_requires_a_deadline_with_at_least_sixty_seconds_left(self):
        expected = {"candidate": "candidate", "baseline": "base", "mode": "product"}
        receipt = Mock()
        receipt.read_text.return_value = json.dumps({**expected, "results": {"approved/check": "pass"}})
        with (patch.object(accept, "git", return_value="base refs/heads/main"),
              patch.object(accept.subprocess, "run") as push):
            for deadline in (None, 159):
                with self.assertRaises(ValueError):
                    accept.promote({"checks": ["check"]}, expected, receipt, deadline)
            push.assert_not_called()
            accept.promote({"checks": ["check"]}, expected, receipt, 160)
        push.assert_called_once_with(["git", "push", "origin", "candidate:refs/heads/main"], check=True, timeout=30)

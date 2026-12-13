from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from codeos2 import budget, dashboard, runner, vm
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal


class RunnerSimplificationTests(unittest.TestCase):
    def test_discovery_refuses_an_open_legacy_interval_without_changing_it(self):
        with TemporaryDirectory() as directory, patch(f"{JOURNAL}.DATABASE", Path(directory) / "ledger.sqlite3"):
            budget.ledger(initialize=True, durable=True)
            started = time.time()
            budget.reconcile_interval("legacy:open", "codeos2-legacy", started, None)
            activity = vm.GuestActivity(Path(directory) / "qemu.pid", started)
            with patch.object(activity, "identify") as identify:
                with self.assertRaisesRegex(ValueError, "Unreconciled legacy attempt interval"):
                    activity.discover()
                identify.assert_not_called()
            with closing(journal.connect()) as db:
                self.assertEqual(db.execute("SELECT operation_id, started_at, ended_at FROM intervals").fetchall(),
                                 [("codeos2-legacy", started, None)])

    def test_only_local_verifier_rejections_record_failed_candidate_evidence(self):
        contract = {"scope": ["codeos2/"], "rounds": 1, "intent": "pilot", "interface": "fixture", "checks": ["case"]}
        identity = {"project": "project", "base": "base"}
        rejected = call("trust", source="Host verifier", status="Rejected by local verification",
                        candidate="candidate", verdict="fail")
        for replies, modes in (([""], ["offline"]), ([None, "failed"], ["offline", "guest"]), ([], [])):
            with self.subTest(modes=modes), TemporaryDirectory() as directory:
                path = Path(directory) / "session.json"
                checkpoint = {**identity, "round": 0, "seen": [], "turn_finished": True, "completed": {"old": "verified"}}
                candidate = Mock(return_value=("candidate", "tree"),
                                 side_effect=None if modes else ValueError("No patch"))
                with (patch.object(runner, "framework_preflight", return_value=(identity, "verify.sh")),
                      patch.object(runner, "framework_candidate", candidate),
                      patch.object(runner, "verify_local", side_effect=replies) as verify,
                      patch.object(runner, "remaining_time", return_value=60),
                      patch.object(runner, "record") as record):
                    def next_round():
                        self.assertEqual(record.call_args_list[1:], [rejected] if modes else [])
                        self.assertNotIn("completed", json.loads(path.read_text()))
                        raise RuntimeError("next round")

                    with self.assertRaisesRegex(RuntimeError, "next round"):
                        runner.run_framework(SimpleNamespace(resume=True), path, contract, checkpoint,
                                             Mock(), next_round, Mock(), Mock())
                    self.assertEqual([entry.args[1] for entry in verify.call_args_list], modes)

"""Owner-approved Slice A assertion draft, run independently from FreeHand tests."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from codeos2 import budget, runner
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal


class SliceAResourceAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.database = self.root / "events.sqlite3"
        self.enterContext(patch(f"{JOURNAL}.DATABASE", self.database))

    def test_expired_pre_upgrade_ledger_refuses_reservation_after_reopen(self):
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TABLE budget (id INTEGER PRIMARY KEY, started REAL, spend INTEGER)")
            db.execute("INSERT INTO budget VALUES (1, 100, 0)")
        with patch("codeos2.budget.time.time", return_value=100 + budget.SECONDS + 1):
            with self.assertRaises(TimeoutError):
                budget.reserve(1)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT started,spend FROM budget").fetchone(), (100, 0))

    def test_checkpoint_total_cannot_debit_sqlite(self):
        with patch("codeos2.budget.time.time", return_value=100):
            budget.ledger(initialize=True, durable=True)
            runner.save_session(self.root / "session.json", {
                "budget": {"active_spent_seconds": 50},
                "active_started_at": 100,
                "active_checkpoint": 100,
            })
        self.assertEqual(budget.snapshot()["active"], 0)

    def test_crash_replay_and_conflict_use_real_sqlite(self):
        with patch("codeos2.budget.time.time", return_value=100):
            budget.ledger(initialize=True, durable=True)
        checkpoint = self.root / "session.json"
        checkpoint.write_text('{"operation_id":"run-1"}')
        with patch("codeos2.budget.time.time", return_value=120):
            budget.reconcile_interval("event-1", "run-1", 100, 110)
            with patch.object(Path, "replace", side_effect=OSError("interrupted checkpoint")):
                with self.assertRaises(OSError):
                    runner.save_session(checkpoint, {"operation_id": "run-1", "observed": "event-1"})
            self.assertEqual(checkpoint.read_text(), '{"operation_id":"run-1"}')
            budget.reconcile_interval("event-1", "run-1", 100, 110)
            with self.assertRaises(ValueError):
                budget.reconcile_interval("event-1", "run-1", 100, 112)
            budget.reconcile_interval("event-2", "run-2", 105, 117)
        self.assertEqual(budget.snapshot()["active"], 17)

    def test_durable_authorization_does_not_inherit_legacy_calendar_cutoff(self):
        with patch("codeos2.budget.time.time", return_value=100):
            budget.ledger(initialize=True, durable=True)
        with patch("codeos2.budget.time.time", return_value=100 + budget.SECONDS + 1):
            budget.reserve(1, request_id="after-pause")
        state = budget.snapshot()
        self.assertIsNone(state["expiry"])
        self.assertEqual(state["active"], 0)

    def test_admission_and_reservation_are_atomic_and_replay_safe(self):
        with patch("codeos2.budget.CAP", 380_000):
            budget.ledger(initialize=True, durable=True)
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: budget.reserve(380_000, request_id="same"), range(2)))
            self.assertEqual([spent for _, spent in results], [380_000, 380_000])
            self.assertEqual(budget.snapshot()["spend"], 380_000)
            with self.assertRaises(ValueError):
                budget.reserve(379_999, request_id="same")
            with self.assertRaises(TimeoutError):
                budget.reserve(1, request_id="other")
            budget.reconcile(380_000, 8_000, request_id="same")
            budget.reconcile(380_000, 8_000, request_id="same")
            with self.assertRaises(ValueError):
                budget.reconcile(380_000, 9_000, request_id="same")
            self.assertEqual(budget.snapshot()["spend"], 8_000)

    def test_exhausted_active_authorization_cannot_reserve_in_sqlite(self):
        with patch("codeos2.budget.time.time", return_value=100):
            budget.ledger(initialize=True, durable=True)
        with patch("codeos2.budget.time.time", return_value=100 + budget.SECONDS):
            budget.reconcile_interval("finished", "operation", 100, 100 + budget.SECONDS)
            with self.assertRaises(TimeoutError):
                budget.reserve(1, request_id="too-late")
        self.assertEqual(budget.snapshot()["spend"], 0)

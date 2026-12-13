from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from codeos2.budget import CAP, SECONDS, ledger, reconcile, reconcile_interval, reserve, snapshot
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal


class BudgetTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch(f"{JOURNAL}.DATABASE", Path(directory) / "events.sqlite3"))

    def test_resume_fails_closed_without_ledger(self):
        with self.assertRaises(ValueError):
            reserve(1)
        with self.assertRaises(ValueError):
            ledger()

    def test_restart_preserves_spend_and_deadline(self):
        with patch("codeos2.budget.time.time", return_value=100):
            self.assertEqual(ledger(initialize=True), (100, 0))
            self.assertEqual(reserve(120), (100, 120))
        with patch("codeos2.budget.time.time", return_value=100 + SECONDS):
            self.assertEqual(ledger(initialize=True), (100, 120))
            with self.assertRaises(TimeoutError):
                reserve(1)

    def test_concurrent_requests_cannot_overspend(self):
        ledger(initialize=True)

        def charge():
            try:
                reserve(CAP)
            except TimeoutError:
                return False
            return True

        with ThreadPoolExecutor(max_workers=4) as executor:
            outcomes = list(executor.map(lambda _: charge(), range(4)))
        self.assertEqual(outcomes.count(True), 1)
        self.assertEqual(ledger()[1], CAP)

    def test_completed_charge_releases_only_unused_reservation(self):
        ledger(initialize=True)
        reserve(380_000)
        reserve(380_000)
        self.assertEqual(reconcile(380_000, 20_000)[1], 400_000)
        self.assertEqual(ledger()[1], 400_000)

    def test_durable_explicit_expiry_blocks_reservation_without_debit(self):
        with patch("codeos2.budget.time.time", return_value=100):
            ledger(initialize=True, durable=True, expiry=120)
        with patch("codeos2.budget.time.time", return_value=121):
            with self.assertRaises(TimeoutError):
                reserve(1)
        self.assertEqual(ledger()[1], 0)

    def test_reopen_keeps_durable_authorization_without_expiry(self):
        with patch("codeos2.budget.time.time", return_value=100):
            ledger(initialize=True, durable=True)
        with patch("codeos2.budget.time.time", return_value=100 + SECONDS + 1):
            ledger(initialize=True)
            self.assertIsNone(snapshot()["expiry"])
            reserve(1)

    def test_terminal_observation_closes_open_interval(self):
        with patch("codeos2.budget.time.time", return_value=100):
            ledger(initialize=True, durable=True)
        reconcile_interval("obs-open", "operation", 100, None)
        with patch("codeos2.budget.time.time", return_value=130):
            self.assertEqual(reconcile_interval("obs-close", "operation", 100, 130)["active"], 30)
            self.assertEqual(reconcile_interval("obs-close", "operation", 100, 130)["active"], 30)
            with self.assertRaises(ValueError):
                reconcile_interval("obs-close", "operation", 100, 131)

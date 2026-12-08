from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from codeos2.budget import CAP, SECONDS, ledger, reserve


class BudgetTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch("codeos2.dashboard.DATABASE", Path(directory) / "events.sqlite3"))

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

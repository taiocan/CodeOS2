from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from codeos2 import budget
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal


class ApprovedBoundaryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch(f"{JOURNAL}.DATABASE", root/"events.sqlite3"))

    def test_durable_explicit_expiry_denies_atomic_reservation(self):
        with patch("codeos2.budget.time.time", return_value=100):
            budget.ledger(initialize=True, durable=True, expiry=110)
        with patch("codeos2.budget.time.time", return_value=111):
            with self.assertRaises(TimeoutError):
                budget.reserve(1, request_id="after-expiry")
        self.assertEqual(budget.snapshot()["spend"], 0)

    def test_trusted_termination_stops_unresolved_interval(self):
        with patch("codeos2.budget.time.time", return_value=100):
            budget.ledger(initialize=True, durable=True)
            budget.reconcile_interval("opening", "work", 100, None)
        with patch("codeos2.budget.time.time", return_value=108):
            self.assertEqual(budget.snapshot()["active"], 8)
            budget.reconcile_interval("terminal", "work", 100, 108)
        with patch("codeos2.budget.time.time", return_value=130):
            self.assertEqual(budget.snapshot()["active"], 8)

    def test_plain_reopen_does_not_add_expiry_to_durable_authorization(self):
        with patch("codeos2.budget.time.time", return_value=100):
            budget.ledger(initialize=True, durable=True)
        with patch("codeos2.budget.time.time", return_value=150):
            budget.ledger(initialize=True)
        self.assertIsNone(budget.snapshot()["expiry"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

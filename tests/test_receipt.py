import unittest

from codeos2.accept import validate_receipt


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.contract = {"checks": ["stock", "idempotency", "journey"]}
        self.expected = {"candidate": "candidate", "baseline": "base", "mode": "product"}
        self.receipt = {**self.expected, "results": {
            f"approved/{case}": "pass" for case in self.contract["checks"]
        }}

    def test_complete_receipt(self):
        validate_receipt(self.contract, self.expected, self.receipt)

    def test_partial_and_failed_receipts(self):
        for result in ({}, {**self.receipt["results"], "approved/journey": "fail"}):
            with self.assertRaises(ValueError):
                validate_receipt(self.contract, self.expected, {**self.receipt, "results": result})

    def test_stale_identity(self):
        for field in ("candidate", "baseline"):
            with self.assertRaises(ValueError):
                validate_receipt(self.contract, self.expected, {**self.receipt, field: "another"})

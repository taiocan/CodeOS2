"""Run from product with python3 -m unittest discover -s tests."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from server import ReservationStore, _init_db


class BookingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "reservations.sqlite3"
        self.restart()
        self.customer = self.store.save_customer(None, "Alex", "alex@example.org")
        self.other = self.store.save_customer(None, "Alex", "")
        self.room = self.store.add_resource("Room", 5)
        self.day = "2032-02-29"

    def restart(self):
        _init_db(self.path)
        self.store = ReservationStore(self.path)

    def test_customer_validation_and_replay(self):
        def book(customer):
            return self.store.reserve("first", 3, self.room, day=self.day, customer_id=customer)

        initial = self.store.export()
        with self.assertRaisesRegex(ValueError, "unknown customer"):
            book("missing")
        self.assertEqual(self.store.export(), initial)
        status, identifier = book(self.customer)
        self.assertEqual(status, 201)
        self.store.extend(identifier, "top up", 2)
        self.store.transfer(identifier, "first", "second")
        self.restart()
        before = self.store.export()
        self.assertEqual(book(self.customer), (200, identifier))
        self.assertEqual(self.store.reserve("second", 3), (200, identifier))
        with self.assertRaisesRegex(ValueError, "customer mismatch"):
            book(self.other)
        self.assertEqual(self.store.export(), before)
        self.store.save_customer(self.customer, "Alex Smith", "")
        self.assertEqual(self.store.export()["bookings"], before["bookings"])
        profile, active = self.store.customer_detail(self.customer)
        self.assertEqual(profile["name"], "Alex Smith")
        self.assertEqual([(b["id"], b["key"], b["quantity"]) for b in active], [(identifier, "second", 5)])
        self.assertEqual(self.store.customer_detail(self.other)[1], [])
        self.store.cancel(identifier)
        self.assertEqual(self.store.customer_detail(self.customer)[1], [])
        self.assertEqual(self.store.export()["bookings"][0]["customer_id"], self.customer)

    def test_independent_pools(self):
        def usage(day):
            resources, _ = self.store.catalog_overview(day, None)
            return {r["name"]: r["capacity"] - r["available"] for r in resources}

        second = self.store.add_resource("Equipment", 9)
        self.store.reserve("other", 2, second, day=self.day)
        self.store.reserve("undated", 5, self.room)
        self.store.reserve("default", 1, customer_id=self.customer)
        _, identifier = self.store.reserve("held", 3, self.room, day=self.day)
        self.store.reserve("also held", 1, self.room, day=self.day, customer_id=self.other)
        self.assertEqual(usage(self.day), {"Room": 4, "Equipment": 2})
        self.assertEqual(usage("2032-03-01"), {"Room": 0, "Equipment": 0})
        self.store.release(identifier, "release", 2)
        self.assertEqual(usage(self.day)["Room"], 2)
        self.store.extend(identifier, "extend", 3)
        self.assertEqual(usage(self.day)["Room"], 5)
        self.store.cancel(identifier)
        self.assertEqual(usage(self.day), {"Room": 1, "Equipment": 2})
        self.assertEqual(usage(None), {"Room": 5, "Equipment": 0})
        self.assertEqual(self.store.get_stock(), 4)

    def test_receipts_survive_moves_cancellation_and_restart(self):
        operations = []
        key = ' + "café"\0 '
        special = "\ud800"
        big = 10**40
        _, identifier = self.store.reserve(key, 3)

        def record(operation, target, request, result):
            status, response = result
            self.assertEqual(status, 200)
            operations.append(dict(operation=operation, booking_id=target, request=request, response=response))

        record("restock", None, dict(key=special, quantity=big), self.store.restock(special, big))
        record("withdraw", None, dict(key=special, quantity=1), self.store.withdraw(special, 1))
        record("release", identifier, dict(key="part", quantity=1), self.store.release(identifier, "part", 1))
        record("transfer", identifier, dict(from_key=key, to_key="B"), self.store.transfer(identifier, key, "B"))
        record("extend", identifier, dict(key=special, quantity=big), self.store.extend(identifier, special, big))
        record("transfer", identifier, dict(from_key="B", to_key="C"), self.store.transfer(identifier, "B", "C"))
        record("cancel", identifier, None, self.store.cancel(identifier))
        self.restart()
        data = json.loads(json.dumps(self.store.export()))
        self.assertCountEqual(data["receipts"], operations + [
            dict(operation="create", booking_id=identifier, request=dict(key=key, quantity=3),
                 response=dict(id=identifier))
        ])
        self.assertEqual(data["bookings"][0]["history"], self.store.get_history(identifier)[1])
        self.assertCountEqual([b["key"] for b in data["bindings"]], [key, "B", "C"])
        self.assertEqual(data["stock"], 5 + big - 1)

    def test_pre_history_receipts_have_original_key_and_no_invented_events(self):
        _, identifier = self.store.reserve("original", 2)
        _, receipt = self.store.release(identifier, "prior", 1)
        # Reproduce the legacy representation from before transfer and history support.
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("UPDATE releases SET response_key = NULL")
            conn.execute("DELETE FROM reservation_history")
        self.restart()
        self.store.transfer(identifier, "original", "new")
        data = self.store.export()
        self.assertEqual([r["response"] for r in data["receipts"] if r["operation"] == "release"], [receipt])
        self.assertEqual(data["bookings"][0]["history"], [dict(operation="transfer", key="new", quantity=1)])

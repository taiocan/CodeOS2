"""Durable, pessimistic request admission for a single pilot."""
from contextlib import closing
import time

from .dashboard import connect

CAP = 25_000_000
SECONDS = 7200


def ledger(*, initialize=False, maximum=None):
    if maximum is not None and (type(maximum) is not int or maximum <= 0):
        raise ValueError("A positive worst-case request cost is required")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY CHECK(id=1), started REAL, spend INTEGER)")
        if initialize:
            db.execute("INSERT OR IGNORE INTO budget VALUES (1, ?, 0)", (time.time(),))
        row = db.execute("SELECT started, spend FROM budget WHERE id=1").fetchone()
        if row is None:
            raise ValueError("Pilot budget ledger is missing")
        started, spent = row
        if maximum is not None:
            if time.time() >= started + SECONDS:
                raise TimeoutError("Pilot execution budget exhausted")
            if spent + maximum > CAP:
                raise TimeoutError("Pilot model budget exhausted")
            spent += maximum
            db.execute("UPDATE budget SET spend = ? WHERE id=1", (spent,))
        return started, spent


def reserve(maximum):
    return ledger(maximum=maximum)


def reconcile(maximum, actual):
    """Release unused reservation after receiving trustworthy final usage."""
    if type(actual) is not int or not 0 <= actual <= maximum:
        raise ValueError("Final charge exceeds reservation")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT started, spend FROM budget WHERE id=1").fetchone()
        if row is None or row[1] < maximum:
            raise ValueError("Cannot reconcile a missing reservation")
        started, spent = row
        spent -= maximum - actual
        db.execute("UPDATE budget SET spend = ? WHERE id=1", (spent,))
        return started, spent

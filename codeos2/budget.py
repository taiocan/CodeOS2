"""Durable, pessimistic request admission for a single pilot."""
from contextlib import closing
import sqlite3
import time

from .dashboard import DATABASE, connect

CAP = 25_000_000  # millionths of a dollar
SECONDS = 7200


def reserve(maximum):
    if type(maximum) is not int or maximum <= 0:
        raise ValueError("A positive worst-case request cost is required")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY CHECK(id=1), started REAL, spend INTEGER)")
        db.execute("INSERT OR IGNORE INTO budget VALUES (1, ?, 0)", (time.time(),))
        started, spent = db.execute("SELECT started, spend FROM budget WHERE id=1").fetchone()
        if time.time() >= started + SECONDS:
            raise TimeoutError("Pilot execution budget exhausted")
        if spent + maximum > CAP:
            raise TimeoutError("Pilot model budget exhausted")
        db.execute("UPDATE budget SET spend = spend + ? WHERE id=1", (maximum,))
        return started, spent + maximum


def settle(maximum, actual):
    if type(actual) is not int or not 0 <= actual <= maximum:
        raise ValueError("Usage is outside the reserved bound")
    with closing(sqlite3.connect(DATABASE)) as db, db:
        db.execute("UPDATE budget SET spend = spend - ? WHERE id=1", (maximum - actual,))

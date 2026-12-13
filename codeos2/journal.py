"""The authoritative engineering journal."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time

DATABASE = Path(".codeos2/events.sqlite3")


def connect():
    DATABASE.parent.mkdir(mode=0o700, exist_ok=True)
    db = sqlite3.connect(DATABASE)
    db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, ts REAL, layer TEXT, body TEXT)")
    return db


def record(layer, **payload):
    with closing(connect()) as db, db:
        db.execute("INSERT INTO events VALUES (NULL, ?, ?, ?)", (time.time(), layer, json.dumps(payload)))

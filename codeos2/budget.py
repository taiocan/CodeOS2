"""Durable, pessimistic request admission for a single pilot."""
from contextlib import closing
import os
import time

from .dashboard import connect

CAP = int(os.environ.get("CODEOS2_BUDGET_CAP", "25000000"))
SECONDS = int(os.environ.get("CODEOS2_ACTIVE_SECONDS", "7200"))
if not 1 <= CAP <= 25_000_000 or not 1 <= SECONDS <= 7200:
    raise ValueError("Pilot allowances must be positive and cannot exceed the defaults")


def _valid_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _ensure_schema(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS budget ("
        "id INTEGER PRIMARY KEY CHECK(id=1), "
        "started REAL, spend INTEGER, expiry REAL, durable INTEGER NOT NULL DEFAULT 0"
        ")"
    )
    columns = {row[1] for row in db.execute("PRAGMA table_info(budget)")}
    if "expiry" not in columns:
        db.execute("ALTER TABLE budget ADD COLUMN expiry REAL")
    if "durable" not in columns:
        db.execute("ALTER TABLE budget ADD COLUMN durable INTEGER NOT NULL DEFAULT 0")
    db.execute(
        "CREATE TABLE IF NOT EXISTS reservations ("
        "request_id TEXT PRIMARY KEY, "
        "maximum INTEGER NOT NULL, "
        "actual INTEGER"
        ")"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS intervals ("
        "observation_id TEXT PRIMARY KEY, "
        "operation_id TEXT NOT NULL, "
        "started_at REAL NOT NULL, "
        "ended_at REAL"
        ")"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS interval_terminations ("
        "observation_id TEXT PRIMARY KEY, "
        "operation_id TEXT NOT NULL, "
        "started_at REAL NOT NULL, "
        "ended_at REAL NOT NULL"
        ")"
    )


def _ledger_row(db):
    return db.execute("SELECT started, spend, expiry, durable FROM budget WHERE id=1").fetchone()


def _effective_expiry(started, expiry, durable):
    if expiry is not None:
        return expiry
    if durable:
        return None
    return started + SECONDS


def _check_expiry(started, expiry, durable):
    effective = _effective_expiry(started, expiry, durable)
    if effective is not None and time.time() >= effective:
        raise TimeoutError("Pilot execution budget exhausted")
    return effective


def _active_seconds(db, now=None):
    if now is None:
        now = time.time()
    rows = db.execute(
        "SELECT started_at, ended_at FROM intervals ORDER BY started_at, ended_at"
    ).fetchall()
    ranges = []
    for started_at, ended_at in rows:
        if not _valid_number(started_at):
            continue
        end = now if ended_at is None else ended_at
        if not _valid_number(end) or end < started_at:
            raise ValueError("Invalid activity interval")
        ranges.append((float(started_at), float(end)))
    if not ranges:
        return 0
    ranges.sort()
    active = 0.0
    start, end = ranges[0]
    for next_start, next_end in ranges[1:]:
        if next_start > end:
            active += end - start
            start, end = next_start, next_end
        else:
            end = max(end, next_end)
    active += end - start
    return active


def _snapshot_from_db(db):
    row = _ledger_row(db)
    if row is None:
        raise ValueError("Pilot budget ledger is missing")
    started, spent, expiry, durable = row
    return {
        "started": started,
        "active": _active_seconds(db),
        "spend": spent,
        "expiry": _effective_expiry(started, expiry, durable),
    }


def snapshot():
    with closing(connect()) as db:
        _ensure_schema(db)
        return _snapshot_from_db(db)


def ledger(*, initialize=False, durable=False, expiry=None, maximum=None):
    if maximum is not None and (type(maximum) is not int or maximum <= 0):
        raise ValueError("A positive worst-case request cost is required")
    if expiry is not None and not _valid_number(expiry):
        raise ValueError("A numeric expiry is required")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _ensure_schema(db)
        if initialize:
            row = _ledger_row(db)
            if row is None:
                started = time.time()
                chosen_expiry = expiry if expiry is not None else (None if durable else started + SECONDS)
                db.execute(
                    "INSERT INTO budget (id, started, spend, expiry, durable) VALUES (1, ?, 0, ?, ?)",
                    (started, chosen_expiry, 1 if durable else 0),
                )
        row = _ledger_row(db)
        if row is None:
            raise ValueError("Pilot budget ledger is missing")
        started, spent, expiry_value, durable_value = row
        if maximum is not None:
            _check_expiry(started, expiry_value, durable_value)
            if _active_seconds(db) >= SECONDS:
                raise TimeoutError("Pilot execution budget exhausted")
            if spent + maximum > CAP:
                raise TimeoutError("Pilot model budget exhausted")
            spent += maximum
            db.execute("UPDATE budget SET spend = ? WHERE id=1", (spent,))
        return started, spent


def _request_id(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("A string request identity is required")
    return value


def _record_reservation(db, request_id):
    return db.execute(
        "SELECT maximum, actual FROM reservations WHERE request_id=?", (request_id,)
    ).fetchone()


def reserve(maximum, request_id=None):
    if type(maximum) is not int or maximum <= 0:
        raise ValueError("A positive worst-case request cost is required")
    request_id = _request_id(request_id)
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _ensure_schema(db)
        row = _ledger_row(db)
        if row is None:
            raise ValueError("Pilot budget ledger is missing")
        started, spent, expiry, durable = row
        effective_expiry = _effective_expiry(started, expiry, durable)
        if request_id is not None:
            existing = _record_reservation(db, request_id)
            if existing is not None:
                recorded_maximum, actual = existing
                if recorded_maximum != maximum:
                    raise ValueError("Conflicting reservation replay")
                return started, spent
        if effective_expiry is not None and time.time() >= effective_expiry:
            raise TimeoutError("Pilot execution budget exhausted")
        if _active_seconds(db) >= SECONDS:
            raise TimeoutError("Pilot execution budget exhausted")
        if spent + maximum > CAP:
            raise TimeoutError("Pilot model budget exhausted")
        spent += maximum
        db.execute("UPDATE budget SET spend = ? WHERE id=1", (spent,))
        if request_id is not None:
            db.execute(
                "INSERT INTO reservations (request_id, maximum, actual) VALUES (?, ?, NULL)",
                (request_id, maximum),
            )
        return started, spent


def reconcile(maximum, actual, request_id=None):
    """Release unused reservation after receiving trustworthy final usage."""
    if type(maximum) is not int or maximum <= 0:
        raise ValueError("A positive worst-case request cost is required")
    if type(actual) is not int or not 0 <= actual <= maximum:
        raise ValueError("Final charge exceeds reservation")
    request_id = _request_id(request_id)
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _ensure_schema(db)
        row = _ledger_row(db)
        if row is None:
            raise ValueError("Pilot budget ledger is missing")
        started, spent, _, _ = row
        if request_id is not None:
            existing = _record_reservation(db, request_id)
            if existing is None:
                raise ValueError("Cannot reconcile a missing reservation")
            recorded_maximum, recorded_actual = existing
            if recorded_maximum != maximum:
                raise ValueError("Conflicting reservation replay")
            if recorded_actual is not None:
                if recorded_actual != actual:
                    raise ValueError("Conflicting reservation replay")
                return started, spent
            spent -= maximum - actual
            db.execute("UPDATE budget SET spend = ? WHERE id=1", (spent,))
            db.execute("UPDATE reservations SET actual = ? WHERE request_id = ?", (actual, request_id))
            return started, spent
        if spent < maximum:
            raise ValueError("Cannot reconcile a missing reservation")
        spent -= maximum - actual
        db.execute("UPDATE budget SET spend = ? WHERE id=1", (spent,))
        return started, spent


def reconcile_interval(observation_id, operation_id, started_at, ended_at):
    if not isinstance(observation_id, str) or not observation_id:
        raise ValueError("A string observation identity is required")
    if not isinstance(operation_id, str) or not operation_id:
        raise ValueError("A string operation identity is required")
    if not _valid_number(started_at):
        raise ValueError("A numeric start time is required")
    if ended_at is not None and not _valid_number(ended_at):
        raise ValueError("A numeric end time is required")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _ensure_schema(db)
        replay = db.execute(
            "SELECT operation_id, started_at, ended_at FROM interval_terminations WHERE observation_id = ?",
            (observation_id,),
        ).fetchone()
        if replay is not None:
            recorded_operation, recorded_started, recorded_ended = replay
            if (recorded_operation != operation_id or recorded_started != started_at or
                    recorded_ended != ended_at):
                raise ValueError("Conflicting observation replay")
            return _snapshot_from_db(db)
        replay = db.execute(
            "SELECT operation_id, started_at, ended_at FROM intervals WHERE observation_id = ?",
            (observation_id,),
        ).fetchone()
        if replay is not None:
            recorded_operation, recorded_started, recorded_ended = replay
            if (recorded_operation != operation_id or recorded_started != started_at or
                    recorded_ended != ended_at):
                raise ValueError("Conflicting observation replay")
            return _snapshot_from_db(db)
        if ended_at is not None and ended_at < started_at:
            raise ValueError("Invalid activity interval")
        if ended_at is None:
            db.execute(
                "INSERT INTO intervals (observation_id, operation_id, started_at, ended_at) VALUES (?, ?, ?, ?)",
                (observation_id, operation_id, started_at, None),
            )
            return _snapshot_from_db(db)
        closed_conflict = db.execute(
            "SELECT ended_at FROM intervals WHERE operation_id = ? AND started_at = ? AND ended_at IS NOT NULL",
            (operation_id, started_at),
        ).fetchall()
        if any(row[0] != ended_at for row in closed_conflict):
            raise ValueError("Conflicting observation replay")
        open_row = db.execute(
            "SELECT observation_id FROM intervals WHERE operation_id = ? AND started_at = ? AND ended_at IS NULL",
            (operation_id, started_at),
        ).fetchone()
        if open_row is not None:
            db.execute("UPDATE intervals SET ended_at = ? WHERE observation_id = ?", (ended_at, open_row[0]))
        elif not closed_conflict:
            db.execute(
                "INSERT INTO intervals (observation_id, operation_id, started_at, ended_at) VALUES (?, ?, ?, ?)",
                (observation_id, operation_id, started_at, ended_at),
            )
        db.execute(
            "INSERT INTO interval_terminations (observation_id, operation_id, started_at, ended_at) VALUES (?, ?, ?, ?)",
            (observation_id, operation_id, started_at, ended_at),
        )
        return _snapshot_from_db(db)

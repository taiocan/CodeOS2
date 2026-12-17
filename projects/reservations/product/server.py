#!/usr/bin/env python3
"""Reservation service for synthetic inventory."""
from __future__ import annotations

import json
import sqlite3
import sys
import uuid
from contextlib import closing
from datetime import date
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import booking_web as web
from state_export import build_export

DB_PATH = Path("/data/reservations.sqlite3")
HOST = "127.0.0.1"
PORT = 8080
# The reservation contract starts the synthetic inventory at five units.
INITIAL_STOCK = 5


def _creation_key(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _booking_day(values: list[str]) -> str | None:
    if not values or values == [""]:
        return None
    value, = values
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError("expected YYYY-MM-DD")
    return value


def _query_day(query: str, *, default: str | None = None) -> str | None:
    values = parse_qs(query, keep_blank_values=True).get("date")
    return default if values is None else _booking_day(values)


def _stored_units(units: int) -> int | bytes:
    # Keep existing INTEGER rows readable. Store counts above SQLite's signed
    # 64-bit range as ASCII BLOBs to prevent numeric affinity rounding to REAL.
    # int() decodes either format; all arithmetic is done in Python.
    return units if units < 2**63 else str(units).encode("ascii")


def _create_reservations(conn: sqlite3.Connection, *, replacement: bool = False) -> None:
    table = "reservations_new" if replacement else "reservations"
    conn.execute(
        f"""
        CREATE TABLE {table} (
            reservation_key TEXT PRIMARY KEY,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            current_quantity INTEGER NOT NULL CHECK (current_quantity > 0),
            reservation_id TEXT NOT NULL,
            cancelled INTEGER NOT NULL DEFAULT 0 CHECK (cancelled IN (0, 1))
        )
        """
    )


def _init_db(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        # Replacing the legacy table must not affect release history referencing it.
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                remaining INTEGER NOT NULL CHECK (remaining >= 0)
            )
            """
        )
        # Keep the creation quantity immutable, and migrate the old balance once.
        columns = {row[1] for row in conn.execute("PRAGMA table_info(reservations)")}
        if not columns:
            _create_reservations(conn)
        elif "current_quantity" not in columns:
            _create_reservations(conn, replacement=True)
            released = "released_quantity" if "released_quantity" in columns else "0"
            cancelled = "cancelled" if "cancelled" in columns else "0"
            conn.execute(
                "INSERT INTO reservations_new "
                "(reservation_key, quantity, current_quantity, reservation_id, cancelled) "
                f"SELECT reservation_key, quantity, quantity - {released}, reservation_id, {cancelled} "
                "FROM reservations"
            )
            conn.execute("DROP TABLE reservations")
            conn.execute("ALTER TABLE reservations_new RENAME TO reservations")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS reservations_by_id ON reservations (reservation_id)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS resources (
                resource_id TEXT PRIMARY KEY NOT NULL,
                name TEXT NOT NULL,
                capacity INTEGER NOT NULL CHECK (capacity >= 0),
                remaining INTEGER NOT NULL CHECK (remaining >= 0)
            )
            """
        )
        # NULL means the existing default pool. Upgrading must not reset
        # inventory or rewrite any legacy booking or replay records.
        if "resource_id" not in columns:
            conn.execute(
                "ALTER TABLE reservations ADD COLUMN resource_id TEXT REFERENCES resources (resource_id)"
            )
        if "booking_day" not in columns:
            # Existing bookings and balances stay in their undated pools.
            conn.execute(
                "ALTER TABLE reservations ADD COLUMN booking_day TEXT "
                "CHECK (booking_day IS NULL OR resource_id IS NOT NULL)"
            )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS customers (
                customer_id TEXT PRIMARY KEY NOT NULL,
                name TEXT NOT NULL,
                contact TEXT NOT NULL
            )
            """
        )
        if "customer_id" not in columns:
            conn.execute(
                "ALTER TABLE reservations ADD COLUMN customer_id TEXT REFERENCES customers (customer_id)"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS active_by_customer ON reservations (customer_id) "
            "WHERE cancelled = 0 AND customer_id IS NOT NULL"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS active_by_day ON reservations (booking_day, resource_id) "
            "WHERE cancelled = 0 AND booking_day IS NOT NULL"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS active_by_resource ON reservations (resource_id) WHERE cancelled = 0"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS creation_bindings (
                key TEXT NOT NULL PRIMARY KEY,
                reservation_id TEXT NOT NULL REFERENCES reservations (reservation_id),
                from_key TEXT REFERENCES creation_bindings (key),
                transfer_quantity INTEGER CHECK (transfer_quantity > 0),
                CHECK ((from_key IS NULL) = (transfer_quantity IS NULL))
            )
            """
        )
        if "current_key" not in columns:
            # Before transfers existed, only the original creation key was bound.
            conn.execute("ALTER TABLE reservations ADD COLUMN current_key TEXT")
            conn.execute(
                "INSERT INTO creation_bindings (key, reservation_id) "
                "SELECT reservation_key, reservation_id FROM reservations"
            )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS releases (
                reservation_id TEXT NOT NULL REFERENCES reservations (reservation_id),
                release_key TEXT NOT NULL,
                released INTEGER NOT NULL CHECK (released > 0),
                remaining INTEGER NOT NULL CHECK (remaining > 0),
                PRIMARY KEY (reservation_id, release_key)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS extensions (
                reservation_id TEXT NOT NULL REFERENCES reservations (reservation_id),
                extension_key TEXT NOT NULL,
                added INTEGER NOT NULL CHECK (added > 0),
                resulting_quantity INTEGER NOT NULL CHECK (resulting_quantity > 0),
                PRIMARY KEY (reservation_id, extension_key)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS restocks (
                restock_key BLOB NOT NULL PRIMARY KEY,
                added INTEGER NOT NULL CHECK (added > 0),
                remaining INTEGER NOT NULL CHECK (remaining > 0)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS withdrawals (
                withdrawal_key BLOB NOT NULL PRIMARY KEY,
                withdrawn INTEGER NOT NULL CHECK (withdrawn > 0),
                remaining INTEGER NOT NULL CHECK (remaining >= 0)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS reservation_history (
                sequence INTEGER PRIMARY KEY,
                reservation_id TEXT NOT NULL REFERENCES reservations (reservation_id),
                operation TEXT NOT NULL CHECK (
                    operation IN ('create', 'release', 'extend', 'transfer', 'cancel')
                ),
                key TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity > 0)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS history_by_reservation "
            "ON reservation_history (reservation_id, sequence)"
        )
        for table in ("releases", "extensions"):
            history_columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if "response_key" not in history_columns:
                # A NULL response_key denotes a legacy receipt with the original key.
                conn.execute(f"ALTER TABLE {table} ADD COLUMN response_key TEXT")
        conn.execute(
            "INSERT OR IGNORE INTO inventory (id, remaining) VALUES (1, ?)",
            (INITIAL_STOCK,),
        )


class ReservationStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @staticmethod
    def _dated_usage(
        conn: sqlite3.Connection, day: str, resource_id: str | None = None
    ) -> dict[str, int]:
        query = (
            "SELECT resource_id, current_quantity FROM reservations "
            "WHERE cancelled = 0 AND booking_day = ?"
        )
        params = (day,)
        if resource_id is not None:
            query += " AND resource_id = ?"
            params += (resource_id,)
        held: dict[str, int] = {}
        for identifier, quantity in conn.execute(query, params):
            # Counts may exceed SQLite's integer range; sum them exactly in Python.
            held[identifier] = held.get(identifier, 0) + int(quantity)
        return held

    @classmethod
    def _stock(
        cls, conn: sqlite3.Connection, resource_id: str | None = None, day: str | None = None
    ) -> int:
        if resource_id is None:
            row = conn.execute("SELECT remaining FROM inventory WHERE id = 1").fetchone()
        else:
            row = conn.execute(
                "SELECT capacity, remaining FROM resources WHERE resource_id = ?", (resource_id,)
            ).fetchone()
            if row is None:
                raise ValueError("unknown resource")
            if day is not None:
                return int(row["capacity"]) - cls._dated_usage(conn, day, resource_id).get(resource_id, 0)
        return int(row["remaining"])

    def get_stock(self) -> int:
        with self._connect() as conn:
            return self._stock(conn)

    @staticmethod
    def _set_stock(conn: sqlite3.Connection, remaining: int, resource_id: str | None = None) -> None:
        units = _stored_units(remaining)
        if resource_id is None:
            conn.execute("UPDATE inventory SET remaining = ? WHERE id = 1", (units,))
        else:
            conn.execute("UPDATE resources SET remaining = ? WHERE resource_id = ?", (units, resource_id))

    def add_resource(self, name: str, capacity: int) -> str:
        resource_id = uuid.uuid4().hex
        units = _stored_units(capacity)
        with closing(self._connect()) as conn:
            # This autocommitted INSERT publishes both the resource and its stock.
            conn.execute(
                "INSERT INTO resources (resource_id, name, capacity, remaining) VALUES (?, ?, ?, ?)",
                (resource_id, name, units, units),
            )
        return resource_id

    def list_resources(self, day: str | None) -> list[dict[str, str | int]]:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN")
            held = self._dated_usage(conn, day) if day is not None else {}
            resources = []
            for row in conn.execute("SELECT resource_id, name, capacity, remaining FROM resources"):
                identifier, capacity = row["resource_id"], int(row["capacity"])
                available = int(row["remaining"]) if day is None else capacity - held.get(identifier, 0)
                resources.append({
                    "resource_id": identifier, "name": row["name"],
                    "capacity": capacity, "available": available,
                })
            return resources

    def resource_overview(
        self, resource_id: str, day: str | None
    ) -> tuple[str, int, list[dict[str, Any]], list[dict[str, str]]] | None:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN")
            row = conn.execute("SELECT name FROM resources WHERE resource_id = ?", (resource_id,)).fetchone()
            if row is None:
                return None
            bookings = self._active_rows(conn, resource_id, browser=True) if day is not None else []
            return row["name"], self._stock(conn, resource_id, day), bookings, self._customers(conn)

    def resource_bookings(self, resource_id: str) -> tuple[str, list[dict[str, Any]]] | None:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN")
            row = conn.execute("SELECT name FROM resources WHERE resource_id = ?", (resource_id,)).fetchone()
            if row is None:
                return None
            return row["name"], self._active_rows(conn, resource_id, browser=True)

    @staticmethod
    def _customers(conn: sqlite3.Connection) -> list[dict[str, str]]:
        return [dict(row) for row in conn.execute(
            "SELECT customer_id AS id, name, contact FROM customers ORDER BY name COLLATE NOCASE, customer_id"
        )]

    def list_customers(self) -> list[dict[str, str]]:
        with closing(self._connect()) as conn:
            return self._customers(conn)

    def add_customer(self, name: str, contact: str) -> str:
        customer_id = uuid.uuid4().hex
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT INTO customers (customer_id, name, contact) VALUES (?, ?, ?)",
                (customer_id, name, contact),
            )
        return customer_id

    def update_customer(self, customer_id: str, name: str, contact: str) -> bool:
        with closing(self._connect()) as conn:
            updated = conn.execute(
                "UPDATE customers SET name = ?, contact = ? WHERE customer_id = ?",
                (name, contact, customer_id),
            )
            return updated.rowcount == 1

    def customer_overview(self, customer_id: str) -> tuple[dict[str, str], list[dict[str, Any]]] | None:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN")
            customer = conn.execute(
                "SELECT customer_id AS id, name, contact FROM customers WHERE customer_id = ?", (customer_id,)
            ).fetchone()
            if customer is None:
                return None
            return dict(customer), self._active_rows(conn, browser=True, customer_id=customer_id)

    def export_state(self) -> dict[str, Any]:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN")
            return build_export(conn)

    def restock(self, key: str, quantity: int | Decimal) -> tuple[HTTPStatus, dict[str, str | int]]:
        # Compare exact decoded string values, including escaped surrogates.
        encoded_key = key.encode("utf-8", errors="surrogatepass")
        with self._connect() as conn:
            # Both the credit and its historical receipt commit before we reply.
            conn.execute("BEGIN IMMEDIATE")
            prior = conn.execute(
                "SELECT added, remaining FROM restocks WHERE restock_key = ?",
                (encoded_key,),
            ).fetchone()
            if prior is not None:
                added = int(prior["added"])
                if added != quantity:
                    return HTTPStatus.CONFLICT, {"error": "conflicting payload"}
                remaining = int(prior["remaining"])
            else:
                added = int(quantity)
                remaining = self._stock(conn) + added
                self._set_stock(conn, remaining)
                conn.execute(
                    "INSERT INTO restocks (restock_key, added, remaining) VALUES (?, ?, ?)",
                    (encoded_key, _stored_units(added), _stored_units(remaining)),
                )

            return HTTPStatus.OK, {"key": key, "added": added, "remaining": remaining}

    def withdraw(self, key: str, quantity: int | Decimal) -> tuple[HTTPStatus, dict[str, str | int]]:
        encoded_key = key.encode("utf-8", errors="surrogatepass")
        with closing(self._connect()) as conn, conn:
            # Serialize replay checks and commit the receipt with the stock debit.
            conn.execute("BEGIN IMMEDIATE")
            prior = conn.execute(
                "SELECT withdrawn, remaining FROM withdrawals WHERE withdrawal_key = ?",
                (encoded_key,),
            ).fetchone()
            if prior is not None:
                withdrawn = int(prior["withdrawn"])
                if withdrawn != quantity:
                    return HTTPStatus.CONFLICT, {"error": "conflicting payload"}
                remaining = int(prior["remaining"])
            else:
                stock = self._stock(conn)
                if quantity > stock:
                    return HTTPStatus.CONFLICT, {"error": "insufficient stock"}
                withdrawn = int(quantity)
                remaining = stock - withdrawn
                self._set_stock(conn, remaining)
                conn.execute(
                    "INSERT INTO withdrawals (withdrawal_key, withdrawn, remaining) VALUES (?, ?, ?)",
                    (encoded_key, _stored_units(withdrawn), _stored_units(remaining)),
                )

            return HTTPStatus.OK, {"key": key, "withdrawn": withdrawn, "remaining": remaining}

    @staticmethod
    def _lookup(
        conn: sqlite3.Connection, selector: str, *, by_key: bool = False
    ) -> dict[str, Any] | None:
        source = "reservations AS r"
        match = "r.reservation_id"
        if by_key:
            source += " JOIN creation_bindings AS b ON b.reservation_id = r.reservation_id"
            match = "b.key"
        row = conn.execute(
            "SELECT r.reservation_id AS id, COALESCE(r.current_key, r.reservation_key) AS key, "
            "r.reservation_key AS original_key, r.current_quantity AS quantity, r.cancelled, "
            "r.resource_id, r.booking_day, r.customer_id "
            f"FROM {source} WHERE {match} = ?",
            (selector,),
        ).fetchone()
        if row is None:
            return None
        return dict(row, quantity=int(row["quantity"]))

    def get_reservation(
        self, selector: str, *, by_key: bool = False
    ) -> tuple[HTTPStatus, dict[str, str | int]]:
        with self._connect() as conn:
            row = self._lookup(conn, selector, by_key=by_key)
            if row is None:
                return HTTPStatus.NOT_FOUND, {"error": "not found"}
            if row["cancelled"]:
                return HTTPStatus.GONE, {"error": "cancelled"}
            return HTTPStatus.OK, {"id": row["id"], "key": row["key"], "quantity": row["quantity"]}

    @staticmethod
    def _active_rows(
        conn: sqlite3.Connection,
        resource_id: str | None = None,
        *,
        browser: bool = False,
        customer_id: str | None = None,
    ) -> list[dict[str, Any]]:
        # Read reservation rows directly: historical aliases are not extra bookings.
        query = (
            "SELECT reservation_id AS id, COALESCE(current_key, reservation_key) AS key, "
            "current_quantity AS quantity"
        )
        if browser:
            query += ", r.booking_day, resources.name AS resource_name"
        query += " FROM reservations AS r"
        if browser:
            query += " LEFT JOIN resources ON resources.resource_id = r.resource_id"
        query += " WHERE r.cancelled = 0"
        params = ()
        if resource_id is not None:
            query += " AND r.resource_id = ?"
            params += (resource_id,)
        if customer_id is not None:
            query += " AND r.customer_id = ?"
            params += (customer_id,)
        rows = conn.execute(query, params)
        return [dict(row, quantity=int(row["quantity"])) for row in rows]

    def list_reservations(self) -> list[dict[str, str | int]]:
        with closing(self._connect()) as conn:
            return self._active_rows(conn)

    def booking_overview(self) -> tuple[int, list[dict[str, Any]], list[dict[str, str]]]:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN")
            return self._stock(conn), self._active_rows(conn, browser=True), self._customers(conn)

    @staticmethod
    def _history(
        conn: sqlite3.Connection, reservation_id: str
    ) -> list[dict[str, str | int]] | None:
        # Distinguish an unknown id from a legacy booking without events.
        rows = conn.execute(
            "SELECT h.operation, h.key, h.quantity FROM reservations AS r "
            "LEFT JOIN reservation_history AS h ON h.reservation_id = r.reservation_id "
            "WHERE r.reservation_id = ? ORDER BY h.sequence",
            (reservation_id,),
        )
        first = rows.fetchone()
        if first is None:
            return None
        if first["operation"] is None:
            return []
        entries = [dict(first, quantity=int(first["quantity"]))]
        entries.extend(dict(row, quantity=int(row["quantity"])) for row in rows)
        return entries

    def get_history(
        self, reservation_id: str
    ) -> tuple[HTTPStatus, list[dict[str, str | int]] | dict[str, str]]:
        with closing(self._connect()) as conn:
            entries = self._history(conn, reservation_id)
            if entries is None:
                return HTTPStatus.NOT_FOUND, {"error": "not found"}
            return HTTPStatus.OK, entries

    def booking_detail(self, reservation_id: str) -> tuple[dict[str, Any], list[dict[str, str | int]]] | None:
        with closing(self._connect()) as conn, conn:
            # Both the live facts and their history must come from one snapshot.
            conn.execute("BEGIN")
            row = self._lookup(conn, reservation_id)
            if row is None:
                return None
            if row["resource_id"] is not None:
                resource = conn.execute(
                    "SELECT name FROM resources WHERE resource_id = ?", (row["resource_id"],)
                ).fetchone()
                row["resource_name"] = resource["name"]
            if row["customer_id"] is not None:
                customer = conn.execute(
                    "SELECT name FROM customers WHERE customer_id = ?", (row["customer_id"],)
                ).fetchone()
                row["customer_name"] = customer["name"]
            return row, self._history(conn, reservation_id) or []

    @staticmethod
    def _record_history(
        conn: sqlite3.Connection, reservation_id: str, operation: str, key: str, quantity: int
    ) -> None:
        # Use the mutation's write transaction so the effect and event commit together.
        conn.execute(
            "INSERT INTO reservation_history (reservation_id, operation, key, quantity) VALUES (?, ?, ?, ?)",
            (reservation_id, operation, key, _stored_units(quantity)),
        )

    def transfer(
        self, reservation_id: str, from_key: str, to_key: str
    ) -> tuple[HTTPStatus, dict[str, str | int]]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._lookup(conn, reservation_id)
            if row is None:
                return HTTPStatus.NOT_FOUND, {"error": "not found"}
            if row["cancelled"]:
                return HTTPStatus.GONE, {"error": "cancelled"}

            # A binding is permanent, so the destination row also holds the
            # receipt for the one transfer that established it.
            binding = conn.execute(
                "SELECT reservation_id, from_key, transfer_quantity FROM creation_bindings WHERE key = ?",
                (to_key,),
            ).fetchone()
            if binding is not None:
                if binding["reservation_id"] != reservation_id or binding["from_key"] != from_key:
                    return HTTPStatus.CONFLICT, {"error": "destination already bound"}
                quantity = int(binding["transfer_quantity"])
            else:
                if row["key"] != from_key:
                    return HTTPStatus.CONFLICT, {"error": "source is not current"}
                quantity = row["quantity"]
                conn.execute(
                    "INSERT INTO creation_bindings (key, reservation_id, from_key, transfer_quantity) "
                    "VALUES (?, ?, ?, ?)",
                    (to_key, reservation_id, from_key, _stored_units(quantity)),
                )
                conn.execute(
                    "UPDATE reservations SET current_key = ? WHERE reservation_id = ?",
                    (to_key, reservation_id),
                )
                self._record_history(conn, reservation_id, "transfer", to_key, quantity)
            return HTTPStatus.OK, {"id": reservation_id, "key": to_key, "quantity": quantity}

    def cancel(self, reservation_id: str) -> tuple[HTTPStatus, dict[str, str | int]]:
        with self._connect() as conn:
            # Serialize the state check and stock release with other writes.
            conn.execute("BEGIN IMMEDIATE")
            row = self._lookup(conn, reservation_id)
            if row is None:
                return HTTPStatus.NOT_FOUND, {"error": "not found"}
            if not row["cancelled"]:
                conn.execute(
                    "UPDATE reservations SET cancelled = 1 WHERE reservation_id = ?",
                    (reservation_id,),
                )
                # Dated availability is derived from the active booking balances.
                if row["booking_day"] is None:
                    resource_id = row["resource_id"]
                    self._set_stock(conn, self._stock(conn, resource_id) + row["quantity"], resource_id)
                self._record_history(conn, reservation_id, "cancel", row["key"], row["quantity"])
            return HTTPStatus.OK, {
                "id": row["id"],
                "key": row["key"],
                "quantity": row["quantity"],
                "status": "cancelled",
            }

    def release(
        self, reservation_id: str, key: str, quantity: int
    ) -> tuple[HTTPStatus, dict[str, str | int]]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._lookup(conn, reservation_id)
            if row is None:
                return HTTPStatus.NOT_FOUND, {"error": "not found"}
            if row["cancelled"]:
                return HTTPStatus.GONE, {"error": "cancelled"}

            response_key = row["key"]
            prior = conn.execute(
                "SELECT released, remaining, response_key FROM releases "
                "WHERE reservation_id = ? AND release_key = ?",
                (reservation_id, key),
            ).fetchone()
            if prior is not None:
                if int(prior["released"]) != quantity:
                    return HTTPStatus.CONFLICT, {"error": "conflicting payload"}
                # Replay the balance at the time of this release, not today's balance.
                remaining = int(prior["remaining"])
                response_key = prior["response_key"] or row["original_key"]
            else:
                if quantity >= row["quantity"]:
                    return HTTPStatus.CONFLICT, {"error": "release must leave a positive quantity"}
                remaining = row["quantity"] - quantity
                conn.execute(
                    "UPDATE reservations SET current_quantity = ? WHERE reservation_id = ?",
                    (_stored_units(remaining), reservation_id),
                )
                # Dated availability is derived from the active booking balances.
                if row["booking_day"] is None:
                    resource_id = row["resource_id"]
                    self._set_stock(conn, self._stock(conn, resource_id) + quantity, resource_id)
                conn.execute(
                    "INSERT INTO releases (reservation_id, release_key, released, remaining, response_key) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (reservation_id, key, _stored_units(quantity), _stored_units(remaining), response_key),
                )
                self._record_history(conn, reservation_id, "release", response_key, remaining)

            return HTTPStatus.OK, {
                "id": row["id"],
                "key": response_key,
                "quantity": remaining,
                "released": quantity,
            }

    def extend(
        self, reservation_id: str, key: str, quantity: int | Decimal
    ) -> tuple[HTTPStatus, dict[str, str | int]]:
        # Preserve existing TEXT keys, using a BLOB for strings with lone surrogates.
        stored_key = key if _creation_key(key) else key.encode("utf-8", errors="surrogatepass")
        with self._connect() as conn:
            # Lock before checking the balance, stock, or replay key; commit all changes together.
            conn.execute("BEGIN IMMEDIATE")
            row = self._lookup(conn, reservation_id)
            if row is None:
                return HTTPStatus.NOT_FOUND, {"error": "not found"}
            if row["cancelled"]:
                return HTTPStatus.GONE, {"error": "cancelled"}

            response_key = row["key"]
            prior = conn.execute(
                "SELECT added, resulting_quantity, response_key FROM extensions "
                "WHERE reservation_id = ? AND extension_key = ?",
                (reservation_id, stored_key),
            ).fetchone()
            if prior is not None:
                added = int(prior["added"])
                if added != quantity:
                    return HTTPStatus.CONFLICT, {"error": "conflicting payload"}
                resulting_quantity = int(prior["resulting_quantity"])
                response_key = prior["response_key"] or row["original_key"]
            else:
                resource_id, day = row["resource_id"], row["booking_day"]
                stock = self._stock(conn, resource_id, day)
                if quantity > stock:
                    return HTTPStatus.CONFLICT, {"error": "insufficient stock"}
                added = int(quantity)
                resulting_quantity = row["quantity"] + added
                if day is None:
                    self._set_stock(conn, stock - added, resource_id)
                conn.execute(
                    "UPDATE reservations SET current_quantity = ? WHERE reservation_id = ?",
                    (_stored_units(resulting_quantity), reservation_id),
                )
                conn.execute(
                    "INSERT INTO extensions (reservation_id, extension_key, added, resulting_quantity, response_key) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (reservation_id, stored_key, _stored_units(added), _stored_units(resulting_quantity), response_key),
                )
                self._record_history(conn, reservation_id, "extend", response_key, resulting_quantity)

            return HTTPStatus.OK, {
                "id": row["id"],
                "key": response_key,
                "quantity": resulting_quantity,
                "added": added,
            }

    def reserve(
        self,
        key: str,
        quantity: int,
        resource_id: str | None = None,
        *,
        day: str | None = None,
        customer_id: str | None = None,
    ) -> tuple[HTTPStatus, str]:
        if resource_id is None and day is not None:
            raise ValueError("default inventory is undated")
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT r.reservation_id, r.quantity, r.cancelled, r.resource_id, r.booking_day, r.customer_id "
                "FROM creation_bindings AS b JOIN reservations AS r ON r.reservation_id = b.reservation_id "
                "WHERE b.key = ?",
                (key,),
            ).fetchone()
            if existing is not None and existing["cancelled"]:
                raise ValueError("cancelled")
            if customer_id is not None and conn.execute(
                "SELECT 1 FROM customers WHERE customer_id = ?", (customer_id,)
            ).fetchone() is None:
                raise ValueError("unknown customer")
            if existing is not None:
                # Legacy requests omit the target and can replay any binding.
                target_matches = resource_id is None or (
                    (existing["resource_id"], existing["booking_day"]) == (resource_id, day)
                )
                if target_matches and int(existing["quantity"]) == quantity:
                    if customer_id is not None and customer_id != existing["customer_id"]:
                        raise ValueError("customer mismatch")
                    return HTTPStatus.OK, str(existing["reservation_id"])
                raise ValueError("conflicting payload")

            stock = self._stock(conn, resource_id, day)
            if quantity > stock:
                raise ValueError("insufficient stock")

            reservation_id = uuid.uuid4().hex
            if day is None:
                self._set_stock(conn, stock - quantity, resource_id)
            stored = _stored_units(quantity)
            conn.execute(
                "INSERT INTO reservations "
                "(reservation_key, quantity, current_quantity, reservation_id, resource_id, booking_day, customer_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, stored, stored, reservation_id, resource_id, day, customer_id),
            )
            conn.execute(
                "INSERT INTO creation_bindings (key, reservation_id) VALUES (?, ?)",
                (key, reservation_id),
            )
            self._record_history(conn, reservation_id, "create", key, quantity)
            return HTTPStatus.CREATED, reservation_id


STORE: ReservationStore | None = None


def store() -> ReservationStore:
    global STORE
    if STORE is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        _init_db(DB_PATH)
        STORE = ReservationStore(DB_PATH)
    return STORE


class Handler(BaseHTTPRequestHandler):
    server_version = "reservations/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        return

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any] | list[dict[str, Any]]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status: HTTPStatus, page: str) -> None:
        body = page.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _download_export(self) -> None:
        # ASCII escaping preserves exact keys, including escaped lone surrogates.
        body = (json.dumps(store().export_state(), indent=2, ensure_ascii=True) + "\n").encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="inventory-bookings.json"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _see_other(self, location: str) -> None:
        # The mutation has finished; the browser's result and refresh use GET.
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _read_booking_fields(self) -> dict[str, list[str]]:
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            raise ValueError
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            raise ValueError
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError
        return parse_qs(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                        encoding="utf-8", errors="strict")

    def _read_booking_form(self, *names: str) -> tuple[str, ...]:
        fields = self._read_booking_fields()
        values = []
        for name in names:
            value, = fields.get(name, [])
            values.append(value)
        return tuple(values)

    @staticmethod
    def _form_quantity(value: str, *, allow_zero: bool = False) -> int:
        if not value.isascii() or not value.isdecimal():
            raise ValueError
        quantity = int(value)
        if quantity == 0 and not allow_zero:
            raise ValueError
        return quantity

    def _create_booking(self, resource_id: str | None = None, *, query: str) -> None:
        target = "/" if resource_id is None else web.resource_url(resource_id)
        selected_day = None

        def refuse(code: str) -> None:
            params = {"error": code}
            if selected_day is not None:
                params["date"] = selected_day
            self._see_other(target + "?" + urlencode(params))

        try:
            selected_day = _query_day(query)
            if resource_id is None and selected_day is not None:
                selected_day = None
                raise ValueError
        except ValueError:
            refuse("date")
            return
        try:
            fields = self._read_booking_fields()
            key, = fields.get("key", [])
            submitted_quantity, = fields.get("quantity", [])
            customer_id, = fields.get("customer_id", [""])
        except (ValueError, OverflowError):
            refuse("form")
            return
        try:
            # The action carries the viewed day for recovery; an edited field
            # is the booking target, including when explicitly cleared.
            day = _booking_day(fields["date"]) if "date" in fields else selected_day
            if resource_id is None and day is not None:
                raise ValueError
        except ValueError:
            refuse("date")
            return
        selected_day = day
        if not _creation_key(key):
            refuse("key")
            return
        try:
            quantity = self._form_quantity(submitted_quantity)
        except ValueError:
            refuse("quantity")
            return

        try:
            status, reservation_id = store().reserve(
                key, quantity, resource_id, day=day, customer_id=customer_id or None
            )
        except ValueError as error:
            code = web.creation_refusal(str(error))
            if code in {"customer", "customer-mismatch"}:
                # Keep the draft in the response so the operator can correct the
                # selection without retyping the key or putting it in the URL.
                draft = {"key": key, "quantity": submitted_quantity, "customer_id": customer_id}
                query = urlencode({"error": code})
                if resource_id is None:
                    page = web.overview(*store().booking_overview(), query=query, draft=draft)
                else:
                    snapshot = store().resource_overview(resource_id, day)
                    if snapshot is None:
                        self._send_html(HTTPStatus.NOT_FOUND, web.resource_not_found())
                        return
                    page = web.resource_detail(resource_id, *snapshot, day=day, query=query, draft=draft)
                self._send_html(HTTPStatus.CONFLICT, page)
            else:
                refuse(code)
            return
        result = "created" if status == HTTPStatus.CREATED else "replayed"
        self._see_other(web.booking_url(reservation_id) + "?result=" + result)

    def _add_resource(self) -> None:
        try:
            name, submitted_capacity = self._read_booking_form("name", "capacity")
        except (ValueError, OverflowError):
            self._see_other(web.CATALOG + "?error=form")
            return
        if not name.strip():
            self._see_other(web.CATALOG + "?error=name")
            return
        try:
            capacity = self._form_quantity(submitted_capacity, allow_zero=True)
        except ValueError:
            self._see_other(web.CATALOG + "?error=capacity")
            return
        resource_id = store().add_resource(name, capacity)
        self._see_other(web.resource_url(resource_id) + "?result=added")

    def _save_customer(self, customer_id: str | None) -> None:
        name, contact = "", ""
        try:
            fields = self._read_booking_fields()
            name, = fields.get("name", [])
            contact, = fields.get("contact", [""])
        except (ValueError, OverflowError):
            error = "Submit a name and optional contact details using the form."
        else:
            error = None if name.strip() else "Enter a customer name."

        if error is not None:
            draft = {"name": name, "contact": contact}
            if customer_id is None:
                page = web.customers(store().list_customers(), draft=draft, error=error)
            elif (snapshot := store().customer_overview(customer_id)) is not None:
                page = web.customer_detail(*snapshot, query="", draft=draft, error=error)
            else:
                self._send_html(HTTPStatus.NOT_FOUND, web.customer_not_found())
                return
            self._send_html(HTTPStatus.BAD_REQUEST, page)
            return

        if customer_id is None:
            customer_id = store().add_customer(name, contact)
            result = "added"
        elif store().update_customer(customer_id, name, contact):
            result = "updated"
        else:
            self._send_html(HTTPStatus.NOT_FOUND, web.customer_not_found())
            return
        self._see_other(web.customer_url(customer_id) + "?result=" + result)

    def _manage_booking_or_stock(self, action: str, identifier: str | None = None) -> None:
        target = web.OPERATOR if identifier is None else web.booking_url(identifier)
        status, reply = self._apply_management_form(action, identifier)
        self._see_other(target + web.management_result(status, action, reply))

    def _apply_management_form(
        self, action: str, identifier: str | None
    ) -> tuple[HTTPStatus, dict[str, str | int]]:
        # Validate the native submission before calling the same transactional
        # operations as the JSON API. Never reconstruct a transfer's source here.
        names = ("source", "to_key") if action == "transfer" else ("key", "quantity")
        try:
            key, value = self._read_booking_form(*names)
        except (ValueError, OverflowError):
            return HTTPStatus.BAD_REQUEST, {"error": "invalid form"}

        if identifier is not None and action == "transfer":
            try:
                source = web.decode_source(key)
            except ValueError:
                return HTTPStatus.BAD_REQUEST, {"error": "invalid key"}
            if not (_creation_key(source) and _creation_key(value)):
                return HTTPStatus.BAD_REQUEST, {"error": "invalid key"}
            return store().transfer(identifier, source, value)

        if not _creation_key(key):
            return HTTPStatus.BAD_REQUEST, {"error": "invalid key"}
        try:
            quantity = self._form_quantity(value)
        except ValueError:
            return HTTPStatus.BAD_REQUEST, {"error": "invalid quantity"}
        shared = store()
        if identifier is None:
            stock_operation = {"restock": shared.restock, "withdraw": shared.withdraw}[action]
            return stock_operation(key, quantity)
        booking_operation = {"release": shared.release, "extend": shared.extend}[action]
        return booking_operation(identifier, key, quantity)

    @staticmethod
    def _reject_non_json_number(token: str) -> None:
        raise ValueError(f"invalid JSON number: {token}")

    def _read_json(self, *, exact_numbers: bool = False) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw or len(raw) != length:
            return None
        try:
            data = json.loads(
                raw,
                parse_int=Decimal if exact_numbers else int,
                parse_float=Decimal if exact_numbers else float,
                parse_constant=self._reject_non_json_number,
            )
        except (ValueError, InvalidOperation, RecursionError):
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _reservation_id(path: str) -> str | None:
        prefix = "/reservations/"
        if path.startswith(prefix):
            reservation_id = path[len(prefix):]
            if reservation_id and "/" not in reservation_id:
                return reservation_id
        return None

    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        path = url.path
        if path == "/":
            self._send_html(HTTPStatus.OK, web.overview(*store().booking_overview(), query=url.query))
            return
        if path == web.OPERATOR:
            self._send_html(HTTPStatus.OK, web.operator(store().get_stock(), query=url.query))
            return
        if path == web.EXPORT:
            self._download_export()
            return
        if path == web.EXPORT_GUIDE:
            self._send_html(HTTPStatus.OK, web.export_guide())
            return
        if path == web.UTILIZATION:
            try:
                day = _query_day(url.query, default=date.today().isoformat())
                if day is None:
                    raise ValueError("a report day is required")
            except ValueError:
                self._send_html(HTTPStatus.BAD_REQUEST, web.utilization(None, []))
            else:
                self._send_html(HTTPStatus.OK, web.utilization(day, store().list_resources(day)))
            return
        if path == web.CUSTOMERS:
            self._send_html(HTTPStatus.OK, web.customers(store().list_customers()))
            return
        if (customer_id := web.customer_id(path)) is not None:
            snapshot = store().customer_overview(customer_id)
            if snapshot is None:
                self._send_html(HTTPStatus.NOT_FOUND, web.customer_not_found())
            else:
                self._send_html(HTTPStatus.OK, web.customer_detail(*snapshot, query=url.query))
            return
        resource_id = web.resource_id(path)
        if path == web.CATALOG or resource_id is not None:
            try:
                day = _query_day(url.query)
            except ValueError:
                self._send_html(HTTPStatus.BAD_REQUEST, web.invalid_date(path))
                return
            if resource_id is None:
                self._send_html(HTTPStatus.OK, web.catalog(store().list_resources(day), day=day, query=url.query))
            elif (snapshot := store().resource_overview(resource_id, day)) is None:
                self._send_html(HTTPStatus.NOT_FOUND, web.resource_not_found())
            else:
                self._send_html(HTTPStatus.OK, web.resource_detail(resource_id, *snapshot, day=day, query=url.query))
            return
        if path.endswith(web.BOOKINGS) and (resource_id := web.resource_id(path.removesuffix(web.BOOKINGS))):
            snapshot = store().resource_bookings(resource_id)
            if snapshot is None:
                self._send_html(HTTPStatus.NOT_FOUND, web.resource_not_found())
            else:
                self._send_html(HTTPStatus.OK, web.resource_listing(resource_id, *snapshot))
            return
        booking_id = web.booking_id(path)
        if booking_id is not None:
            snapshot = store().booking_detail(booking_id)
            if snapshot is None:
                self._send_html(HTTPStatus.NOT_FOUND, web.not_found())
            else:
                self._send_html(HTTPStatus.OK, web.detail(*snapshot, query=url.query))
            return
        if path == "/stock":
            self._send_json(HTTPStatus.OK, {"remaining": store().get_stock()})
            return
        if path == "/reservations":
            self._send_json(HTTPStatus.OK, store().list_reservations())
            return
        if path.endswith("/history"):
            history_id = self._reservation_id(path.removesuffix("/history"))
            if history_id is not None:
                self._send_json(*store().get_history(history_id))
                return
        reservation_id = self._reservation_id(path)
        if reservation_id is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        self._send_json(*store().get_reservation(reservation_id))

    def do_DELETE(self) -> None:  # noqa: N802
        reservation_id = self._reservation_id(urlparse(self.path).path)
        if reservation_id is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        self._send_json(*store().cancel(reservation_id))

    def do_POST(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        path = url.path
        if path == web.CUSTOMERS:
            self._save_customer(None)
            return
        if (customer_id := web.customer_id(path)) is not None:
            self._save_customer(customer_id)
            return
        if path == web.CATALOG:
            self._add_resource()
            return
        if path.endswith(web.BOOKINGS):
            resource_id = web.resource_id(path.removesuffix(web.BOOKINGS))
            if resource_id is not None:
                self._create_booking(resource_id, query=url.query)
                return
        if path == web.BOOKINGS:
            self._create_booking(query=url.query)
            return
        if path.endswith("/cancel"):
            booking_id = web.booking_id(path.removesuffix("/cancel"))
            if booking_id is not None:
                status, _ = store().cancel(booking_id)
                if status == HTTPStatus.NOT_FOUND:
                    self._see_other(web.booking_url(booking_id))
                else:
                    self._see_other(web.booking_url(booking_id) + "?result=cancelled")
                return
        base, _, action = path.rpartition("/")
        if base == web.OPERATOR and action in web.STOCK_ACTIONS:
            self._manage_booking_or_stock(action)
            return
        if action in web.BOOKING_ACTIONS and (booking_id := web.booking_id(base)) is not None:
            self._manage_booking_or_stock(action, booking_id)
            return

        restock = path == "/stock/restock"
        withdraw = path == "/stock/withdraw"
        by_key = path == "/reservations/by-key"
        release_id = None
        if path.endswith("/release"):
            release_id = self._reservation_id(path.removesuffix("/release"))
        extend_id = None
        if path.endswith("/extend"):
            extend_id = self._reservation_id(path.removesuffix("/extend"))
        transfer_id = None
        if path.endswith("/transfer"):
            transfer_id = self._reservation_id(path.removesuffix("/transfer"))
        exact_numbers = restock or withdraw or extend_id is not None
        if not (path == "/reservations" or exact_numbers or by_key or release_id or transfer_id):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return

        payload = self._read_json(exact_numbers=exact_numbers)
        if payload is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid json"})
            return

        if transfer_id is not None:
            from_key, to_key = payload.get("from_key"), payload.get("to_key")
            if not (_creation_key(from_key) and _creation_key(to_key)):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid key"})
                return
            self._send_json(*store().transfer(transfer_id, from_key, to_key))
            return

        key = payload.get("key")
        if not isinstance(key, str) or key == "":
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid key"})
            return
        if not exact_numbers and not _creation_key(key):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid key"})
            return

        if by_key:
            self._send_json(*store().get_reservation(key, by_key=True))
            return

        quantity = payload.get("quantity")
        if exact_numbers:
            # Accept an integer value regardless of number notation, without float rounding.
            if (
                not isinstance(quantity, Decimal)
                or quantity <= 0
                or quantity != quantity.to_integral_value()
            ):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid quantity"})
                return
            if restock:
                self._send_json(*store().restock(key, quantity))
            elif withdraw:
                self._send_json(*store().withdraw(key, quantity))
            elif extend_id is not None:
                self._send_json(*store().extend(extend_id, key, quantity))
            return

        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid quantity"})
            return

        if release_id is not None:
            self._send_json(*store().release(release_id, key, quantity))
            return

        try:
            status, reservation_id = store().reserve(key, quantity)
        except ValueError as error:
            self._send_json(HTTPStatus.CONFLICT, {"error": str(error)})
            return

        self._send_json(status, {"id": reservation_id})


def main() -> None:
    # Large counts must still be readable and serializable as JSON integers.
    sys.set_int_max_str_digits(0)
    store()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

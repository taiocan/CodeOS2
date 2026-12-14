#!/usr/bin/env python3
"""Reservation service for synthetic inventory."""
from __future__ import annotations

import json
import sqlite3
import sys
import uuid
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DB_PATH = Path("/data/reservations.sqlite3")
HOST = "127.0.0.1"
PORT = 8080
# The reservation contract starts the synthetic inventory at five units.
INITIAL_STOCK = 5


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
    with sqlite3.connect(path) as conn:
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
    def _stock(conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT remaining FROM inventory WHERE id = 1").fetchone()
        return int(row["remaining"])

    def get_stock(self) -> int:
        with self._connect() as conn:
            return self._stock(conn)

    @staticmethod
    def _set_stock(conn: sqlite3.Connection, remaining: int) -> None:
        conn.execute("UPDATE inventory SET remaining = ? WHERE id = 1", (_stored_units(remaining),))

    def restock(self, key: str, quantity: Decimal) -> tuple[HTTPStatus, dict[str, str | int]]:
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

    @staticmethod
    def _lookup(
        conn: sqlite3.Connection, selector: str, *, by_key: bool = False
    ) -> dict[str, Any] | None:
        # Creation replays use the original quantity; lookup and cancellation use the balance.
        column = "reservation_key" if by_key else "reservation_id"
        row = conn.execute(
            "SELECT reservation_id AS id, reservation_key AS key, "
            "current_quantity AS quantity, cancelled "
            f"FROM reservations WHERE {column} = ?",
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
                self._set_stock(conn, self._stock(conn) + row["quantity"])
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

            prior = conn.execute(
                "SELECT released, remaining FROM releases WHERE reservation_id = ? AND release_key = ?",
                (reservation_id, key),
            ).fetchone()
            if prior is not None:
                if int(prior["released"]) != quantity:
                    return HTTPStatus.CONFLICT, {"error": "conflicting payload"}
                # Replay the balance at the time of this release, not today's balance.
                remaining = int(prior["remaining"])
            else:
                if quantity >= row["quantity"]:
                    return HTTPStatus.CONFLICT, {"error": "release must leave a positive quantity"}
                remaining = row["quantity"] - quantity
                conn.execute(
                    "UPDATE reservations SET current_quantity = ? WHERE reservation_id = ?",
                    (_stored_units(remaining), reservation_id),
                )
                self._set_stock(conn, self._stock(conn) + quantity)
                conn.execute(
                    "INSERT INTO releases (reservation_id, release_key, released, remaining) "
                    "VALUES (?, ?, ?, ?)",
                    (reservation_id, key, _stored_units(quantity), _stored_units(remaining)),
                )

            return HTTPStatus.OK, {
                "id": row["id"],
                "key": row["key"],
                "quantity": remaining,
                "released": quantity,
            }

    def extend(
        self, reservation_id: str, key: str, quantity: int | Decimal
    ) -> tuple[HTTPStatus, dict[str, str | int]]:
        with self._connect() as conn:
            # Lock before checking the balance, stock, or replay key; commit all changes together.
            conn.execute("BEGIN IMMEDIATE")
            row = self._lookup(conn, reservation_id)
            if row is None:
                return HTTPStatus.NOT_FOUND, {"error": "not found"}
            if row["cancelled"]:
                return HTTPStatus.GONE, {"error": "cancelled"}

            prior = conn.execute(
                "SELECT added, resulting_quantity FROM extensions "
                "WHERE reservation_id = ? AND extension_key = ?",
                (reservation_id, key),
            ).fetchone()
            if prior is not None:
                added = int(prior["added"])
                if added != quantity:
                    return HTTPStatus.CONFLICT, {"error": "conflicting payload"}
                resulting_quantity = int(prior["resulting_quantity"])
            else:
                stock = self._stock(conn)
                if quantity > stock:
                    return HTTPStatus.CONFLICT, {"error": "insufficient stock"}
                added = int(quantity)
                resulting_quantity = row["quantity"] + added
                self._set_stock(conn, stock - added)
                conn.execute(
                    "UPDATE reservations SET current_quantity = ? WHERE reservation_id = ?",
                    (_stored_units(resulting_quantity), reservation_id),
                )
                conn.execute(
                    "INSERT INTO extensions (reservation_id, extension_key, added, resulting_quantity) "
                    "VALUES (?, ?, ?, ?)",
                    (reservation_id, key, _stored_units(added), _stored_units(resulting_quantity)),
                )

            return HTTPStatus.OK, {
                "id": row["id"],
                "key": row["key"],
                "quantity": resulting_quantity,
                "added": added,
            }

    def reserve(self, key: str, quantity: int) -> tuple[HTTPStatus, str]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT reservation_id, quantity, cancelled "
                "FROM reservations WHERE reservation_key = ?",
                (key,),
            ).fetchone()
            if existing is not None:
                if existing["cancelled"]:
                    conn.execute("ROLLBACK")
                    raise ValueError("cancelled")
                if int(existing["quantity"]) == quantity:
                    conn.execute("COMMIT")
                    return HTTPStatus.OK, str(existing["reservation_id"])
                conn.execute("ROLLBACK")
                raise ValueError("conflicting payload")

            stock = self._stock(conn)
            if quantity > stock:
                conn.execute("ROLLBACK")
                raise ValueError("insufficient stock")

            reservation_id = uuid.uuid4().hex
            self._set_stock(conn, stock - quantity)
            stored = _stored_units(quantity)
            conn.execute(
                "INSERT INTO reservations (reservation_key, quantity, current_quantity, reservation_id) "
                "VALUES (?, ?, ?, ?)",
                (key, stored, stored, reservation_id),
            )
            conn.execute("COMMIT")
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

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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
        path = urlparse(self.path).path
        if path == "/stock":
            self._send_json(HTTPStatus.OK, {"remaining": store().get_stock()})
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
        path = urlparse(self.path).path
        restock = path == "/stock/restock"
        by_key = path == "/reservations/by-key"
        release_id = None
        if path.endswith("/release"):
            release_id = self._reservation_id(path.removesuffix("/release"))
        extend_id = None
        if path.endswith("/extend"):
            extend_id = self._reservation_id(path.removesuffix("/extend"))
        if not (path == "/reservations" or restock or by_key or release_id or extend_id):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return

        payload = self._read_json(exact_numbers=restock or extend_id is not None)
        if payload is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid json"})
            return

        key = payload.get("key")
        if not isinstance(key, str) or key == "":
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid key"})
            return
        if not restock:
            try:
                key.encode("utf-8")
            except UnicodeEncodeError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid key"})
                return

        if by_key:
            self._send_json(*store().get_reservation(key, by_key=True))
            return

        quantity = payload.get("quantity")
        if restock or extend_id is not None:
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

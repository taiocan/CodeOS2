#!/usr/bin/env python3
"""Reservation service for synthetic inventory."""
from __future__ import annotations

import json
import sqlite3
import uuid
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


def _init_db(path: Path) -> None:
    with sqlite3.connect(path) as conn:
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
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS reservations (
                reservation_key TEXT PRIMARY KEY,
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                reservation_id TEXT NOT NULL,
                cancelled INTEGER NOT NULL DEFAULT 0 CHECK (cancelled IN (0, 1))
            )
            """
        )
        # Preserve existing reservations and stock when upgrading an older database.
        columns = {row[1] for row in conn.execute("PRAGMA table_info(reservations)")}
        if "cancelled" not in columns:
            conn.execute(
                "ALTER TABLE reservations ADD COLUMN "
                "cancelled INTEGER NOT NULL DEFAULT 0 CHECK (cancelled IN (0, 1))"
            )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS reservations_by_id ON reservations (reservation_id)"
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

    def get_stock(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT remaining FROM inventory WHERE id = 1").fetchone()
            return int(row["remaining"])

    @staticmethod
    def _lookup(conn: sqlite3.Connection, reservation_id: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT reservation_id AS id, reservation_key AS key, quantity, cancelled "
            "FROM reservations WHERE reservation_id = ?",
            (reservation_id,),
        ).fetchone()

    def get_reservation(self, reservation_id: str) -> tuple[HTTPStatus, dict[str, str | int]]:
        with self._connect() as conn:
            row = self._lookup(conn, reservation_id)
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
                conn.execute(
                    "UPDATE inventory SET remaining = remaining + ? WHERE id = 1",
                    (row["quantity"],),
                )
            return HTTPStatus.OK, {
                "id": row["id"],
                "key": row["key"],
                "quantity": row["quantity"],
                "status": "cancelled",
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

            stock_row = conn.execute("SELECT remaining FROM inventory WHERE id = 1").fetchone()
            remaining = int(stock_row["remaining"])
            if quantity > remaining:
                conn.execute("ROLLBACK")
                raise ValueError("insufficient stock")

            reservation_id = uuid.uuid4().hex
            conn.execute(
                "UPDATE inventory SET remaining = remaining - ? WHERE id = 1",
                (quantity,),
            )
            conn.execute(
                "INSERT INTO reservations (reservation_key, quantity, reservation_id) VALUES (?, ?, ?)",
                (key, quantity, reservation_id),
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

    def _read_json(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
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
        if path != "/reservations":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return

        payload = self._read_json()
        if payload is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid json"})
            return

        key = payload.get("key")
        quantity = payload.get("quantity")
        if not isinstance(key, str) or key == "":
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid key"})
            return
        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid quantity"})
            return

        try:
            status, reservation_id = store().reserve(key, quantity)
        except ValueError as error:
            self._send_json(HTTPStatus.CONFLICT, {"error": str(error)})
            return

        self._send_json(status, {"id": reservation_id})


def main() -> None:
    store()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

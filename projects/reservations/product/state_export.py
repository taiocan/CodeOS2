"""Translate the persisted business state into the documented JSON download."""
from __future__ import annotations

import sqlite3
from typing import Any


def build_export(conn: sqlite3.Connection) -> dict[str, Any]:
    # The caller holds a single read transaction for every collection below.
    stock, = conn.execute("SELECT remaining FROM inventory WHERE id = 1").fetchone()
    resources = [dict(id=identifier, name=name, capacity=int(capacity), undated_remaining=int(remaining))
                 for identifier, name, capacity, remaining in conn.execute(
                     "SELECT resource_id, name, capacity, remaining FROM resources"
                 )]
    customers = [dict(row) for row in conn.execute("SELECT customer_id AS id, name, contact FROM customers")]
    bookings = {}
    bindings = []
    receipts = []

    def receipt(operation, booking_id, request, body, *, status=200):
        receipts.append(dict(operation=operation, booking_id=booking_id, request=request,
                             response={"status": status, "body": body}))

    for row in conn.execute(
        "SELECT reservation_id AS id, reservation_key AS original_key, quantity AS original_quantity, "
        "COALESCE(current_key, reservation_key) AS key, current_quantity AS quantity, cancelled, "
        "resource_id, booking_day AS date, customer_id FROM reservations"
    ):
        identifier = row["id"]
        quantity = int(row["quantity"])
        original_quantity = int(row["original_quantity"])
        status = "cancelled" if row["cancelled"] else "active"
        booking = dict(row, quantity=quantity, original_quantity=original_quantity, status=status, history=[])
        del booking["cancelled"]
        bookings[identifier] = booking
        original_request = dict(key=row["original_key"], quantity=original_quantity, resource_id=row["resource_id"],
                                date=row["date"], customer_id=row["customer_id"])
        receipt("create", identifier, original_request, {"id": identifier}, status=201)
        if row["cancelled"]:
            # Cancellation freezes these values, which are also its replay receipt.
            receipt("cancel", identifier, None, dict(id=identifier, key=row["key"], quantity=quantity, status=status))

    for sequence, identifier, operation, key, quantity in conn.execute(
        "SELECT sequence, reservation_id, operation, key, quantity FROM reservation_history ORDER BY sequence"
    ):
        bookings[identifier]["history"].append(dict(sequence=sequence, operation=operation, key=key,
                                                     quantity=int(quantity)))

    for key, identifier, source, quantity in conn.execute(
        "SELECT key, reservation_id, from_key, transfer_quantity FROM creation_bindings"
    ):
        bindings.append(dict(key=key, booking_id=identifier))
        if source is not None:
            receipt("transfer", identifier, dict(from_key=source, to_key=key),
                    dict(id=identifier, key=key, quantity=int(quantity)))

    for operation, column, query in (
        ("release", "released", "SELECT reservation_id, release_key, released, remaining, response_key FROM releases"),
        ("extend", "added", "SELECT reservation_id, extension_key, added, resulting_quantity, response_key FROM extensions"),
    ):
        for identifier, key, increment, balance, response_key in conn.execute(query):
            # Old receipts with no recorded response key predate transfers.
            if response_key is None:
                response_key = bookings[identifier]["original_key"]
            if isinstance(key, bytes):
                key = key.decode("utf-8", errors="surrogatepass")
            amount = int(increment)
            body = {"id": identifier, "key": response_key, "quantity": int(balance), column: amount}
            receipt(operation, identifier, dict(key=key, quantity=amount), body)

    for operation, column, query in (
        ("restock", "added", "SELECT restock_key, added, remaining FROM restocks"),
        ("withdraw", "withdrawn", "SELECT withdrawal_key, withdrawn, remaining FROM withdrawals"),
    ):
        for key, increment, remaining in conn.execute(query):
            key = key.decode("utf-8", errors="surrogatepass")
            amount = int(increment)
            receipt(operation, None, dict(key=key, quantity=amount),
                    {"key": key, column: amount, "remaining": int(remaining)})

    return {
        "format": "inventory-bookings",
        "version": 1,
        "inventory": {"default": {"remaining": int(stock)}},
        "resources": resources,
        "customers": customers,
        "bookings": list(bookings.values()),
        "bindings": bindings,
        "receipts": receipts,
    }

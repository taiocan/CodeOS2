"""Lossless business export. All queries run inside the caller's read transaction."""
from __future__ import annotations

import sqlite3
from typing import Any


def _key(value: str | bytes) -> str:
    # The API also accepts escaped lone surrogates for some request keys.
    return value.decode("utf-8", "surrogatepass") if isinstance(value, bytes) else value


def collect(conn: sqlite3.Connection, stock: int, customers: list[dict[str, str]]) -> dict[str, Any]:
    resources = [
        dict(resource_id=identifier, name=name, capacity=int(capacity), undated_remaining=int(remaining))
        for identifier, name, capacity, remaining in conn.execute(
            "SELECT resource_id, name, capacity, remaining FROM resources"
        )
    ]
    bookings = {}
    bindings = []
    receipts = []

    def receipt(operation, identifier, payload, response):
        receipts.append(dict(operation=operation, booking_id=identifier, request=payload, response=response))

    for row in conn.execute("SELECT * FROM reservations"):
        identifier = row["reservation_id"]
        original = row["reservation_key"]
        key = row["current_key"] or original
        quantity = int(row["current_quantity"])
        bookings[identifier] = dict(
            id=identifier, original_key=original, original_quantity=int(row["quantity"]),
            key=key, quantity=quantity, status="cancelled" if row["cancelled"] else "active",
            resource_id=row["resource_id"], date=row["booking_day"], customer_id=row["customer_id"],
            history=[],
        )
        receipt("create", identifier, dict(key=original, quantity=int(row["quantity"])), dict(id=identifier))
        if row["cancelled"]:
            # Cancellation freezes these fields, including the actual refund.
            receipt("cancel", identifier, None, dict(id=identifier, key=key, quantity=quantity, status="cancelled"))

    for identifier, operation, key, quantity in conn.execute(
        "SELECT reservation_id, operation, key, quantity FROM reservation_history ORDER BY sequence"
    ):
        bookings[identifier]["history"].append(dict(operation=operation, key=key, quantity=int(quantity)))

    for key, identifier, source, quantity in conn.execute(
        "SELECT key, reservation_id, from_key, transfer_quantity FROM creation_bindings"
    ):
        bindings.append(dict(key=key, booking_id=identifier))
        if source is not None:
            receipt("transfer", identifier, dict(from_key=source, to_key=key),
                    dict(id=identifier, key=key, quantity=int(quantity)))

    # Read historical outcomes independently of the event log. Older receipts
    # can predate history or the response_key column (then the original key applies).
    for identifier, operation, key, amount, balance, response_key in conn.execute(
        "SELECT reservation_id, 'release', release_key, released, remaining, response_key FROM releases "
        "UNION ALL "
        "SELECT reservation_id, 'extend', extension_key, added, resulting_quantity, response_key FROM extensions"
    ):
        response = dict(id=identifier, key=response_key or bookings[identifier]["original_key"],
                        quantity=int(balance))
        response["released" if operation == "release" else "added"] = int(amount)
        receipt(operation, identifier, dict(key=_key(key), quantity=int(amount)), response)

    for operation, key, amount, remaining in conn.execute(
        "SELECT 'restock', restock_key, added, remaining FROM restocks "
        "UNION ALL SELECT 'withdraw', withdrawal_key, withdrawn, remaining FROM withdrawals"
    ):
        response = dict(key=_key(key), remaining=int(remaining))
        response["added" if operation == "restock" else "withdrawn"] = int(amount)
        receipt(operation, None, dict(key=_key(key), quantity=int(amount)), response)

    return dict(version=1, stock=stock, resources=resources, customers=customers,
                bookings=list(bookings.values()), bindings=bindings, receipts=receipts)

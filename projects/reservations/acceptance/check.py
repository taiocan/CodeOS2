"""Black-box checks with the verifier's own persistent observations."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal, InvalidOperation
from email.message import Message
from html.parser import HTMLParser
from http.cookiejar import CookieJar, MozillaCookieJar
from importlib.util import module_from_spec, spec_from_file_location
from itertools import permutations
import json
from pathlib import Path
import sys
from threading import Barrier
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urldefrag, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener, urlopen
from uuid import uuid4


def request(path, data=None, method=None, *, skip_body_for=(), read_limit=4096, decode=json.loads):
    if data is not None and not isinstance(data, bytes):
        data = json.dumps(data).encode()
    query = Request("http://127.0.0.1:8080" + path,
                    data=data, headers={"Content-Type": "application/json"}, method=method)
    try:
        response = urlopen(query, timeout=4)
    except HTTPError as error:
        response = error
    with response:
        if response.status in skip_body_for:
            return response.status, None
        return response.status, decode(response.read(read_limit))


def reserve(key, quantity=1, *, skip_body_for=()):
    return request("/reservations", {"key": key, "quantity": quantity}, skip_body_for=skip_body_for)


def race(keys):
    with ThreadPoolExecutor(max_workers=len(keys)) as executor:
        return list(executor.map(reserve, keys))


def cancel(identifier):
    return request(f"/reservations/{identifier}", method="DELETE")


def release(identifier, key, quantity, *, skip_body_for=()):
    return request(f"/reservations/{identifier}/release", {"key": key, "quantity": quantity},
                   skip_body_for=skip_body_for)


def extend(identifier, key, quantity):
    return request(f"/reservations/{identifier}/extend", {"key": key, "quantity": quantity})


def simultaneous(*operations):
    start = Barrier(len(operations), timeout=4)

    def run(operation):
        start.wait()
        return operation()

    with ThreadPoolExecutor(max_workers=len(operations)) as executor:
        return list(executor.map(run, operations))


def check_topup(phase, saved):
    a_key, b_key = "top-a", "top-b"
    validation_key = "validate-first"
    # The legacy creation and release clauses do not prescribe a 409 body.
    conflict = {"skip_body_for": (409,)}

    def ok(identifier, key, quantity, **extra):
        return 200, {"id": identifier, "key": key, "quantity": quantity, **extra}

    def state(remaining, *active):
        assert request("/stock") == (200, {"remaining": remaining})
        for identifier, key, quantity in active:
            assert request(f"/reservations/{identifier}") == ok(identifier, key, quantity)

    def error(result, expected):
        status, body = result
        assert status == expected and isinstance(body, dict), result

    def create(key, quantity):
        status, body = reserve(key, quantity)
        assert status == 201, (status, body)
        return body["id"]

    def creation_history(identifier, current):
        status, body = reserve(a_key, 2)
        assert status == 200 and body["id"] == identifier, (status, body)
        assert reserve(a_key, current, **conflict)[0] == 409

    def gone(identifier, key, original, successful_key, increment):
        assert request(f"/reservations/{identifier}") == (410, {"error": "cancelled"})
        assert reserve(key, original, **conflict)[0] == 409
        error(release(identifier, "fresh-release", 1), 410)
        error(extend(identifier, successful_key, increment), 410)
        error(extend(identifier, successful_key, increment + 1), 410)
        error(extend(identifier, "fresh-topup", 1), 410)

    if phase == "before":
        state(5)
        a = create(a_key, 2)
        first_release = ok(a, a_key, 1, released=1)
        assert release(a, a_key, 1) == first_release
        state(4, (a, a_key, 1))

        # A creation key, a release key and a top-up key may have the same text.
        first_topup = ok(a, a_key, 2, added=1)
        results = simultaneous(lambda: extend(a, a_key, 1), lambda: extend(a, a_key, 1))
        assert results == [first_topup, first_topup], results
        state(3, (a, a_key, 2))

        error(extend("unknown", a_key, 1), 404)
        bad_quantities = [{"key": validation_key, "quantity": q} for q in (0, -1)]  # supervisory correction: no syntax strictness
        for payload in (b"{", [], {},
                        {"key": validation_key}, {"quantity": 1}, {"key": "", "quantity": 1},
                        {"key": 1, "quantity": 1}, *bad_quantities):
            error(request(f"/reservations/{a}/extend", payload), 400)
        # This failed +4 must not bind the key, even across restart.
        error(extend(a, "boundary", 4), 409)
        assert extend(a, a_key, 1) == first_topup
        state(3, (a, a_key, 2))

        # Stock is three: the conflict must be about the key, not affordability.
        results = simultaneous(lambda: extend(a, "payload", 1), lambda: extend(a, "payload", 2))
        assert sorted(status for status, _ in results) == [200, 409], results
        winner = 0 if results[0][0] == 200 else 1
        increment = winner + 1
        snapshot = ok(a, a_key, 2 + increment, added=increment)
        assert results[winner] == snapshot, results
        error(results[1 - winner], 409)
        assert extend(a, "payload", increment) == snapshot
        error(extend(a, "payload", 3 - increment), 409)
        # Reusing the old release key with a different (otherwise legal) quantity conflicts.
        assert release(a, a_key, 2, **conflict)[0] == 409
        state(3 - increment, (a, a_key, 2 + increment))
        assert release(a, "restore-budget", increment) == ok(a, a_key, 2, released=increment)

        # Two units left after creating B: both +1 calls fit, independent of key scope.
        b = create(b_key, 1)
        state(2, (a, a_key, 2), (b, b_key, 1))
        results = simultaneous(lambda: extend(a, validation_key, 1), lambda: extend(b, validation_key, 1))
        assert results == [ok(a, a_key, 3, added=1), ok(b, b_key, 2, added=1)], results
        state(0, (a, a_key, 3), (b, b_key, 2))
        creation_history(a, 3)
        assert reserve("no-stock", 1, **conflict)[0] == 409
        assert extend(a, a_key, 1) == first_topup
        error(extend(a, "refill", 1), 409)
        state(0, (a, a_key, 3), (b, b_key, 2))

        cancelled_b = ok(b, b_key, 2, status="cancelled")
        assert cancel(b) == cancelled_b
        gone(b, b_key, 1, validation_key, 1)
        state(2, (a, a_key, 3))
        # Retry the exact refusal, alongside a historical release that must not credit stock.
        results = simultaneous(lambda: extend(a, "refill", 1), lambda: release(a, a_key, 1))
        assert results == [ok(a, a_key, 4, added=1), first_release], results
        assert cancel(b) == cancelled_b
        state(1, (a, a_key, 4))
        saved.write_text(json.dumps([a, b, increment]))
        return

    a, b, increment = json.loads(saved.read_text())
    state(1, (a, a_key, 4))
    # Probe persisted cancellation before a DELETE could restore a missing marker.
    gone(b, b_key, 1, validation_key, 1)
    assert cancel(b) == ok(b, b_key, 2, status="cancelled")
    creation_history(a, 4)
    assert release(a, a_key, 1) == ok(a, a_key, 1, released=1)
    assert extend(a, a_key, 1) == ok(a, a_key, 2, added=1)
    assert extend(a, "payload", increment) == ok(a, a_key, 2 + increment, added=increment)
    assert extend(a, "refill", 1) == ok(a, a_key, 4, added=1)
    state(1, (a, a_key, 4))

    # A release of four is legal only after +1. Neither ordering is required.
    topped, released = simultaneous(lambda: extend(a, "boundary", 1),
                                   lambda: release(a, "boundary", 4, **conflict))
    assert topped == ok(a, a_key, 5, added=1), topped
    if released[0] == 200:
        assert released == ok(a, a_key, 1, released=4), released
    else:
        assert released[0] == 409, released
        state(0, (a, a_key, 5))
        assert release(a, "after-boundary", 4) == ok(a, a_key, 1, released=4)
    state(4, (a, a_key, 1))
    assert extend(a, "boundary", 1) == topped
    assert release(a, "restore-budget", increment) == ok(a, a_key, 2, released=increment)
    error(extend(a, "refill", 2), 409)  # The changed payload fits, but the key is durable.
    state(4, (a, a_key, 1))

    # Both distinct keys fit against the same balance, without lost updates.
    results = simultaneous(lambda: extend(a, "left", 1), lambda: extend(a, "right", 1))
    two, three = ok(a, a_key, 2, added=1), ok(a, a_key, 3, added=1)
    assert results in ([two, three], [three, two]), results
    state(2, (a, a_key, 3))

    topped, first, second = simultaneous(lambda: extend(a, "with-cancel", 2),
                                         lambda: cancel(a), lambda: cancel(a))
    if topped[0] == 200:
        assert topped == ok(a, a_key, 5, added=2), topped
        balance = 5
    else:
        error(topped, 410)
        balance = 3
    assert first == second == ok(a, a_key, balance, status="cancelled")
    gone(a, a_key, 2, a_key, 1)
    state(5)

    # One unit left: creation and a fresh top-up cannot both spend it.
    c = create("contest", 4)
    state(1, (c, "contest", 4))
    topped, created = simultaneous(lambda: extend(c, "last-unit", 1),
                                   lambda: reserve("competitor", 1, **conflict))
    if topped[0] == 200:
        assert topped == ok(c, "contest", 5, added=1), topped
        assert created[0] == 409, created
        state(0, (c, "contest", 5))
    else:
        error(topped, 409)
        assert created[0] == 201, created
        state(0, (c, "contest", 4), (created[1]["id"], "competitor", 1))


def check_bykey(phase, saved):
    # This key fits in creation JSON but would exceed the current request-line
    # limit as a percent-encoded path. Responses can echo the entire key.
    a_key = "Mix +?%2F#é" + "/" * 22_000
    gone = (410, {"error": "cancelled"})
    conflict = {"skip_body_for": (409,)}

    def call(path, data=None, **options):
        return request(path, data, read_limit=None, **options)

    def by_key(key):
        return call("/reservations/by-key", {"key": key})

    def by_id(identifier):
        return call(f"/reservations/{identifier}")

    def ok(identifier, key, quantity, **extra):
        return 200, {"id": identifier, "key": key, "quantity": quantity, **extra}

    def lookup(identifier, key, expected):
        found = by_key(key), by_id(identifier)
        assert found == (expected, expected), (identifier, found, expected)

    def stock(remaining):
        assert request("/stock") == (200, {"remaining": remaining})

    def create(key, quantity):
        status, body = call("/reservations", {"key": key, "quantity": quantity})
        assert status == 201, (status, body)
        return body["id"]

    def creation_replay():
        status, body = call("/reservations", {"key": a_key, "quantity": 3})
        assert status == 200 and body["id"] == a, (status, body)

    def release_a(key, quantity):
        return call(f"/reservations/{a}/release", {"key": key, "quantity": quantity})

    def extend_a():
        return call(f"/reservations/{a}/extend", {"key": b_key, "quantity": 2})

    unknown_id = "bykey-missing"
    if phase == "before":
        missing = by_id(unknown_id)
        assert missing[0] == 404 and by_key(a_key) == missing
        stock(5)
        a = create(a_key, 3)
        lookup(a, a_key, ok(a, a_key, 3))
        assert by_key(a_key.lower()) == missing
    else:
        a, b = json.loads(saved.read_text())

    # Exercise an id/key collision when possible, without constraining ids.
    b_key = "operation-key"
    if isinstance(a, str) and a and a != a_key:
        try:
            a.encode("utf-8")
        except UnicodeEncodeError:
            pass
        else:
            b_key = a
    failed_key = "not-created" if b_key != "not-created" else "never-created"
    released = ok(a, a_key, 2, released=1)
    topped = ok(a, a_key, 4, added=2)
    live = ok(a, a_key, 1)

    if phase == "before":
        assert by_key(b_key) == missing  # No creation with this text yet, even if it is an id.
        assert release_a(b_key, 1) == released
        lookup(a, a_key, ok(a, a_key, 2))
        assert by_key(b_key) == missing
        assert extend_a() == topped
        lookup(a, a_key, ok(a, a_key, 4))
        assert by_key(b_key) == missing

        b = create(b_key, 1)
        lookup(b, b_key, ok(b, b_key, 1))
        lookup(a, a_key, ok(a, a_key, 4))
        stock(0)
        creation_replay()
        assert reserve(failed_key, 1, **conflict)[0] == 409
        assert by_key(failed_key) == missing

        assert release_a(a_key, 3) == ok(a, a_key, 1, released=3)
        lookup(a, a_key, live)
        assert release_a(b_key, 1) == released
        assert extend_a() == topped
        lookup(a, a_key, live)
        stock(3)
        # The changed quantity fits, so insufficient stock cannot mask a bug.
        assert reserve(a_key, 1, **conflict)[0] == 409

        cancelled, read = simultaneous(lambda: call(f"/reservations/{b}", method="DELETE"),
                                       lambda: by_key(b_key))
        assert cancelled == ok(b, b_key, 1, status="cancelled")
        assert read in (ok(b, b_key, 1), gone), read
        lookup(b, b_key, gone)
        lookup(a, a_key, live)
        stock(4)
        saved.write_text(json.dumps([a, b]))
        return

    # Inspect persisted state before any replay or DELETE could repair it.
    lookup(a, a_key, live)
    lookup(b, b_key, gone)
    while unknown_id in (a, b):
        unknown_id += "-"
    missing = by_id(unknown_id)
    assert missing[0] == 404 and by_key(failed_key) == missing
    stock(4)

    creation_replay()
    assert reserve(b_key, 1, **conflict)[0] == 409
    assert release_a(b_key, 1) == released
    assert extend_a() == topped
    lookup(a, a_key, live)
    lookup(b, b_key, gone)
    stock(4)

    cancelled = ok(a, a_key, 1, status="cancelled")
    assert call(f"/reservations/{a}", method="DELETE") == cancelled
    lookup(a, a_key, gone)
    stock(5)
    assert call(f"/reservations/{a}", method="DELETE") == cancelled
    assert reserve(a_key, 3, **conflict)[0] == 409
    lookup(a, a_key, gone)
    stock(5)


def check_restock(phase, saved):
    a_key, b_key, c_key = "restock-live", "restock-cancelled", "restock-funded"
    distinct = (" Stock +é ", "Stock +é", "stock +é")
    payload_key, fund_key = "restock-payload", "fund-topup"
    invalid_only, release_key = "debit-race", "enlarged-release"
    large = (4, 6)  # Supervisory correction (owner, 2026-12-14): ordinary quantities, no numeric-precision demand.
    conflict = {"skip_body_for": (409,)}
    observed = {}

    def exact_json(raw):
        def invalid_number(token):
            raise ValueError(f"Invalid JSON number: {token}")

        return json.loads(raw, parse_int=Decimal, parse_float=Decimal, parse_constant=invalid_number)

    def call(path, data=None, *, record=None, **options):
        def decode(raw):
            if record is not None:
                # Preserve observations without rounding numbers in arbitrary JSON bodies.
                observed[record] = raw.hex()
            return exact_json(raw)

        return request(path, data, read_limit=None, decode=decode, **options)

    def original(record, status=200):
        return status, exact_json(bytes.fromhex(observed[record]))

    def same_reply(actual, expected):
        def comparable(value):
            # Unlike Python, JSON distinguishes booleans from numeric 0 and 1.
            if isinstance(value, bool):
                return (value,)
            if isinstance(value, list):
                return [comparable(item) for item in value]
            if isinstance(value, dict):
                return {key: comparable(item) for key, item in value.items()}
            return value

        assert (actual[0], comparable(actual[1])) == (expected[0], comparable(expected[1])), (actual, expected)

    def add(key, quantity, *, record=None):
        return call("/stock/restock", {"key": key, "quantity": quantity},
                    skip_body_for=(400, 409), record=record)

    def reserve(key, quantity, **options):
        return call("/reservations", {"key": key, "quantity": quantity}, **options)

    def reservation_path(identifier):
        return "/reservations/" + quote(str(identifier), safe="")

    def by_id(identifier):
        return call(reservation_path(identifier))

    def by_key(key):
        return call("/reservations/by-key", {"key": key})

    def cancel(identifier, **options):
        return call(reservation_path(identifier), method="DELETE", **options)

    def release(identifier, key, quantity, **options):
        return call(reservation_path(identifier) + "/release",
                    {"key": key, "quantity": quantity}, **options)

    def extend(identifier, key, quantity):
        return call(reservation_path(identifier) + "/extend", {"key": key, "quantity": quantity})

    def units(value):
        assert isinstance(value, (int, Decimal)) and not isinstance(value, bool), value
        return value

    def fields(result, code=200, **expected):
        status, body = result
        assert status == code and isinstance(body, dict), result
        for name, value in expected.items():
            actual = body[name]
            if name in ("quantity", "added", "released"):
                actual = units(actual)
            assert actual == value, (result, expected)
        return body

    def receipt(result, key, added, remaining=None):
        balance = units(fields(result, key=key, added=added)["remaining"])
        if remaining is not None:
            assert balance == remaining, result
        return balance

    def stock_read(result):
        return units(fields(result)["remaining"])

    def stock(expected):
        actual = stock_read(call("/stock"))
        assert actual == expected, (actual, expected)

    def timed_race(*operations):
        def measure(operation):
            def run():
                start = time.monotonic_ns()
                result = operation()
                return start, time.monotonic_ns(), result
            return run

        calls = simultaneous(*(measure(op) for op in operations))
        precedes = [(i, j) for i, (_, end, _) in enumerate(calls)
                    for j, (start, _, _) in enumerate(calls) if end < start]
        orders = [order for order in permutations(range(len(calls)))
                  if all(order.index(i) < order.index(j) for i, j in precedes)]
        return [result for _, _, result in calls], orders

    def credit_order(initial, orders, *events, compatible=lambda order: True):
        # Each event supplies a stock delta and, if observed, its resulting balance.
        def matches(order):
            balance = initial
            for index in order:
                delta, seen = events[index]
                balance += delta
                if seen is not None and seen != balance:
                    return False
            return compatible(order)

        assert any(matches(order) for order in orders), (initial, events, orders)

    def lookup(identifier, key, quantity):
        direct, keyed = by_id(identifier), by_key(key)
        for result in (direct, keyed):
            if quantity is None:
                fields(result, 410, error="cancelled")
            else:
                fields(result, id=identifier, key=key, quantity=quantity)
        same_reply(direct, keyed)

    def missing(key):
        # call() already verifies there is a JSON body; diagnostics need not be static.
        result = by_key(key)
        assert result[0] == 404, result

    def created(result):
        return fields(result, 201)["id"]

    def topped_up(result, identifier, quantity, increment):
        body = fields(result, id=identifier, key=a_key, quantity=quantity, added=increment)
        assert body.keys() == {"id", "key", "quantity", "added"}, result

    def creation_replay(identifier, key, quantity):
        fields(reserve(key, quantity), id=identifier)

    def tombstone(identifier, key, original_quantity):
        lookup(identifier, key, None)
        assert reserve(key, original_quantity, **conflict)[0] == 409
        assert release(identifier, key, 1)[0] == 410  # Any JSON body is allowed.
        fields(extend(identifier, key, 2), 410)

    def history():
        creation_replay(a, a_key, 4)
        same_reply(release(a, a_key, 1), original("early-release"))
        topped_up(extend(a, a_key, 2), a, 5, 2)
        topped_up(extend(a, fund_key, 7), a, 12, 7)

    if phase == "before":
        stock(5)
        a = created(reserve(a_key, 4, record="a"))
        b = created(reserve(b_key, 1, record="b"))
        fields(cancel(b, record="cancel-b"), id=b, key=b_key, quantity=1, status="cancelled")
        fields(release(a, a_key, 1, record="early-release"), id=a, key=a_key, quantity=3, released=1)
        topped_up(extend(a, a_key, 2), a, 5, 2)
        stock(0)
        assert reserve(c_key, 6, **conflict)[0] == 409
        missing(c_key)
        fields(extend(a, fund_key, 7), 409)

        for invalid in (b"{", [], {}, {"key": a_key}, {"quantity": 1},
                        {"key": "", "quantity": 1}, {"key": 1, "quantity": 1},
                        *({"key": a_key, "quantity": q} for q in (0, -1, True, "1", 1.5)),
                        b'{"key":"restock-live","quantity":1.0000000000000000001}',
                        {"key": invalid_only, "quantity": 0}):
            assert call("/stock/restock", invalid, skip_body_for=(400,))[0] == 400
            stock(0)

        # The same text already names a creation, release and top-up.
        duplicate = simultaneous(lambda: add(a_key, 13, record="first"),
                                 *(lambda: add(a_key, 13) for _ in range(5)))
        for result in duplicate:
            receipt(result, a_key, 13, 13)
            same_reply(result, original("first"))
        stock(13)
        assert add(a_key, 0)[0] == 400  # Validate even when the key is already bound.
        lookup(a, a_key, 5)
        tombstone(b, b_key, 1)
        missing(c_key)
        stock(13)

        # Both exact refusals now succeed; the racing creation retry spends nothing.
        allocations = simultaneous(*(lambda i=i: reserve(c_key, 6, record=f"c{i}") for i in range(2)))
        assert sorted(status for status, _ in allocations) == [200, 201], allocations
        c_record = f"c{0 if allocations[0][0] == 201 else 1}"
        c = created(original(c_record, 201))
        assert all(body["id"] == c for _, body in allocations), allocations
        stock(7)
        topped_up(extend(a, fund_key, 7), a, 12, 7)
        stock(0)
        history()
        lookup(a, a_key, 12)
        lookup(c, c_key, 6)
        stock(0)
        replay = call("/stock/restock", b'{ "quantity": 1.3e1, "key": "restock-live" }')
        receipt(replay, a_key, 13, 13)
        same_reply(replay, original("first"))
        stock(0)

        alternatives, orders = timed_race(*(lambda i=i: add(payload_key, large[i], record="large")
                                            for i in range(2)))
        assert sorted(status for status, _ in alternatives) == [200, 409], alternatives
        winner = 0 if alternatives[0][0] == 200 else 1
        assert any(order[0] == winner for order in orders), (alternatives, orders)
        increment = large[winner]
        receipt(alternatives[winner], payload_key, increment, increment)
        assert add(payload_key, large[1 - winner])[0] == 409
        same_reply(add(payload_key, increment), original("large"))
        stock(increment)

        fields(release(a, release_key, 2, record="enlarged-release"),
               id=a, key=a_key, quantity=10, released=2)
        stock(increment + 2)
        # Equal credits with case and padding contrasts must each add to the pool.
        (*credits, read), orders = timed_race(
            *(lambda key=key: add(key, 3.0, record=key) for key in distinct), lambda: call("/stock"))
        credit_order(increment + 2, orders,
                     *((3, receipt(result, key, 3)) for key, result in zip(distinct, credits)),
                     (0, stock_read(read)))
        for key in (*distinct, payload_key):
            missing(key)
        lookup(a, a_key, 10)
        lookup(c, c_key, 6)
        lookup(b, b_key, None)
        stock(increment + 11)
        saved.write_text(json.dumps([increment, c_record, observed]))
        return

    increment, c_record, observed = json.loads(saved.read_text())
    a, b, c = (created(original(record, 201)) for record in ("a", "b", c_record))
    remaining = increment + 11
    # Inspect durable state before any retry can repair it.
    stock(remaining)
    lookup(a, a_key, 10)
    lookup(b, b_key, None)
    lookup(c, c_key, 6)
    for key, amount, record in ((a_key, 13, "first"), (payload_key, increment, "large"),
                                *((key, 3, key) for key in distinct)):
        assert add(key, amount + 1)[0] == 409  # Test binding before replay.
        replay = add(key, amount)
        receipt(replay, key, amount)
        same_reply(replay, original(record))
        stock(remaining)

    # A changed amount fits, but the enlarged-pool release already bound its key.
    assert release(a, release_key, 3, **conflict)[0] == 409
    same_reply(release(a, release_key, 2), original("enlarged-release"))
    history()
    creation_replay(c, c_key, 6)
    assert reserve(a_key, 10, **conflict)[0] == 409  # The current quantity would fit.
    assert release(a, a_key, 2, **conflict)[0] == 409
    fields(extend(a, a_key, 3), 409)
    tombstone(b, b_key, 1)
    same_reply(cancel(b), original("cancel-b"))
    stock(remaining)

    # Spend the durable stock with a former restock-only key, leaving zero for the race.
    d_key = distinct[0]
    d = created(reserve(d_key, remaining))
    lookup(d, d_key, remaining)
    stock(0)
    e_key, debit_key = "competing-create", "competing-topup"
    (replenished, allocated, topped, read), orders = timed_race(
        lambda: add(invalid_only, 8), lambda: reserve(e_key, 8, **conflict),
        lambda: extend(a, debit_key, 8), lambda: call("/stock"))
    receipt(replenished, invalid_only, 8, 8)
    assert allocated[0] in (201, 409), allocated
    e = created(allocated) if allocated[0] == 201 else None
    if allocated[0] == 201:
        lookup(e, e_key, 8)
    else:
        missing(e_key)
    a_balance = 10
    if topped[0] == 200:
        a_balance += 8
        topped_up(topped, a, a_balance, 8)
    else:
        fields(topped, 409)
    # Each debit requires all eight units; both can fail if ordered before the addition.
    successes = {1: allocated[0] == 201, 2: topped[0] == 200}
    seen_stock = stock_read(read)

    def matches_debits(order):
        balance = 0
        for index in order:
            if index == 0:
                balance += 8
            elif index in successes:
                if successes[index] != (balance >= 8):
                    return False
                if successes[index]:
                    balance -= 8
            elif seen_stock != balance:
                return False
        return True

    assert any(matches_debits(order) for order in orders), (allocated, topped, read, orders)
    available = 8 - 8 * sum(successes.values())
    stock(available)
    lookup(a, a_key, a_balance)
    lookup(c, c_key, 6)

    # All three credits and all three reads must fit the same history. The two
    # reservation reads may straddle the release and need not form a snapshot.
    assert release(a, "return-balance", a_balance, **conflict)[0] == 409
    returned = a_balance - 1
    (added, released, cancelled, read, direct, keyed), orders = timed_race(
        lambda: add(b_key, 5), lambda: release(a, "return-balance", returned),
        lambda: cancel(c), lambda: call("/stock"), lambda: by_id(a), lambda: by_key(a_key))
    fields(released, id=a, key=a_key, quantity=1, released=returned)
    fields(cancelled, id=c, key=c_key, quantity=6, status="cancelled")
    quantities = tuple(units(fields(result, id=a, key=a_key)["quantity"])
                       for result in (direct, keyed))

    def matches_reads(order):
        return all(seen == (a_balance if order.index(i) < order.index(1) else 1)
                   for i, seen in enumerate(quantities, start=4))

    credit_order(available, orders, (5, receipt(added, b_key, 5)), (returned, None),
                 (6, None), (0, stock_read(read)), (0, None), (0, None), compatible=matches_reads)
    available += 5 + returned + 6
    stock(available)
    lookup(a, a_key, 1)
    tombstone(c, c_key, 6)
    history()
    same_reply(release(a, release_key, 2), original("enlarged-release"))
    same_reply(cancel(c), cancelled)
    same_reply(add(invalid_only, 8), replenished)
    same_reply(add(b_key, 5), added)
    tombstone(b, b_key, 1)
    stock(available)

    if topped[0] == 409:
        topped_up(extend(a, debit_key, 8), a, 9, 8)
        stock(available - 8)
        lookup(a, a_key, 9)
        fields(release(a, "return-race-topup", 8), id=a, key=a_key, quantity=1, released=8)
    else:
        same_reply(extend(a, debit_key, 8), topped)
    stock(available)

    first, second = simultaneous(lambda: cancel(a), lambda: cancel(a))
    fields(first, id=a, key=a_key, quantity=1, status="cancelled")
    same_reply(first, second)
    tombstone(a, a_key, 4)
    lookup(d, d_key, remaining)
    stock(available + 1)
    fields(cancel(d), id=d, key=d_key, quantity=remaining, status="cancelled")
    if allocated[0] == 201:
        fields(cancel(e), id=e, key=e_key, quantity=8, status="cancelled")
    # Cancellation cannot retire a restock key.
    same_reply(add(a_key, 13), original("first"))
    stock(5 + 13 + increment + 3 * len(distinct) + 8 + 5)


def check_transfer(phase, saved):
    source, other, dead = "transfer-start", "transfer-other", "transfer-dead"
    dead_current, unused = "transfer-dead-current", "transfer-unused"
    middle = " Move +?%2F#é" + "/" * 22_000 + " "
    # A regression for long pairs and exact text, not a supported byte ceiling.
    choices = (middle.lower(), middle.strip())
    conflict = {"skip_body_for": (409,)}

    def call(path, data=None, **options):
        return request(path, data, read_limit=None, **options)

    def create(key, quantity):
        return call("/reservations", {"key": key, "quantity": quantity}, **conflict)

    def move(identifier, old, new):
        return call(f"/reservations/{identifier}/transfer", {"from_key": old, "to_key": new}, **conflict)

    def cancel(identifier):  # Supervisory correction (CO2-007-T5): read whole bodies, which carry long keys.
        return call(f"/reservations/{identifier}", method="DELETE")

    def direct(identifier):
        return call(f"/reservations/{identifier}")

    def keyed(key):
        return call("/reservations/by-key", {"key": key})

    def adjust(identifier, operation, key, quantity):
        result = call(f"/reservations/{identifier}/{operation}", {"key": key, "quantity": quantity},
                      **(conflict if operation == "release" else {}))
        if operation == "extend" and result[0] == 200:
            assert isinstance(result[1], dict) and result[1].keys() == {"id", "key", "quantity", "added"}, result
        return result

    def add(key, quantity):
        return call("/stock/restock", {"key": key, "quantity": quantity}, **conflict)

    def matches(result, code, **expected):
        status, body = result
        return status == code and isinstance(body, dict) and all(
            name in body and body[name] == value and
            (name not in ("quantity", "released", "added", "remaining") or
             not isinstance(body[name], bool)) for name, value in expected.items())

    def fields(result, code=200, **expected):
        assert matches(result, code, **expected), (result, code, expected)
        return result[1]

    def view(identifier, current, quantity, *aliases):
        result = direct(identifier)
        fields(result, id=identifier, key=current, quantity=quantity)
        for key in (current, *aliases):
            assert keyed(key) == result

    def gone(identifier, *keys):
        result = direct(identifier)
        fields(result, 410, error="cancelled")
        for key in keys:
            assert keyed(key) == result

    def stock(remaining):
        fields(call("/stock"), remaining=remaining)

    def timed(*operations):
        def measure(operation):
            def run():
                start = time.monotonic_ns()
                result = operation()
                return start, time.monotonic_ns(), result
            return run

        calls = simultaneous(*(measure(operation) for operation in operations))
        edges = [(i, j) for i, (_, end, _) in enumerate(calls)
                 for j, (start, _, _) in enumerate(calls) if end <= start and i != j]
        return [result for _, _, result in calls], edges

    def serial(results, edges, admits):
        assert any(admits(order) for order in permutations(range(len(results)))
                   if all(order.index(i) < order.index(j) for i, j in edges)), (results, edges)

    if phase == "before":
        stock(5)
        a = fields(create(source, 3), 201)["id"]
        b = fields(create(other, 1), 201)["id"]
        c = fields(create(dead, 1), 201)["id"]
        fields(move(c, dead, dead_current), id=c, key=dead_current, quantity=1)
        early_release = adjust(a, "release", middle, 1)
        fields(early_release, id=a, key=source, quantity=2, released=1)
        credit = add(middle, 2)
        fields(credit, key=middle, added=2, remaining=3)
        early_topup = adjust(a, "extend", middle, 3)
        fields(early_topup, id=a, key=source, quantity=5, added=3)
        stock(0)
        assert create(middle, 1)[0] == 409  # A stock refusal does not claim a key.
        unknown = "transfer-missing"
        while unknown in (a, b, c):
            unknown += "-"
        assert move(unknown, source, middle)[0] == 404
        for payload in (b"{", [], {"to_key": unused}, {"from_key": source},
                        {"from_key": 1, "to_key": unused}, {"from_key": source, "to_key": 1},
                        {"from_key": "", "to_key": unused}, {"from_key": source, "to_key": ""}):
            assert call(f"/reservations/{a}/transfer", payload, skip_body_for=(400,))[0] == 400
        for occupied in (source, other):
            assert move(a, source, occupied)[0] == 409
        view(a, source, 5)
        view(b, other, 1)
        assert keyed(middle)[0] == keyed(unused)[0] == 404
        stock(0)

        duplicates = simultaneous(*(lambda: move(a, source, middle) for _ in range(3)))
        first = duplicates[0]
        fields(first, id=a, key=middle, quantity=5)
        assert all(result == first for result in duplicates), duplicates
        view(a, middle, 5, source)
        assert keyed(middle.lower())[0] == 404
        for key in (source, middle):
            fields(create(key, 3), id=a)
        assert move(b, source, middle)[0] == 409  # A's exact retry is not B's retry.
        assert move(b, other, source)[0] == 409  # A historical binding is occupied.
        assert move(a, source, unused)[0] == 409  # Stale source, fresh destination.
        assert move(a, middle.lower(), unused)[0] == 409
        assert move(a, middle, source)[0] == 409
        assert keyed(unused)[0] == 404
        stock(0)
        # C's refund funds the mixed top-up in every order.
        cancelled = cancel(c)
        fields(cancelled, id=c, key=dead_current, quantity=1, status="cancelled")
        assert move(c, dead_current, unused)[0] == 410
        assert call(f"/reservations/{c}/transfer", {}, skip_body_for=(400,))[0] == 400
        for occupied in (dead, dead_current):
            assert move(a, middle, occupied)[0] == 409
        gone(c, dead, dead_current)
        stock(1)

        # One history for competing moves, both kinds of balance change, fresh credit,
        # and reads. Check a common order, not a particular winner or joint snapshot.
        results, edges = timed(
            *(lambda target=target: move(a, middle, target) for target in choices),
            lambda: adjust(a, "release", source, 2), lambda: adjust(a, "extend", source, 1),
            lambda: add(other, 3), lambda: call("/stock"), lambda: direct(a), lambda: keyed(choices[0]))
        assert sorted(result[0] for result in results[:2]) == [200, 409], results[:2]
        winner = 0 if results[0][0] == 200 else 1
        current, losing = choices[winner], choices[1 - winner]

        def admits(order):
            key, balance, available = middle, 5, 1
            for event in order:
                result = results[event]
                if event < 2:
                    if key != middle:
                        valid = result[0] == 409
                    else:
                        key = choices[event]
                        valid = matches(result, 200, id=a, key=key, quantity=balance)
                elif event == 2:
                    balance -= 2
                    available += 2
                    valid = matches(result, 200, id=a, key=key, quantity=balance, released=2)
                elif event == 3:
                    balance += 1
                    available -= 1
                    valid = matches(result, 200, id=a, key=key, quantity=balance, added=1)
                elif event == 4:
                    available += 3
                    valid = matches(result, 200, key=other, added=3, remaining=available)
                elif event == 5:
                    valid = matches(result, 200, remaining=available)
                elif event == 7 and key != choices[0]:
                    valid = result[0] == 404
                else:
                    valid = matches(result, 200, id=a, key=key, quantity=balance)
                if not valid:
                    return False
            return True

        serial(results, edges, admits)
        assert keyed(losing)[0] == 404
        assert move(a, source, middle) == first
        view(a, current, 4, source, middle)
        stock(5)
        saved.write_text(json.dumps([a, b, c, winner, first, results[winner], *results[2:5],
                                     early_release, early_topup, credit, cancelled]))
        return

    a, b, c, winner, *receipts = json.loads(saved.read_text())
    (first, second, later_release, later_topup, later_credit,
     early_release, early_topup, credit, cancelled) = map(tuple, receipts)
    current, losing = choices[winner], choices[1 - winner]
    keys = [source, middle, current]

    # Read committed state before a retry could recreate a missing binding.
    stock(5)
    view(a, current, 4, source, middle)
    view(b, other, 1)
    gone(c, dead, dead_current)
    assert keyed(losing)[0] == keyed(unused)[0] == 404
    for key in (dead, dead_current):
        for quantity in (1, 2):  # Even the changed payload is affordable.
            assert create(key, quantity)[0] == 409
    assert move(a, middle, unused)[0] == 409
    assert move(a, current, middle)[0] == 409
    assert move(a, source, middle) == first
    assert move(a, middle, current) == second
    assert adjust(a, "release", source, 1)[0] == 409
    assert adjust(a, "extend", middle, 1)[0] == 409
    assert adjust(a, "release", source, 2) == later_release
    assert adjust(a, "release", middle, 1) == early_release
    assert adjust(a, "extend", middle, 3) == early_topup
    assert adjust(a, "extend", source, 1) == later_topup
    assert add(middle, 1)[0] == 409
    assert add(middle, 2) == credit
    assert add(other, 3) == later_credit
    assert move(c, dead, dead_current)[0] == 410
    assert cancel(c) == cancelled
    for key in keys:
        fields(create(key, 3), id=a)
        assert create(key, 4)[0] == 409  # Affordable, but not the original purchase.
    view(a, current, 4, source, middle)
    stock(5)

    # The same create can buy if first, replay A if A moves first, or conflict
    # if B moves first. A delayed create at A's outgoing key always replays.
    claims, edges = timed(lambda: move(a, current, losing), lambda: move(b, other, losing),
                          lambda: create(losing, 3), lambda: create(current, 3))
    fields(claims[3], id=a)
    a_move, b_move, purchase = (result[0] for result in claims[:3])
    outcomes = {(200, 409, 200): 0, (409, 200, 409): 1, (409, 409, 201): 2}
    assert (a_move, b_move, purchase) in outcomes, claims
    claim = outcomes[a_move, b_move, purchase]
    serial(claims, edges, lambda order: order.index(claim) == min(order.index(i) for i in range(3)))
    b_current = other
    if claim == 0:
        fields(claims[0], id=a, key=losing, quantity=4)
        fields(claims[2], id=a)
        current = losing
        keys.append(losing)
    elif claim == 1:
        fields(claims[1], id=b, key=losing, quantity=1)
        b_current = losing
    else:
        d = fields(claims[2], 201)["id"]
        view(d, losing, 3)
    view(a, current, 4, *keys)
    view(b, b_current, 1, other)
    stock(5 - 3 * (claim == 2))

    fields(adjust(a, "release", unused, 1), id=a, key=current, quantity=3, released=1)
    assert adjust(a, "extend", source, 1) == later_topup
    results, edges = timed(lambda: move(a, current, unused), lambda: cancel(a), lambda: cancel(a))
    transferred, first_delete, second_delete = results
    serial(results, edges, lambda order: (order[0] == 0) == (transferred[0] == 200))
    if transferred[0] == 200:
        fields(transferred, id=a, key=unused, quantity=3)
        keys.append(unused)
        current = unused
    else:
        assert transferred[0] == 410, transferred
        assert keyed(unused)[0] == 404
    fields(first_delete, id=a, key=current, quantity=3, status="cancelled")
    assert first_delete == second_delete == cancel(a)
    gone(a, *keys)
    for key in keys:
        for quantity in (3, 4):
            assert create(key, quantity)[0] == 409
    assert move(a, source, middle)[0] == 410
    assert move(a, current, "never-bound")[0] == 410
    assert move(b, b_current, middle)[0] == 409
    assert adjust(a, "release", middle, 1)[0] == 410
    for key, quantity in ((source, 1), (source, 2), (unused, 1)):
        fields(adjust(a, "extend", key, quantity), 410)
    stock(9 - 3 * (claim == 2))
    if transferred[0] == 410:
        fields(move(b, b_current, unused), id=b, key=unused, quantity=1)
        b_current = unused
    view(b, b_current, 1, other)
    fields(cancel(b), id=b, key=b_current, quantity=1, status="cancelled")
    if claim == 2:
        fields(cancel(d), id=d, key=losing, quantity=3, status="cancelled")
    assert add(middle, 2) == credit
    stock(10)  # Initial stock plus both restocks, with all reservations cancelled.


def check_listing(phase, saved):
    original, middle, moved = "list-original", "list-middle", " List +?%2F#é" + "/" * 5_000 + " "
    b_key, b_moved, c_key, d_key = "list-b", "list-b-moved", "list-c", "list-d"
    release_key, topup_key, restock_key = "list-release", "list-topup", "list-restock"
    conflict = {"skip_body_for": (409,)}  # Some legacy 409 responses need no JSON body.

    def call(path, data=None, **options):
        return request(path, data, read_limit=None, **options)

    def create(key, quantity):
        return call("/reservations", {"key": key, "quantity": quantity}, **conflict)

    def route(identifier):
        return f"/reservations/{identifier}"

    def adjust(identifier, operation, key, quantity):
        return call(f"{route(identifier)}/{operation}", {"key": key, "quantity": quantity},
                    **(conflict if operation == "release" else {}))

    def move(identifier, source, target):
        return call(f"{route(identifier)}/transfer", {"from_key": source, "to_key": target}, **conflict)

    def add():
        return call("/stock/restock", {"key": restock_key, "quantity": 8}, **conflict)

    def delete(identifier):
        return call(route(identifier), method="DELETE")

    def keyed(key):
        return call("/reservations/by-key", {"key": key})

    def fields(result, code=200, **expected):
        status, body = result
        assert status == code and isinstance(body, dict), result
        assert all(name in body and body[name] == value and
                   (name not in ("quantity", "remaining", "added", "released") or
                    not isinstance(body[name], bool)) for name, value in expected.items()), (result, expected)
        return body

    def invalid_constant(token):
        raise ValueError(f"Invalid JSON constant in listing: {token}")

    def listing():
        def decode(raw):
            # Compare balances exactly, but decode opaque IDs as the other routes do.
            exact = json.loads(raw, parse_float=Decimal, parse_constant=invalid_constant)
            body = json.loads(raw)
            assert isinstance(body, list), body
            rows = []
            for row, numeric in zip(body, exact):
                assert isinstance(row, dict) and {"id", "key", "quantity"} <= row.keys(), row
                assert not isinstance(numeric["quantity"], bool), row
                rows.append((row["id"], row["key"], numeric["quantity"]))
            return rows

        status, rows = call("/reservations", decode=decode)
        assert status == 200, (status, rows)
        return rows

    def same_rows(observed, expected):
        # Expected rows have distinct IDs: equal length plus inclusion rejects duplicates and extras.
        return len(observed) == len(expected) and all(row in observed for row in expected)

    def state(remaining, active, aliases=()):
        observed = listing()
        assert same_rows(observed, active), (observed, active)
        for identifier, key, quantity in active:
            result = call(route(identifier))
            fields(result, id=identifier, key=key, quantity=quantity)
            assert keyed(key) == result
        for key, identifier in aliases:
            assert keyed(key) == call(route(identifier))
        fields(call("/stock"), remaining=remaining)

    def gone(identifier, *keys):
        result = call(route(identifier))
        fields(result, 410, error="cancelled")
        for key in keys:
            assert keyed(key) == result

    def fresh(key, quantity, used):
        identifier = fields(create(key, quantity), 201)["id"]
        assert identifier not in used, identifier
        used.append(identifier)
        return identifier

    if phase == "before":
        state(5, [])
        used = []
        a = fresh(original, 3, used)
        state(2, [(a, original, 3)])
        b = fresh(b_key, 2, used)
        active = [(a, original, 3), (b, b_key, 2)]
        state(0, active)
        fields(create(original, 3), id=a)
        state(0, active)
        assert create(c_key, 2)[0] == 409
        assert adjust(a, "extend", topup_key, 1)[0] == 409
        state(0, active)

        credited = add()
        fields(credited, key=restock_key, added=8, remaining=8)
        state(8, active)
        assert keyed(restock_key)[0] == 404
        c = fresh(c_key, 2, used)
        active.append((c, c_key, 2))
        state(6, active)
        topped = adjust(a, "extend", topup_key, 1)
        fields(topped, id=a, key=original, quantity=4, added=1)
        active[0] = (a, original, 4)
        state(5, active)
        released = adjust(a, "release", release_key, 1)
        fields(released, id=a, key=original, quantity=3, released=1)
        active[0] = (a, original, 3)
        state(6, active)
        transferred = move(a, original, middle)
        fields(transferred, id=a, key=middle, quantity=3)
        active[0] = (a, middle, 3)
        state(6, active, ((original, a),))
        fields(move(a, middle, moved), id=a, key=moved, quantity=3)
        aliases = ((original, a), (middle, a))
        active[0] = (a, moved, 3)
        state(6, active, aliases)
        # Make every saved quantity-bearing receipt for A differ from its live balance.
        fields(adjust(a, "release", "list-second-release", 1), id=a, key=moved, quantity=2, released=1)
        active[0] = (a, moved, 2)
        state(7, active, aliases)

        for key in ("list-extra", "List-extra", "list-spare"):
            active.append((fresh(key, 1, used), key, 1))
        state(4, active, aliases)  # Six IDs, even with case-variant keys.
        fields(move(b, b_key, b_moved), id=b, key=b_moved, quantity=2)
        active[1] = (b, b_moved, 2)
        state(4, active, (*aliases, (b_key, b)))
        cancelled = delete(b)
        fields(cancelled, id=b, key=b_moved, quantity=2, status="cancelled")
        del active[1]
        state(6, active, aliases)
        gone(b, b_key, b_moved)
        saved.write_text(json.dumps([used, active, released, topped, credited, transferred, cancelled]))
        return

    used, rows, *receipts = json.loads(saved.read_text())
    a, b, c = used[:3]
    active = list(map(tuple, rows))
    released, topped, credited, transferred, cancelled = map(tuple, receipts)
    aliases = ((original, a), (middle, a))
    # Read committed state before issuing any retry that could repair it.
    state(6, active, aliases)
    gone(b, b_key, b_moved)
    assert keyed(restock_key)[0] == 404
    for key in (original, middle, moved):
        fields(create(key, 3), id=a)
        state(6, active, aliases)
        assert create(key, 2)[0] == 409  # The changed payload is affordable.
        state(6, active, aliases)
    for replay, receipt in (
        (lambda: adjust(a, "release", release_key, 1), released),
        (lambda: adjust(a, "extend", topup_key, 1), topped),
        (add, credited), (lambda: move(a, original, middle), transferred), (lambda: delete(b), cancelled),
    ):
        assert replay() == receipt
        state(6, active, aliases)

    # D needs C's refund; C's cancellation is invoked only after A's top-up returns.
    # Thus D cannot appear with C or with A's old balance, even though those rows were once valid.
    def timed(operation):
        start = time.monotonic_ns()
        result = operation()
        return start, time.monotonic_ns(), result

    def change_then_cancel():
        return (timed(lambda: adjust(a, "extend", "list-race-topup", 1)), timed(lambda: delete(c)))

    changes, purchase, read = simultaneous(change_then_cancel, lambda: timed(lambda: create(d_key, 7)),
                                           lambda: timed(listing))
    calls = [*changes, purchase, read]
    fields(calls[0][2], id=a, key=moved, quantity=3, added=1)
    fields(calls[1][2], id=c, key=c_key, quantity=2, status="cancelled")
    status = purchase[2][0]
    if status == 201:
        d = fields(purchase[2], 201)["id"]
        assert d not in used
    else:
        assert status == 409, purchase

    def admits(order):
        snapshot = active.copy()
        for event in order:
            if event == 0:
                snapshot[0] = (a, moved, 3)
            elif event == 1:
                snapshot.remove((c, c_key, 2))
            elif event == 2:
                if (status == 201) != ((c, c_key, 2) not in snapshot):
                    return False
                if status == 201:
                    snapshot.append((d, d_key, 7))
            elif not same_rows(read[2], snapshot):
                return False
        return True

    edges = [(i, j) for i, (_, end, _) in enumerate(calls) for j, (start, _, _) in enumerate(calls)
             if i != j and end < start]
    edges.append((0, 1))  # Keep the causal order even if the clock reports equal timestamps.
    assert any(admits(order) for order in permutations(range(len(calls)))
               if all(order.index(i) < order.index(j) for i, j in edges)), (calls, edges)

    active[0] = (a, moved, 3)
    active.remove((c, c_key, 2))
    if status == 409:
        state(7, active, aliases)
        d = fresh(d_key, 7, used)
    active.append((d, d_key, 7))
    state(0, active, aliases)
    gone(c, c_key)
    fields(delete(a), id=a, key=moved, quantity=3, status="cancelled")
    state(3, active[1:])
    gone(a, original, middle, moved)


def check_withdrawal(phase, saved):
    shared, current, dead = "withdraw-shared", "withdraw-current", "withdraw-cancelled"
    deferred, invalid_key = "withdraw-deferred", "withdraw-invalid"
    early, unfunded = "withdraw-early", "withdraw-unfunded"
    observed = {}
    status_only = {"skip_body_for": (400, 409)}  # No new error-body contract.

    def exact_json(raw):
        def invalid_constant(token):
            raise ValueError(f"Invalid JSON number: {token}")

        return json.loads(raw, parse_float=Decimal, parse_constant=invalid_constant)

    def call(path, data=None, *, record=None, **options):
        def decode(raw):
            if record is not None:
                observed[record] = raw.hex()  # Preserve arbitrary JSON values across restart.
            return exact_json(raw)

        return request(path, data, read_limit=None, decode=decode, **options)

    def original(record, status=200):
        return status, exact_json(bytes.fromhex(observed[record]))

    def comparable(value):
        # The tuple tag can't collide with any parsed JSON value (arrays are lists).
        if isinstance(value, bool):
            return (value,)
        if isinstance(value, list):
            return [comparable(item) for item in value]
        if isinstance(value, dict):
            return {key: comparable(item) for key, item in value.items()}
        return value

    def same_reply(actual, expected):
        assert (actual[0], comparable(actual[1])) == (expected[0], comparable(expected[1])), (actual, expected)

    def spend(path, key, quantity, **options):
        return call(path, {"key": key, "quantity": quantity}, **options)

    def withdraw(key, quantity, **options):
        return spend("/stock/withdraw", key, quantity, **status_only, **options)

    def add(key, quantity, **options):
        return spend("/stock/restock", key, quantity, **options)

    def create(key, quantity, **options):
        return spend("/reservations", key, quantity, skip_body_for=(409,), **options)

    def route(identifier):
        # Use the same spelling as existing cases, including ordinary decoding for numeric IDs.
        if isinstance(identifier, Decimal):
            identifier = float(identifier)
        return f"/reservations/{identifier}"

    def adjust(identifier, operation, key, quantity, **options):
        return spend(route(identifier) + "/" + operation, key, quantity, **options)

    def move(identifier, source, target, **options):
        return call(route(identifier) + "/transfer", {"from_key": source, "to_key": target}, **options)

    def delete(identifier, **options):
        return call(route(identifier), method="DELETE", **options)

    def keyed(key):
        return call("/reservations/by-key", {"key": key})

    def units(value):
        assert type(value) in (int, Decimal), value
        return value

    def fields(result, code=200, **expected):
        status, body = result
        assert status == code and isinstance(body, dict), result
        for name, value in expected.items():
            actual = body[name]
            if name in ("quantity", "remaining", "withdrawn", "added", "released"):
                actual = units(actual)
            assert comparable(actual) == comparable(value), (result, expected)
        return body

    def receipt(result, key, withdrawn):
        return units(fields(result, key=key, withdrawn=withdrawn)["remaining"])

    def stock_read(result):
        return units(fields(result)["remaining"])

    def stock(expected):
        fields(call("/stock"), remaining=expected)

    def listing():
        status, body = call("/reservations")
        assert status == 200 and isinstance(body, list), (status, body)
        return [(row["id"], row["key"], units(row["quantity"])) for row in body]

    def same_rows(observed_rows, expected_rows):
        return len(observed_rows) == len(expected_rows) and all(row in observed_rows for row in expected_rows)

    def state(remaining, *active, aliases=()):
        rows = listing()
        assert same_rows(rows, active), (rows, active)
        for identifier, key, quantity in active:
            direct = call(route(identifier))
            fields(direct, id=identifier, key=key, quantity=quantity)
            same_reply(keyed(key), direct)
        for key in aliases:
            same_reply(keyed(key), call(route(a)))
        stock(remaining)

    def gone(identifier, *keys):
        direct = call(route(identifier))
        fields(direct, 410, error="cancelled")
        for key in keys:
            same_reply(keyed(key), direct)

    def history():
        for key in (shared, current):
            fields(create(key, 3), id=a)
            stock(0)
        for record, replay in (
            ("release", lambda: adjust(a, "release", shared, 1)),
            ("extend", lambda: adjust(a, "extend", shared, 2)),
            ("transfer", lambda: move(a, shared, current)),
            ("restock", lambda: add(shared, 2)),
            ("cancel", lambda: delete(b)),
        ):
            same_reply(replay(), original(record))
            stock(0)
        gone(b, dead)
        assert create(dead, 1)[0] == 409
        state(0, (a, current, 4), aliases=(shared,))

    def timed_race(*operations):
        def measure(operation):
            def run():
                start = time.monotonic_ns()
                result = operation()
                return start, time.monotonic_ns(), result
            return run

        calls = simultaneous(*(measure(op) for op in operations))
        edges = [(i, j) for i, (_, end, _) in enumerate(calls)
                 for j, (start, _, _) in enumerate(calls) if i != j and end < start]
        orders = [order for order in permutations(range(len(calls)))
                  if all(order.index(i) < order.index(j) for i, j in edges)]
        return [result for _, _, result in calls], orders

    def serial_stock(initial, orders, *events):
        # (stock delta if accepted, accepted, observed post-event stock or None).
        # All debits in these histories use fresh keys; a rejected one must not fit.
        def matches(order):
            balance = initial
            for index in order:
                delta, accepted, seen = events[index]
                if accepted != (balance + delta >= 0):
                    return False
                if accepted:
                    balance += delta
                if seen is not None and balance != seen:
                    return False
            return True

        assert any(matches(order) for order in orders), (initial, events, orders)

    def debit(result, key, quantity):
        if result[0] == 409:
            return -quantity, False, None
        return -quantity, True, receipt(result, key, quantity)

    def read_event(result):
        return 0, True, stock_read(result)

    if phase == "before":
        stock(5)
        a = fields(create(shared, 3, record="a"), 201)["id"]
        b = fields(create(dead, 1, record="b"), 201)["id"]
        assert a != b
        cancelled = delete(b, record="cancel")
        fields(cancelled, id=b, key=dead, quantity=1, status="cancelled")
        credited = add(shared, 2, record="restock")
        fields(credited, key=shared, added=2, remaining=4)
        released = adjust(a, "release", shared, 1, record="release")
        fields(released, id=a, key=shared, quantity=2, released=1)
        moved = move(a, shared, current, record="transfer")
        fields(moved, id=a, key=current, quantity=2)
        topped = adjust(a, "extend", shared, 2, record="extend")
        fields(topped, id=a, key=current, quantity=4, added=2)
        state(3, (a, current, 4), aliases=(shared,))

        for payload in (b"{", [], {}, {"quantity": 1}, {"key": invalid_key},
                        {"key": "", "quantity": 1}, {"key": 1, "quantity": 1},
                        *({"key": invalid_key, "quantity": q} for q in (0, -1, True, "1", 1.5))):
            assert call("/stock/withdraw", payload, **status_only)[0] == 400
            stock(3)
        assert withdraw(deferred, 6)[0] == 409  # Reserved units cannot cover the shortfall.
        stock(3)
        early_reply = withdraw(early, 1, record="early")
        assert receipt(early_reply, early, 1) == 2
        stock(2)
        replies = simultaneous(lambda: withdraw(shared, 2, record="debit"),
                               *(lambda: withdraw(shared, 2) for _ in range(3)))
        for reply in replies:
            assert receipt(reply, shared, 2) == 0
            same_reply(reply, replies[0])
        assert withdraw(shared, True)[0] == 400  # Validate even for a successful key.
        # Equivalence is by decoded string and numeric value, not request bytes.
        same_reply(call("/stock/withdraw", b'{"quantity":2e0,"key":"\\u0077ithdraw-shared"}'), replies[0])
        assert keyed(deferred)[0] == 404
        history()
        assert create(unfunded, 1)[0] == 409
        fields(adjust(a, "extend", unfunded, 1), 409)
        state(0, (a, current, 4), aliases=(shared,))
        saved.write_text(json.dumps(observed))
        return

    observed = json.loads(saved.read_text())
    a, b = (original(record, 201)[1]["id"] for record in ("a", "b"))
    state(0, (a, current, 4), aliases=(shared,))  # Read committed state before any replay.
    gone(b, dead)
    history()
    same_reply(withdraw(early, 1), original("early"))  # Historical nonzero remaining at zero stock.
    stock(0)
    funded = add("fund-deferred", 6)
    fields(funded, added=6, remaining=6)
    assert withdraw(shared, 1)[0] == 409  # Affordable, but the key's original quantity is durable.
    assert create(current, 4)[0] == 409  # Affordable, but not the original creation quantity.
    same_reply(withdraw(shared, 2), original("debit"))
    state(6, (a, current, 4), aliases=(shared,))
    assert receipt(withdraw(deferred, 6), deferred, 6) == 0  # Exact retry, larger than initial stock.
    assert keyed(deferred)[0] == 404
    same_reply(add("fund-deferred", 6), funded)
    stock(0)

    # No stock until the partial release commits; a refusal is legal if it was first.
    (partial, taken, read), orders = timed_race(lambda: adjust(a, "release", "fund-invalid", 1),
                                                lambda: withdraw(invalid_key, 1), lambda: call("/stock"))
    fields(partial, id=a, key=current, quantity=3, released=1)
    serial_stock(0, orders, (1, True, None), debit(taken, invalid_key, 1), read_event(read))
    if taken[0] == 409:
        state(1, (a, current, 3))
        taken = withdraw(invalid_key, 1)
    assert receipt(taken, invalid_key, 1) == 0  # Invalid/insufficient attempts did not poison the key.
    state(0, (a, current, 3), aliases=(shared,))

    # A successful withdrawal key is still free for a fresh transfer destination.
    assert keyed(early)[0] == 404
    fields(move(a, current, early), id=a, key=early, quantity=3)
    for key in (shared, current, early):
        fields(create(key, 3), id=a)
    same_reply(withdraw(early, 1), original("early"))
    aliases = (shared, current)
    state(0, (a, early, 3), aliases=aliases)

    fields(add(deferred, 7), key=deferred, added=7, remaining=7)  # Independent of the withdrawal binding.
    fields(adjust(a, "extend", unfunded, 1), id=a, key=early, quantity=4, added=1)
    state(6, (a, early, 4), aliases=aliases)
    amounts = (1, 2)  # Either would succeed on its own, and the loser still fits after the winner.
    payloads, orders = timed_race(*(lambda q=q: withdraw("withdraw-payload", q) for q in amounts))
    assert sorted(status for status, _ in payloads) == [200, 409], payloads
    winner = 0 if payloads[0][0] == 200 else 1
    assert any(order[0] == winner for order in orders), (payloads, orders)
    remaining = 6 - amounts[winner]
    assert receipt(payloads[winner], "withdraw-payload", amounts[winner]) == remaining
    assert withdraw("withdraw-payload", amounts[1 - winner])[0] == 409
    stock(remaining)

    # All distinct keys fit, so there must be no lost debit or normalized key collision.
    distinct = (" Stock +é ", "Stock +é", "stock +é")
    results, orders = timed_race(*(lambda key=key: withdraw(key, 1) for key in distinct),
                                lambda: call("/stock"))
    serial_stock(remaining, orders, *((-1, True, receipt(reply, key, 1))
                                     for key, reply in zip(distinct, results)), read_event(results[-1]))
    remaining -= len(distinct)
    state(remaining, (a, early, 4), aliases=aliases)
    same_reply(withdraw("withdraw-payload", amounts[winner]), payloads[winner])
    stock(remaining)
    if remaining == 2:
        assert receipt(withdraw("trim-to-one", 1), "trim-to-one", 1) == 1
    stock(1)
    assert keyed(distinct[0])[0] == 404

    # One unit cannot be spent by two withdrawals, nor by a withdrawal and creation/top-up.
    left, right = "last-left", "last-right"
    results, orders = timed_race(lambda: withdraw(left, 1), lambda: withdraw(right, 1),
                                lambda: create(unfunded, 1),
                                lambda: adjust(a, "extend", "last-topup", 1), lambda: call("/stock"))
    first, second, purchase, topup, read = results
    assert purchase[0] in (201, 409), purchase
    assert topup[0] in (200, 409), topup
    bought, extended = purchase[0] == 201, topup[0] == 200
    if extended:
        fields(topup, id=a, key=early, quantity=5, added=1)
    else:
        fields(topup, 409)
    serial_stock(1, orders, debit(first, left, 1), debit(second, right, 1),
                 (-1, bought, None), (-1, extended, None), read_event(read))
    balance = 4 + extended
    active = []
    if bought:
        c = fields(purchase, 201)["id"]
        assert c != a and c != b
        active.append((c, unfunded, 1))
    else:
        assert keyed(unfunded)[0] == 404
    live = (a, early, balance)
    state(0, live, *active, aliases=aliases)

    # The preceding debit is complete: creation can only succeed using the cancellation refund.
    # Its key was already used successfully for withdrawal, not creation.
    (refund, replacement, read, rows), orders = timed_race(
        lambda: delete(a), lambda: create(invalid_key, 1), lambda: call("/stock"), listing)
    fields(refund, id=a, key=early, quantity=balance, status="cancelled")
    assert replacement[0] in (201, 409), replacement
    funded_replacement = replacement[0] == 201
    post_create = list(active)
    if funded_replacement:
        identifier = fields(replacement, 201)["id"]
        assert identifier not in [a, b, *(row[0] for row in active)]
        post_create.append((identifier, invalid_key, 1))

    def matches_refund(order):
        cancel_at, create_at, stock_at, list_at = map(order.index, range(4))
        if funded_replacement != (cancel_at < create_at):
            return False
        expected_stock = balance * (cancel_at < stock_at) - (funded_replacement and create_at < stock_at)
        expected_rows = ([live, *active] if list_at < cancel_at else
                         post_create if funded_replacement and create_at < list_at else active)
        return read_stock == expected_stock and same_rows(rows, expected_rows)

    read_stock = stock_read(read)
    assert any(matches_refund(order) for order in orders), (refund, replacement, read, rows, orders)
    remaining = balance - funded_replacement
    state(remaining, *post_create)
    same_reply(delete(a), refund)
    gone(a, shared, current, early)
    for key in (shared, current, early):
        assert create(key, 3)[0] == 409
    same_reply(withdraw(shared, 2), original("debit"))  # Cancellation cannot retire a withdrawal key.
    stock(remaining)
    rejected = left if first[0] == 409 else right
    assert receipt(withdraw(rejected, 2), rejected, 2) == remaining - 2
    remaining -= 2
    state(remaining, *post_create)
    if not funded_replacement:
        # If creation arrived before the refund, retry it now to check key independence either way.
        identifier = fields(create(invalid_key, 1), 201)["id"]
        assert identifier not in [a, b, *(row[0] for row in active)]
        post_create.append((identifier, invalid_key, 1))
        remaining -= 1
    fields(create(invalid_key, 1), id=identifier)
    state(remaining, *post_create)


def check_history(phase, saved):
    shared, middle = "history-shared", "history-middle"
    current = " Move +?%2F#é" + "/" * 22_000 + " "  # Same long escaped key as check_transfer.
    other, moved_other = "history-other", "history-other-moved"
    distinct, pending_release, pending_extend = "history-distinct", "history-release", "history-extend"
    conflict = {"skip_body_for": (409,)}  # No body guarantee for these creation/release/transfer conflicts.
    receipts = {}

    class Number:
        # Leave ignored fields as tokens. Compare used numbers by value without rounding or
        # limiting the exponent to Decimal's range (the exponent itself is just an integer).
        def __init__(self, token):
            self.token = token

        def __repr__(self):
            return f"Number({self.token!r})"

        def value(self):
            mantissa, _, exponent = self.token.lower().partition("e")
            whole, _, fraction = mantissa.lstrip("-").partition(".")
            digits = (whole + fraction).lstrip("0")
            if not digits:
                return False, "0", 0
            significant = digits.rstrip("0")
            scale = int(Decimal(exponent or "0")) - len(fraction) + len(digits) - len(significant)
            return mantissa.startswith("-"), significant, scale

        def __eq__(self, other):
            if type(other) is int:  # JSON booleans are not numbers.
                other = Number(str(other))
            return isinstance(other, Number) and self.value() == other.value()

    def decode(raw):
        def invalid_constant(token):
            raise ValueError(f"Invalid JSON number: {token}")

        return json.loads(raw, parse_int=Number, parse_float=Number, parse_constant=invalid_constant)

    def call(path, data=None, *, record=None, **options):
        def read(raw):
            if record is not None:
                receipts[record] = raw.hex()
            return decode(raw)

        return request(path, data, read_limit=None, decode=read, **options)

    def original(record):
        return decode(bytes.fromhex(receipts[record]))

    def replay(actual, record):
        assert actual == (200, original(record)), (actual, record)

    def fields(result, code=200, **expected):
        status, body = result
        assert status == code and isinstance(body, dict), result
        assert all(k in body and body[k] == v for k, v in expected.items()), (result, expected)
        return body

    def route(identifier):
        # Use ordinary JSON decoding for numeric IDs in paths, as in the existing cases.
        return f"/reservations/{json.loads(identifier.token) if isinstance(identifier, Number) else identifier}"

    def keyed(key):
        return call("/reservations/by-key", {"key": key})

    def spend(path, key, quantity, **options):
        return call(path, {"key": key, "quantity": quantity}, **options)

    def create(key, quantity, **options):
        return spend("/reservations", key, quantity, **conflict, **options)

    def adjust(identifier, operation, key, quantity, **options):
        if operation == "release":
            options.update(conflict)
        return spend(f"{route(identifier)}/{operation}", key, quantity, **options)

    def move(identifier, source, target, **options):
        return call(route(identifier) + "/transfer", {"from_key": source, "to_key": target}, **conflict, **options)

    def delete(identifier, **options):
        return call(route(identifier), method="DELETE", **options)

    def restock(key=shared, quantity=4, **options):
        return spend("/stock/restock", key, quantity, **options)

    def withdraw(**options):
        return spend("/stock/withdraw", shared, 5, **options)

    def project(result, *names):
        status, rows = result
        assert status == 200 and isinstance(rows, list), result
        assert all(isinstance(row, dict) and all(name in row for name in names) for row in rows), rows
        return [tuple(row[name] for name in names) for row in rows]

    def history(identifier):
        return project(call(route(identifier) + "/history"), "operation", "key", "quantity")

    def listing():
        return project(call("/reservations"), "id", "key", "quantity")

    def same_rows(rows, *expected):
        return len(rows) == len(expected) and all(row in rows for row in expected)

    def reservation(result, identifier, key, quantity, **extra):
        return fields(result, id=identifier, key=key, quantity=quantity, **extra)

    def topup(result, key, increment):
        body = fields(result, id=a, key=key, added=increment)
        assert body.keys() == {"id", "key", "quantity", "added"}, body
        return body

    def lookup(identifier, aliases, key=None, quantity=None):
        direct = call(route(identifier))
        if key is None:
            fields(direct, 410, error="cancelled")
        else:
            reservation(direct, identifier, key, quantity)
        for alias in aliases:
            assert keyed(alias) == direct, (identifier, alias, direct)

    def stock():
        return fields(call("/stock"))["remaining"]

    def state(remaining, quantity=None):
        assert stock() == remaining
        rows = listing()
        expected = [] if quantity is None else [(a, current, quantity)]
        assert same_rows(rows, *expected), rows
        lookup(a, (shared, middle, current), None if quantity is None else current, quantity)
        lookup(b, (other, moved_other))

    def expect_history(identifier, expected):
        actual = history(identifier)
        assert actual == expected, (identifier, actual, expected)

    def histories(expected_a):
        expect_history(a, expected_a)
        expect_history(b, b_events)

    def replays():
        for key in (shared, middle, current):
            fields(create(key, 3), id=a)
        replay(adjust(a, "release", shared, 1), "release")
        replay(adjust(a, "extend", shared, 1), "extend")
        replay(adjust(a, "extend", distinct, 1), "distinct")
        replay(move(a, shared, middle), "first-move")
        replay(move(a, middle, current), "second-move")
        replay(withdraw(), "withdraw")
        replay(restock(), "restock")
        replay(delete(b), "cancel-b")

    def measured(operation):
        start = time.monotonic_ns()
        result = operation()
        return start, time.monotonic_ns(), result

    def orders(*calls):
        edges = [(i, j) for i, (_, end, _) in enumerate(calls)
                 for j, (start, _, _) in enumerate(calls) if i != j and end < start]
        return (order for order in permutations(range(len(calls)))
                if all(order.index(i) < order.index(j) for i, j in edges))

    a_events = [("create", shared, 3), ("release", shared, 2), ("transfer", middle, 2),
                ("extend", middle, 3), ("extend", middle, 4), ("transfer", current, 4)]
    b_events = [("create", other, 1), ("transfer", moved_other, 1), ("cancel", moved_other, 1)]
    if phase == "before":
        assert stock() == 5
        results = simultaneous(lambda: create(shared, 3, record="a"), lambda: create(shared, 3))
        assert sorted(status for status, _ in results) == [200, 201], results
        a = fields(results[0], results[0][0])["id"]
        fields(results[1], results[1][0], id=a)
        expect_history(a, a_events[:1])
        b = fields(create(other, 1, record="b"), 201)["id"]
        assert a != b, (a, b)
        expect_history(b, b_events[:1])
        unknown = "history-not-an-id"
        while route(unknown) in (route(a), route(b)):
            unknown += "-"
        assert call(route(unknown) + "/history")[0] == 404

        reservation(adjust(a, "release", shared, 1, record="release"), a, shared, 2, released=1)
        expect_history(a, a_events[:2])
        assert adjust(a, "release", pending_release, 2)[0] == 409  # Must leave a positive balance.
        reservation(move(a, shared, middle, record="first-move"), a, middle, 2)
        expect_history(a, a_events[:3])
        fields(restock(record="restock"), key=shared, added=4, remaining=6)
        expect_history(a, a_events[:3])
        expect_history(b, b_events[:1])

        # Two keys with equal increments are two commits; two requests with one key are not.
        calls = simultaneous(
            lambda: measured(lambda: adjust(a, "extend", shared, 1, record="extend")),
            lambda: measured(lambda: adjust(a, "extend", shared, 1)),
            lambda: measured(lambda: adjust(a, "extend", distinct, 1, record="distinct")),
        )
        first, duplicate, second = [result for _, _, result in calls]
        replay(duplicate, "extend")
        balances = [topup(reply, middle, 1)["quantity"] for reply in (first, second)]
        assert balances in ([3, 4], [4, 3]), balances
        assert any((balances[0] == 3) == (min(order.index(0), order.index(1)) < order.index(2))
                   for order in orders(*calls)), calls
        assert stock() == 4
        expect_history(a, a_events[:-1])
        assert create(middle, 4)[0] == 409  # Affordable, so this tests payload conflict.
        fields(adjust(a, "extend", shared, 2), 409)
        fields(call(route(a) + "/extend", b"{"), 400)

        def lookup_then_history():
            return measured(lambda: keyed(current)), measured(lambda: history(a))

        before_rows = [(a, middle, 4), (b, other, 1)]
        after_rows = [(a, current, 4), (b, other, 1)]
        assert same_rows(listing(), *before_rows)
        expect_history(a, a_events[:-1])
        expect_history(b, b_events[:1])
        assert same_rows(listing(), *before_rows)
        change, pair, listed = simultaneous(
            lambda: measured(lambda: move(a, middle, current, record="second-move")),
            lookup_then_history, lambda: measured(listing),
        )
        bound, snapshot = pair
        reservation(change[2], a, current, 4)
        if bound[2][0] != 404:
            reservation(bound[2], a, current, 4)
        assert any(
            order.index(1) < order.index(2)  # The same caller finished lookup before reading history.
            and (bound[2][0] == 200) == (order.index(0) < order.index(1))
            and snapshot[2] == (a_events if order.index(0) < order.index(2) else a_events[:-1])
            and same_rows(listed[2], *(after_rows if order.index(0) < order.index(3) else before_rows))
            for order in orders(change, bound, snapshot, listed)
        ), (bound, snapshot, listed)
        lookup(a, (shared, middle, current), current, 4)
        assert same_rows(listing(), *after_rows)
        expect_history(a, a_events)
        if route(middle) not in (route(a), route(b)):
            assert call(route(middle) + "/history")[0] == 404

        reservation(move(b, other, moved_other), b, moved_other, 1)
        reservation(delete(b, record="cancel-b"), b, moved_other, 1, status="cancelled")
        histories(a_events)
        fields(withdraw(record="withdraw"), key=shared, withdrawn=5, remaining=0)
        histories(a_events)
        fields(adjust(a, "extend", pending_extend, 2), 409)
        replays()  # Creation and top-up replay must work even at zero stock.
        state(0, 4)
        histories(a_events)
        saved.write_text(json.dumps(receipts))
        return

    receipts = json.loads(saved.read_text())
    a, b = (original(name)["id"] for name in ("a", "b"))
    histories(a_events)  # Read active and cancelled history before any replay can rebuild it.
    state(0, 4)
    replays()
    histories(a_events)
    state(0, 4)
    fields(restock(pending_extend, 2), key=pending_extend, added=2, remaining=2)
    histories(a_events)

    # Both earlier refusals can now commit. Keep both changes even if the balance
    # returns to its starting value. All snapshots and receipts must fit one order.
    operations = (lambda: adjust(a, "release", pending_release, 2, record="late-release"),
                  lambda: adjust(a, "extend", pending_extend, 2, record="late-extend"),
                  lambda: history(a), listing, stock)
    calls = simultaneous(*(lambda op=op: measured(op) for op in operations))
    partial, increase, snapshot, rows, remaining = [result for _, _, result in calls]
    release_body = fields(partial, id=a, key=current, released=2)
    extend_body = topup(increase, current, 2)

    def serial_history(order):
        balance, available, events = 4, 2, a_events.copy()
        for index in order:
            if index in (0, 1):
                delta = -2 if index == 0 else 2
                balance += delta
                available -= delta
                body = release_body if index == 0 else extend_body
                if body["quantity"] != balance:
                    return None
                events.append(("release" if index == 0 else "extend", current, balance))
            elif index == 2 and snapshot != events:
                return None
            elif index == 3 and not same_rows(rows, (a, current, balance)):
                return None
            elif index == 4 and remaining != available:
                return None
        return events

    final = history(a)
    assert any(final == serial_history(order) for order in orders(*calls)), (calls, final)
    replay(adjust(a, "release", pending_release, 2), "late-release")
    replay(adjust(a, "extend", pending_extend, 2), "late-extend")
    histories(final)
    state(2, 4)

    cancelled, duplicate = simultaneous(lambda: delete(a, record="cancel-a"), lambda: delete(a))
    reservation(cancelled, a, current, 4, status="cancelled")
    replay(duplicate, "cancel-a")
    final += [("cancel", current, 4)]
    histories(final)
    state(6)
    for key in (shared, current):
        assert create(key, 3)[0] == 409
    assert adjust(a, "release", shared, 1)[0] == 410
    fields(adjust(a, "extend", shared, 1), 410)
    assert move(a, middle, current)[0] == 410
    histories(final)
    state(6)


class BookingHTML(HTMLParser):
    """Read semantic HTML and native controls; do not run scripts or render CSS."""

    class Element:
        def __init__(self, tag, attrs=(), parent=None):
            self.tag, self.attrs, self.parent = tag, dict(attrs), parent
            self.children = []

        def ancestors(self):
            node = self.parent
            while node is not None:
                yield node
                node = node.parent

        def hidden(self):
            return any(node.tag in {"head", "script", "style", "template"}
                       or "hidden" in node.attrs
                       or (node.tag == "input" and node.attrs.get("type", "").lower() == "hidden")
                       for node in (self, *self.ancestors()))

        def nodes(self):
            for node in self.children:
                if not isinstance(node, str):
                    yield node
                    yield from node.nodes()

        def text(self):
            return "".join(node if isinstance(node, str) else node.text()
                           for node in self.children if isinstance(node, str) or not node.hidden())

        def marked(self, role):
            return [node for node in self.nodes()
                    if node.attrs.get("data-booking") == role and not node.hidden()]

    void = set("area base br col embed hr img input link meta param source track wbr".split())
    peers = {"li": {"li"}, "tr": {"tr"}, "td": {"td", "th"}, "th": {"td", "th"},
             "option": {"option"}, "optgroup": {"option", "optgroup"},
             "dt": {"dt", "dd"}, "dd": {"dt", "dd"}}

    def __init__(self, source):
        super().__init__()
        self.root = self.Element("")
        self.stack = [self.root]
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        while self.stack[-1].tag in self.peers.get(tag, ()):
            self.stack.pop()
        node = self.Element(tag, attrs, self.stack[-1])
        node.parent.children.append(node)
        if tag not in self.void:
            self.stack.append(node)

    handle_startendtag = handle_starttag  # HTML non-void tags are not closed by a slash.

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


class BookingHTTP:
    """Separate a native submission from result navigation so GET cannot hide a write."""

    origin = "http://127.0.0.1:8080/"
    redirects = {301, 302, 303, 307, 308}

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    def __init__(self):
        self.browser = build_opener(self.NoRedirect(), HTTPCookieProcessor(CookieJar()))
        self.api = build_opener(self.NoRedirect())

    @classmethod
    def local(cls, base, target):
        url = urldefrag(urljoin(base, target))[0]
        assert urlsplit(url)[:2] == urlsplit(cls.origin)[:2], url
        return url

    @staticmethod
    def send(opener, query):
        try:
            return opener.open(query, timeout=4)
        except HTTPError as error:
            return error

    def json_get(self, path, expected):
        # No Content-Type, Accept, cookies or redirects: exercise legacy reads directly.
        with self.send(self.api, Request(urljoin(self.origin, path))) as response:
            assert response.status == expected, (path, response.status, expected)
            return json.load(response)

    @staticmethod
    def encode(fields, enctype):
        if enctype == "text/plain":
            return enctype, "".join(f"{key}={value}\r\n" for key, value in fields).encode("utf-8")
        if enctype == "multipart/form-data":
            boundary = uuid4().hex
            parts = []
            for key, value in fields:
                key = key.replace('"', "%22").replace("\r", "%0D").replace("\n", "%0A")
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n')
            parts.append(f"--{boundary}--\r\n")
            return f"{enctype}; boundary={boundary}", "".join(parts).encode("utf-8")
        return "application/x-www-form-urlencoded", urlencode(fields).encode("ascii")

    def exchange(self, url, fields=None, enctype="application/x-www-form-urlencoded"):
        headers = {"Accept": "text/html,application/xhtml+xml"}
        data = None
        if fields is not None:
            headers["Content-Type"], data = self.encode(fields, enctype)
        started = time.monotonic_ns()
        with self.send(self.browser, Request(url, data=data, headers=headers)) as response:
            status, headers, body = response.status, response.headers, response.read()
        return url, status, headers, body, (started, time.monotonic_ns())

    def document(self, response):
        # Only follow GET navigation here. In particular, do not turn a 307/308
        # from a POST into an invented GET or retry a write implicitly.
        for _ in range(8):
            url, status, headers, body, interval = response
            if status in self.redirects:
                response = self.exchange(self.local(url, headers["Location"]))
                continue
            assert headers.get_content_type() == "text/html", (url, status, headers)
            encoding = headers.get_content_charset()
            if encoding is None:
                preview = BookingHTML(body[:1024].decode("latin-1")).root
                for node in preview.nodes():
                    if node.tag != "meta":
                        continue
                    encoding = node.attrs.get("charset")
                    if not encoding and node.attrs.get("http-equiv", "").lower() == "content-type":
                        declaration = Message()
                        declaration["Content-Type"] = node.attrs.get("content", "")
                        encoding = declaration.get_content_charset()
                    if encoding:
                        break
            return url, status, BookingHTML(body.decode(encoding or "utf-8-sig")).root, interval
        raise AssertionError(f"Too many redirects: {response[0]}")

    def get(self, url):
        return self.document(self.exchange(url))

    def result(self, response):
        assert response[1] not in (307, 308), (response[0], "expected final POST or GET redirect")
        return self.document(response)

    def target(self, doc, target):
        url, _, root, _ = doc
        base = next((node.attrs["href"] for node in root.nodes()
                     if node.tag == "base" and "href" in node.attrs), url)
        return self.local(urljoin(url, base), target)

    def link(self, doc, node):
        assert node.tag == "a" and "href" in node.attrs, node.attrs
        return self.target(doc, node.attrs["href"])

    def region(self, doc, role):
        for _ in range(5):
            node = web_one(doc[2].marked(role), role)
            if node.tag != "a":
                return doc, node
            doc = self.get(self.link(doc, node))
        raise AssertionError(f"No {role} region: {doc[0]}")

    def form(self, doc, form, values=None, *, invalid=False, method="post", submitter=None):
        """Construct a submission from a small native-form subset, not a browser engine."""
        assert form.tag == "form", form.tag
        values = values or {}

        def belongs(node):
            if "form" in node.attrs:
                return bool(form.attrs.get("id")) and node.attrs["form"] == form.attrs["id"]
            return next((parent for parent in node.ancestors() if parent.tag == "form"), None) is form

        def enabled(node):
            if "disabled" in node.attrs:
                return False
            for parent in node.ancestors():
                if parent.tag == "fieldset" and "disabled" in parent.attrs:
                    legend = next((child for child in parent.children
                                   if not isinstance(child, str) and child.tag == "legend"), None)
                    if legend not in node.ancestors():
                        return False
            return True

        def kind(node):
            return node.attrs.get("type", "submit" if node.tag == "button" else "text").lower()

        controls = [node for node in doc[2].nodes() if node.tag in {"input", "textarea", "select", "button"}
                    and belongs(node) and enabled(node)]
        submit = next((node for node in controls if node.tag in {"input", "button"}
                       and (node is submitter if submitter is not None else
                            kind(node) == "submit" or (method == "get" and kind(node) == "image"))
                       and not node.hidden()), None)
        assert submit is not None or (method == "get" and submitter is None and sum(
            node.tag == "input" and kind(node) in {"text", "search", "url", "tel", "email",
                                                    "password", "date", "month", "week",
                                                    "time", "datetime-local", "number"}
            for node in controls) <= 1), (
            doc[0], "no native submit control")
        button = submit.attrs if submit is not None else {}
        assert button.get("formmethod", form.attrs.get("method", "get")).lower() == method
        enctype = button.get("formenctype", form.attrs.get("enctype", "")).lower()
        validate = not invalid and "novalidate" not in form.attrs and "formnovalidate" not in button
        inputs = {web_one([node for node in controls if node.attrs.get("data-booking") == role
                           and not node.hidden()], role): value for role, value in values.items()}
        assert all(node.attrs.get("name") and node.tag != "button" and "readonly" not in node.attrs
                   and (node.tag != "input" or kind(node) in ({"text", "search", "number", "password", "date"}
                                                              if method == "get" else
                                                              {"text", "search", "number", "password"}))
                   for node in inputs), (doc[0], values)
        fields = []
        for node in controls:
            attrs = node.attrs
            name = attrs.get("name")
            if node.tag == "select":
                options = [(opt.attrs.get("value", " ".join(opt.text().split())), opt)
                           for opt in node.nodes() if opt.tag == "option" and "disabled" not in opt.attrs
                           and not any(p.tag == "optgroup" and "disabled" in p.attrs for p in opt.ancestors())]
                if node in inputs:
                    chosen = [pair for pair in options if inputs[node] in (pair[0], pair[1].text().strip())]
                    if not chosen and invalid and name:
                        fields.append((name, inputs[node]))  # Deliberate server-side negative probe.
                        continue
                    selected = [web_one(chosen, f"select option {inputs[node]}")[0]]
                else:
                    selected = [value for value, opt in options if "selected" in opt.attrs]
                    if "multiple" not in attrs:
                        selected = selected[-1:] or [value for value, _ in options[:1]]
                if validate and "required" in attrs:
                    assert any(selected), (doc[0], attrs)
                if name:
                    fields.extend((name, value) for value in selected)
                continue
            control_type = kind(node)
            if node is submit and control_type == "image":
                prefix = name + "." if name else ""
                fields.extend(((prefix + "x", "0"), (prefix + "y", "0")))
                continue
            if node is submit:
                value = attrs.get("value", "")
            elif node.tag == "button" or control_type in {"submit", "image", "reset", "button", "file"}:
                continue
            elif control_type in {"checkbox", "radio"}:
                # A visible required checkbox can be checked as part of the journey.
                if "checked" not in attrs and not (control_type == "checkbox" and "required" in attrs
                                                     and not node.hidden()):
                    continue
                value = attrs.get("value", "on")
            else:
                value = inputs.get(node, node.text() if node.tag == "textarea" else attrs.get("value", ""))
                if validate and control_type != "hidden":
                    assert value or "required" not in attrs, (doc[0], attrs)
                    if node in inputs and control_type != "number":
                        length = len(value.encode("utf-16-le")) // 2
                        minimum, maximum = (attrs.get(bound, "") for bound in ("minlength", "maxlength"))
                        assert not minimum.isdecimal() or length >= int(minimum), (attrs, value)
                        assert not maximum.isdecimal() or length <= int(maximum), (attrs, value)
                    if control_type == "number" and value:
                        try:
                            number = Decimal(value)
                        except InvalidOperation:
                            raise AssertionError((doc[0], attrs, value)) from None
                        assert number.is_finite(), value
                        limits = {}
                        for bound in ("min", "max", "step", "value"):
                            try:
                                limit = Decimal(attrs.get(bound, ""))
                                if limit.is_finite():
                                    limits[bound] = limit
                            except InvalidOperation:
                                pass
                        assert limits.get("min", number) <= number <= limits.get("max", number), (attrs, value)
                        step = limits.get("step", 1)
                        if attrs.get("step", "").lower() != "any":
                            base = limits.get("min", limits.get("value", 0))
                            assert (number - base) % (step if step > 0 else 1) == 0, (attrs, value)
            if name:
                fields.append((name, value))
        action = button.get("formaction", form.attrs.get("action", ""))
        target = self.target(doc, action) if action else doc[0]
        if method == "get":
            return (urlunsplit(urlsplit(target)._replace(query=urlencode(fields))),)
        return target, fields, enctype


def web_one(nodes, role):
    assert len(nodes) == 1, (role, len(nodes))
    return nodes[0]


def web_fact(region, role, *, exclude=None):
    node = web_one([item for item in region.marked(role) if exclude not in item.ancestors()], role)
    text = node.text()
    assert text.strip(), (role, "no displayed fact")
    value = node.attrs.get("data-booking-value", text if role == "key" else text.strip())
    if role in {"available", "quantity"}:
        assert value.isdecimal(), (role, value)
        return int(value)
    return value


def check_web(phase, saved):
    web = BookingHTTP()
    first = ' web + & <span> " café %2B '
    moved = "moved ' & <b> café + %26"
    second, pending, rival = "from JSON", "retry when stocked", "last units"
    a_events = [("create", first, 6), ("release", first, 2), ("extend", first, 3),
                ("transfer", moved, 3)]
    b_events = [("create", second, 2)]

    def project(obj, *fields):
        return tuple(obj[field] for field in fields)

    def route(identifier):
        return "/reservations/" + quote(str(identifier), safe="")

    def api(path, payload=None, *, status=200, **options):
        actual, body = request(path, payload, read_limit=None, **options)
        assert actual == status, (path, actual, status, body)
        return body

    def lookup(key, status=200):
        return api("/reservations/by-key", {"key": key}, status=status)

    def stock_and_list(stock, *active):
        assert web.json_get("/stock", 200)["remaining"] == stock
        listed = [project(row, "id", "key", "quantity") for row in web.json_get("/reservations", 200)]
        assert len(listed) == len(active) and all(row in listed for row in active), listed

    def committed(booking, events, *, cancelled=False):
        identifier, key, qty = booking
        path = route(identifier)
        record = web.json_get(path, 410 if cancelled else 200)
        if cancelled:
            assert record["error"] == "cancelled", record
        else:
            assert project(record, "id", "key", "quantity") == booking, record
        assert lookup(key, 410 if cancelled else 200) == record
        actual = [project(row, "operation", "key", "quantity") for row in web.json_get(path + "/history", 200)]
        assert actual == events, (booking, actual, events)

    def listing(doc, active):
        doc, region = web.region(doc, "list")
        assert 200 <= doc[1] < 300, doc[:2]
        rows = [(web_fact(row, "key"), web_fact(row, "quantity"),
                 web.link(doc, web_one(row.marked("open"), "open"))) for row in region.marked("row")]
        assert sorted((key, qty) for key, qty, _ in rows) == sorted((key, qty) for _, key, qty in active), rows
        return {key: url for key, _, url in rows}

    def overview(stock, *active):
        home = web.get(web.origin)
        assert 200 <= home[1] < 300, home[:2]
        available = web_fact(home[2], "available")
        assert available == stock, (home[0], available, stock)
        links = listing(home, active)
        stock_and_list(stock, *active)
        return home, links

    def details(doc, *, inline_only=False):
        root = web_one(doc[2].marked("details"), "details")
        history = web_one(doc[2].marked("history"), "history")
        state = web_fact(root, "status", exclude=history)
        assert state in ("active", "cancelled"), state
        assert 200 <= doc[1] < 300 or (state == "cancelled" and doc[1] == 410), doc[:2]
        assert bool(doc[2].marked("cancel")) == (state == "active"), (doc[0], state)
        booking = tuple(web_fact(root, role, exclude=history) for role in ("id", "key", "quantity"))
        if history.tag == "a":
            if inline_only:
                return booking, state, None
            history_doc, history = web.region(doc, "history")
            assert (200 <= history_doc[1] < 300 or (state == "cancelled" and history_doc[1] == 410)), history_doc[:2]
        events = [tuple(web_fact(event, role) for role in ("operation", "key", "quantity"))
                  for event in history.marked("event")]
        return booking, state, events

    def expected(booking, events, cancelled=False):
        identifier, key, qty = booking
        return (str(identifier), key, qty), "cancelled" if cancelled else "active", events

    def see(url, booking, events, cancelled=False):
        doc = web.get(url)
        assert details(doc) == expected(booking, events, cancelled), (url, booking)
        return doc

    def creation(doc, key, qty, *, invalid=False):
        # Recovery may go via entry, rather than requiring the error page to contain the form.
        for _ in range(5):
            if doc[2].marked("create"):
                break
            links = [link for role in ("home", "list") for link in doc[2].marked(role) if link.tag == "a"]
            assert links, (doc[0], "no link to recover creation")
            doc = web.get(web.link(doc, links[0]))
        doc, form = web.region(doc, "create")
        assert 200 <= doc[1] < 500, doc[:2]
        return web.form(doc, form, {"key": key, "quantity": str(qty)}, invalid=invalid)

    def cancellation(doc):
        doc, form = web.region(doc, "cancel")
        return web.form(doc, form)

    def feedback(result, role):
        assert 200 <= result[1] < 500 and web_one(result[2].marked(role), role).text().strip(), result[:2]

    def result_booking(result, booking, events, active, *, bookmark=None, cancelled=False):
        if result[2].marked("open") and not result[2].marked("list"):
            result = web.get(web.link(result, web_one(result[2].marked("open"), "open")))
        elif not result[2].marked("details"):
            feedback(result, "notice")
            if bookmark is None:
                if not result[2].marked("list"):
                    result = web.get(web.link(result, web_one(result[2].marked("home"), "home")))
                bookmark = listing(result, active)[booking[1]]
            result = web.get(bookmark)
        assert details(result) == expected(booking, events, cancelled), (result[0], booking)
        return result

    def return_to_list(doc, active):
        links = [node for node in doc[2].marked("home") + doc[2].marked("list") if node.tag == "a"]
        assert links, (doc[0], "no link back to bookings")
        return listing(web.get(web.link(doc, links[0])), active)

    def checkpoint(stock, active, booking, events, *, cancelled=False):
        stock_and_list(stock, *active)
        committed(booking, events, cancelled=cancelled)

    if phase == "before":
        overview(5)
        api("/stock/restock", {"key": "more than initial stock", "quantity": 4})
        overview(9)
        api("/stock/withdraw", {"key": "shared withdrawal", "quantity": 1})
        home, _ = overview(8)
        invalid_post = web.exchange(*creation(home, first, 0, invalid=True))
        stock_and_list(8)
        invalid = web.result(invalid_post)
        feedback(invalid, "error")
        stock_and_list(8)
        lookup(first, 404)
        # Actually correct the rejected submission using its recovery path.
        created = web.exchange(*creation(invalid, first, 6))
        a = (lookup(first)["id"], first, 6)
        checkpoint(2, (a,), a, a_events[:1])  # Before any result GET.
        result_booking(web.result(created), a, a_events[:1], (a,))
        checkpoint(2, (a,), a, a_events[:1])
        assert api("/reservations", {"key": first, "quantity": 6})["id"] == a[0]
        b = (api("/reservations", {"key": second, "quantity": 2}, status=201)["id"], second, 2)
        _, links = overview(0, a, b)
        a_url, b_url = links[first], links[second]
        a_doc = see(a_url, a, a_events[:1])
        see(b_url, b, b_events)
        return_to_list(a_doc, (a, b))
        stale_a = cancellation(a_doc)  # Capture before changes to both key and balance.
        checkpoint(0, (a, b), a, a_events[:1])
        for booking, events in ((a, a_events[:1]), (b, b_events)):
            post = web.exchange(*creation(web.get(web.origin), booking[1], booking[2]))
            checkpoint(0, (a, b), booking, events)
            result_booking(web.result(post), booking, events, (a, b))
        # Insufficient-stock input can be unavailable in a stock-aware select.
        refused_post = web.exchange(*creation(web.get(web.origin), pending, 3, invalid=True))
        stock_and_list(0, a, b)
        refused = web.result(refused_post)
        feedback(refused, "error")
        lookup(pending, 404)
        # Use conflict recovery too: the API-created booking can still replay at zero.
        replay = web.exchange(*creation(refused, second, 2))
        checkpoint(0, (a, b), b, b_events)
        result_booking(web.result(replay), b, b_events, (a, b))

        api(route(a[0]) + "/release", {"key": first, "quantity": 4})
        api(route(a[0]) + "/extend", {"key": first, "quantity": 1})
        api(route(a[0]) + "/transfer", {"from_key": first, "to_key": moved})
        a = (a[0], moved, 3)
        _, links = overview(3, a, b)
        see(a_url, a, a_events)
        see(links[moved], a, a_events)  # Identity, not the spelling of a canonical URL.
        assert lookup(first) == lookup(moved)
        wrong = web.exchange(*creation(web.get(web.origin), moved, 3))  # Affordable, but not the original quantity.
        checkpoint(3, (a, b), a, a_events)
        feedback(web.result(wrong), "error")
        for alias in (first, moved):
            replay = web.exchange(*creation(web.get(web.origin), alias, 6))
            checkpoint(3, (a, b), a, a_events)
            result_booking(web.result(replay), a, a_events, (a, b))
            checkpoint(3, (a, b), a, a_events)

        final_a = a_events + [("cancel", moved, 3)]
        a_form = stale_a
        post = web.exchange(*a_form)  # No competing DELETE to hide a stale-form defect.
        if web.json_get("/stock", 200)["remaining"] == 3:
            # A refused stale form must not change anything. A fresh form must work.
            checkpoint(3, (a, b), a, a_events)
            refused = web.result(post)
            feedback(refused, "error")
            checkpoint(3, (a, b), a, a_events)
            if refused[2].marked("cancel"):
                a_form = cancellation(refused)
            else:
                links = refused[2].marked("open")
                retry_url = (web.link(refused, web_one(links, "open")) if links else
                             return_to_list(refused, (a, b))[moved])
                a_form = cancellation(see(retry_url, a, a_events))
            checkpoint(3, (a, b), a, a_events)
            post = web.exchange(*a_form)
        checkpoint(6, (b,), a, final_a, cancelled=True)
        result_booking(web.result(post), a, final_a, (b,), bookmark=a_url, cancelled=True)
        cancelled = see(a_url, a, final_a, cancelled=True)
        return_to_list(cancelled, (b,))
        checkpoint(6, (b,), a, final_a, cancelled=True)
        again = web.exchange(*a_form)
        checkpoint(6, (b,), a, final_a, cancelled=True)
        duplicate = web.result(again)
        if duplicate[2].marked("error"):
            feedback(duplicate, "error")
        else:
            result_booking(duplicate, a, final_a, (b,), bookmark=a_url, cancelled=True)
        assert lookup(first, 410) == lookup(moved, 410)
        committed(b, b_events)
        overview(6, b)
        committed(a, final_a, cancelled=True)
        saved.write_text(json.dumps([a[0], b[0], a_url, b_url]))
        return

    a_id, b_id, a_url, b_url = json.loads(saved.read_text())
    a, b = (a_id, moved, 3), (b_id, second, 2)
    final_a = a_events + [("cancel", moved, 3)]
    # Read committed data on both surfaces before any retry (including cancelled history).
    _, links = overview(6, b)
    see(a_url, a, final_a, cancelled=True)
    see(b_url, b, b_events)
    see(links[second], b, b_events)
    committed(a, final_a, cancelled=True)
    committed(b, b_events)
    assert lookup(first, 410) == lookup(moved, 410)
    for alias in (first, moved):
        refused = web.exchange(*creation(web.get(web.origin), alias, 6))  # Even now that the original quantity is affordable.
        checkpoint(6, (b,), a, final_a, cancelled=True)
        feedback(web.result(refused), "error")
    checkpoint(6, (b,), a, final_a, cancelled=True)
    assert api(route(a_id), method="DELETE") == {"id": a_id, "key": moved, "quantity": 3, "status": "cancelled"}
    replay = web.exchange(*creation(web.get(web.origin), second, 2))
    checkpoint(6, (b,), b, b_events)
    result_booking(web.result(replay), b, b_events, (b,))

    # A previously refused key can bind, but concurrent cross-surface retries debit once.
    same_form = creation(web.get(web.origin), pending, 3)
    post, (status, receipt) = simultaneous(lambda: web.exchange(*same_form), lambda: reserve(pending, 3))
    assert status in (200, 201), (status, receipt)
    c, c_events = (receipt["id"], pending, 3), [("create", pending, 3)]
    checkpoint(3, (b, c), c, c_events)
    result_booking(web.result(post), c, c_events, (b, c))
    overview(3, b, c)
    committed(c, c_events)

    # A per-key lock alone is insufficient: unrelated debits compete for the last units.
    last_form = creation(web.get(web.origin), rival, 3)
    withdrawal_key = "last units via JSON"
    post, (status, withdrawal) = simultaneous(
        lambda: web.exchange(*last_form),
        lambda: request("/stock/withdraw", {"key": withdrawal_key, "quantity": 3}, skip_body_for=(409,)))
    active = (b, c)
    if status == 200:
        assert project(withdrawal, "key", "withdrawn", "remaining") == (withdrawal_key, 3, 0), withdrawal
        lookup(rival, 404)
        stock_and_list(0, *active)
        feedback(web.result(post), "error")
        lookup(rival, 404)
    else:
        assert status == 409, status
        d = (lookup(rival)["id"], rival, 3)
        d_events = [("create", rival, 3)]
        active += (d,)
        checkpoint(0, active, d, d_events)
        result_booking(web.result(post), d, d_events, active)
        committed(d, d_events)
    overview(0, *active)
    committed(c, c_events)

    # Use the interval of the actual detail GET (not the redirect chain or history GET).
    cancel_b = cancellation(see(b_url, b, b_events))
    post, read = simultaneous(lambda: web.exchange(*cancel_b), lambda: web.get(b_url))
    final_b = b_events + [("cancel", second, 2)]
    seen = details(read, inline_only=True)
    allowed = []
    for possible, in_order in ((expected(b, b_events), read[3][0] <= post[4][1]),
                               (expected(b, final_b, True), read[3][1] >= post[4][0])):
        if in_order:
            allowed.append(possible if seen[2] is not None else (*possible[:2], None))
    assert seen in allowed, (seen, allowed)
    remaining = active[1:]
    checkpoint(2, remaining, b, final_b, cancelled=True)
    result_booking(web.result(post), b, final_b, remaining, bookmark=b_url, cancelled=True)
    see(b_url, b, final_b, cancelled=True)
    overview(2, *remaining)
    committed(b, final_b, cancelled=True)
    committed(a, final_a, cancelled=True)
    committed(c, c_events)


def check_manage(phase, saved):
    web = BookingHTTP()
    cookies = MozillaCookieJar(str(saved.with_suffix(".cookies")))
    if phase == "after":
        cookies.load(ignore_discard=True)
    web.browser = build_opener(web.NoRedirect(), HTTPCookieProcessor(cookies))
    original = ' booking + & <a> " café %2B '
    moved, final, other = original.swapcase(), "later key via JSON", "other booking"
    booking_roles = ("release", "extend", "transfer")
    stock_roles = ("restock", "withdraw")
    aliases, events = [original], [("create", original, 4)]
    stock, balance, key, cancelled = 0, 4, original, False
    replays = {}

    def api(path, payload=None, status=200, *, skip_body=False):
        actual, body = request(path, payload, read_limit=None,
                               skip_body_for=(status,) if skip_body else ())
        assert actual == status, (path, actual, status, body)
        return body

    def route(identifier):
        return "/reservations/" + quote(str(identifier), safe="")

    def project(obj, *fields):
        return tuple(obj[field] for field in fields)

    def lookup(alias, status=200):
        return api("/reservations/by-key", {"key": alias}, status)

    def endpoint(role):
        return ("/stock" if role in stock_roles else route(a)) + "/" + role

    def history(root):
        return [tuple(web_fact(event, role) for role in ("operation", "key", "quantity"))
                for event in root.marked("event")]

    def checkpoint():
        assert web.json_get("/stock", 200)["remaining"] == stock, stock
        status = 410 if cancelled else 200
        record = web.json_get(route(a), status)
        assert (record["error"] == "cancelled" if cancelled else
                project(record, "id", "key", "quantity") == (a, key, balance)), record
        assert all(lookup(alias, status) == record for alias in aliases), aliases
        assert project(lookup(other), "id", "key", "quantity") == (b, other, 1)
        expected = [(b, other, 1)] + ([] if cancelled else [(a, key, balance)])
        listed = [project(row, "id", "key", "quantity") for row in web.json_get("/reservations", 200)]
        assert len(listed) == len(expected) and all(row in listed for row in expected), listed
        for identifier, wanted in ((a, events), (b, [("create", other, 1)])):
            actual = [project(row, "operation", "key", "quantity")
                      for row in web.json_get(route(identifier) + "/history", 200)]
            assert actual == wanted, (identifier, actual, wanted)

    def facts(doc):
        root = web_one(doc[2].marked("details"), "details")
        timeline = web_one(doc[2].marked("history"), "history")
        return tuple(web_fact(root, role, exclude=timeline) for role in ("id", "key", "quantity", "status"))

    def current():
        return str(a), key, balance, "cancelled" if cancelled else "active"

    def detail(doc):
        assert facts(doc) == current(), (doc[0], current())
        assert bool(doc[2].marked("cancel")) == (not cancelled), doc[0]
        if cancelled:
            assert not any(doc[2].marked(role) for role in booking_roles), doc[0]
        _, timeline = web.region(doc, "history")
        assert history(timeline) == events, (doc[0], events)

    def home_links(doc):
        assert web_fact(doc[2], "available") == stock, (doc[0], stock)
        doc, listing = web.region(doc, "list")
        rows = [(web_fact(row, "key"), web_fact(row, "quantity"),
                 web.link(doc, web_one(row.marked("open"), "open"))) for row in listing.marked("row")]
        assert sorted((name, qty) for name, qty, _ in rows) == sorted(
            [(other, 1)] + ([] if cancelled else [(key, balance)])), rows
        return {name: url for name, _, url in rows}

    def operator(home):
        doc = web.get(web.link(home, web_one(home[2].marked("operator"), "operator")))
        assert web_fact(doc[2], "available") == stock, (doc[:2], stock)
        return doc

    def browse():
        home = web.get(web.origin)
        links = home_links(home)
        operator(home)
        detail(web.get(bookmark))  # Identity oracle, not navigation from a POST result.
        if not cancelled:
            detail(web.get(links[key]))
        checkpoint()

    def offered(start, goal, links):
        # Walk only the hooks relevant to this journey. The initial response
        # might be a POST at a URL that also serves a useful GET.
        seen, pending = set(), [start]
        for target in pending:
            doc = web.get(target) if isinstance(target, str) else target
            if (found := goal(doc)) is not None:
                return found
            for marker in links:
                for node in doc[2].marked(marker):
                    if node.tag != "a":
                        continue
                    row = next((p for p in node.ancestors() if p.attrs.get("data-booking") == "row"), None)
                    if row is not None and web_fact(row, "key") != key:
                        continue
                    url = web.link(doc, node)
                    if url not in seen:
                        seen.add(url)
                        pending.append(url)
        raise AssertionError((start[0], "no offered route", links))

    returns = ("open", "home", "list")
    booking_links = (*returns, *booking_roles)
    operator_links = ("operator", *returns, *stock_roles)

    def form_on(doc, *roles):
        return next(((doc, node) for role in roles for node in doc[2].marked(role) if node.tag == "form"), None)

    def action(doc, role):
        return offered(doc, lambda d: form_on(d, role), operator_links if role in stock_roles else booking_links)

    def draft(role):
        page = operator(web.get(web.origin)) if role in stock_roles else web.get(bookmark)
        return action(page, role)

    def submission(rendered, role, value, *, invalid=False, probe=original):
        doc, form = rendered

        def controls(marker):
            return [node for node in doc[2].nodes()
                    if node.tag in {"input", "select", "textarea"}
                    and node.attrs.get("data-booking") == marker
                    and ((form.attrs.get("id") and node.attrs["form"] == form.attrs["id"])
                         if "form" in node.attrs else form in node.ancestors())]

        def editable(node):
            return not node.hidden() and not ({"disabled", "readonly"} & node.attrs.keys())

        if role == "transfer":
            values = {"to-key": value}
            if any(editable(node) for node in controls("from-key")):
                values["from-key"] = key
            return web.form(doc, form, values, invalid=invalid), {"from_key": key, "to_key": value}
        values = {"quantity": str(value)}
        logical = form.attrs.get("data-booking-key")
        field = None if logical is not None else web_one(controls("key"), "request key")
        if field is not None and editable(field):
            values["key"] = probe
        native = web.form(doc, form, values, invalid=invalid)
        if field is not None:
            logical, = [item for name, item in native[1] if name == field.attrs["name"]]
        assert logical, (doc[0], role, "empty request key")
        return native, {"key": logical, "quantity": value}

    def message(doc, marker):
        return any(item.text().strip() for item in doc[2].marked(marker))

    def current_detail(doc):
        if doc[2].marked("details") and doc[2].marked("history") and facts(doc) == current():
            return doc
        return None

    def current_stock(doc):
        return bool(doc[2].marked("available")) and web_fact(doc[2], "available") == stock

    def stock_page(doc):
        return doc if current_stock(doc) and any(doc[2].marked(op) for op in stock_roles) else None

    def cancellation_route(doc):
        return current_detail(doc) or (doc if doc[2].marked("list") else None)

    def finish(post, role, *, refused=False, correct=False):
        checkpoint()  # Committed (or refused) before any navigation.
        result = web.result(post)
        retry = None
        if refused:
            assert message(result, "error"), (role, result[:2])
            if correct:
                retry = action(result, role)
            elif cancelled:
                assert not any(result[2].marked(op) for op in booking_roles), result[0]
                onward = offered(result, cancellation_route, returns)
                if current_detail(onward):
                    detail(onward)
            elif role in stock_roles:
                offered(result, lambda d: form_on(d, *stock_roles), operator_links)
            else:
                offered(result, lambda d: current_detail(d) or form_on(d, role, *stock_roles),
                        ("operator", *booking_links, *stock_roles))
        else:
            assert not message(result, "error"), (role, result[:2])
            if role in stock_roles:
                # An updated operator view can display the outcome inline.
                assert current_stock(result) or message(result, "notice"), (role, result[:2])
                offered(result, stock_page, operator_links)
            elif role == "cancel" and message(result, "notice"):
                onward = offered(result, cancellation_route, returns)
                if current_detail(onward):
                    detail(onward)
            else:
                detail(offered(result, current_detail, booking_links))
        if post[1] in (301, 302, 303):
            web.get(web.local(post[0], post[2]["Location"]))  # Refresh the GET, not the POST.
        checkpoint()
        return retry

    def send(native):
        checkpoint()  # Navigating to a form must not have written anything.
        return web.exchange(*native)

    def refuse(rendered, role, value, *, correct=False, **options):
        native, _ = submission(rendered, role, value, invalid=True, **options)
        return finish(send(native), role, refused=True, correct=correct)

    def applied(post, role, native, payload, *, remember=True):
        nonlocal stock, balance, key
        qty = payload.get("quantity")
        if role in stock_roles:
            stock += qty if role == "restock" else -qty
            expected = {"key": payload["key"], "remaining": stock,
                        "added" if role == "restock" else "withdrawn": qty}
        else:
            if role == "transfer":
                key = payload["to_key"]
                aliases.append(key)
            else:
                delta = qty if role == "extend" else -qty
                stock -= delta
                balance += delta
            events.append((role, key, balance))
            expected = dict(id=a, key=key, quantity=balance)
            if role != "transfer":
                expected["added" if role == "extend" else "released"] = qty
        checkpoint()
        receipt = api(endpoint(role), payload)
        assert all(receipt[name] == value for name, value in expected.items()), (role, receipt, expected)
        if role == "extend":
            assert receipt == expected, receipt  # Top-up already promises an exact object.
        finish(post, role)
        if remember:
            replays[role] = (native, payload, receipt)

    def apply(rendered, role, value, **options):
        native, payload = submission(rendered, role, value, **options)
        applied(send(native), role, native, payload)

    def replay(role, record):
        native, payload, receipt = record
        finish(send(native), role)
        assert api(endpoint(role), payload) == receipt, (role, receipt)
        checkpoint()

    if phase == "before":
        assert web.json_get("/stock", 200)["remaining"] == 5
        a = api("/reservations", {"key": original, "quantity": 4}, 201)["id"]
        b = api("/reservations", {"key": other, "quantity": 1}, 201)["id"]
        bookmark = home_links(web.get(web.origin))[original]
        browse()

        apply(refuse(draft("release"), "release", 4, correct=True), "release", 2)
        shortage, payload = submission(draft("extend"), "extend", 4, invalid=True)
        finish(send(shortage), "extend", refused=True)
        apply(refuse(draft("restock"), "restock", "1.5", correct=True), "restock", 5)
        applied(send(shortage), "extend", shortage, payload)  # Same form and amount, now funded.
        apply(refuse(draft("withdraw"), "withdraw", 4, correct=True), "withdraw", 3)  # Equality.

        rendered = refuse(draft("transfer"), "transfer", other, correct=True)
        native, payload = submission(rendered, "transfer", moved)
        checkpoint()
        post, read = simultaneous(lambda: web.exchange(*native), lambda: web.get(bookmark))
        timeline = web_one(read[2].marked("history"), "history")
        inline = timeline.tag != "a"
        observed = facts(read), history(timeline) if inline else None
        allowed = []
        if read[3][0] <= post[4][1]:
            allowed.append((current(), events[:] if inline else None))
        if read[3][1] >= post[4][0]:
            allowed.append(((str(a), moved, balance, "active"),
                            events + [("transfer", moved, balance)] if inline else None))
        assert observed in allowed, (observed, allowed)
        applied(post, "transfer", native, payload)

        rendered = refuse(draft("transfer"), "transfer", original, correct=True)  # Still-bound alias.
        native, payload = submission(rendered, "transfer", final)
        stale_key = "stale destination"
        stale, _ = submission(rendered, "transfer", stale_key)
        checkpoint()
        assert project(api(endpoint("transfer"), payload), "id", "key", "quantity") == (a, final, balance)
        key = final
        aliases.append(key)
        events.append(("transfer", key, balance))
        finish(send(native), "transfer")  # API-first replay, but a changed destination must not replay.
        finish(send(stale), "transfer", refused=True)
        lookup(stale_key, 404)
        browse()
        for alias in aliases:
            assert api("/reservations", {"key": alias, "quantity": 4})["id"] == a
            api("/reservations", {"key": alias, "quantity": balance}, 409, skip_body=True)
        checkpoint()
        saved.write_text(json.dumps([a, b, bookmark, replays]))
        cookies.save(ignore_discard=True)
        return

    a, b, bookmark, stored = json.loads(saved.read_text())
    replays = {role: ((url, [tuple(pair) for pair in fields], encoding), payload, receipt)
               for role, ((url, fields, encoding), payload, receipt) in stored.items()}
    events += [("release", original, 2), ("extend", original, 6),
               ("transfer", moved, 6), ("transfer", final, 6)]
    aliases.extend((moved, final))
    key, balance = final, 6
    browse()  # Read committed state before any retry can reconstruct it.
    for role, record in replays.items():
        replay(role, record)

    rendered = draft("restock")
    native, payload = submission(rendered, "restock", 2, probe="API-first restock")
    conflict, changed = submission(rendered, "restock", 1, probe="API-first restock")
    assert changed["key"] == payload["key"]
    checkpoint()
    api(endpoint("restock"), payload)
    stock = 2
    finish(send(native), "restock")
    finish(send(conflict), "restock", refused=True)  # Not generic success for this key.

    withdraw, payload = submission(draft("withdraw"), "withdraw", 2, probe="last units via form")
    contender = {"key": "last units via JSON", "quantity": 2}
    checkpoint()
    post, (status, body) = simultaneous(lambda: web.exchange(*withdraw),
                                        lambda: request(endpoint("extend"), contender))
    if status == 200:
        stock, balance = 0, balance + 2
        events.append(("extend", key, balance))
        assert body == dict(id=a, key=key, quantity=balance, added=2), body
        finish(post, "withdraw", refused=True)  # Restocking can be the offered recovery.
    else:
        assert status == 409, (status, body)
        applied(post, "withdraw", withdraw, payload, remember=False)
    native, payload = submission(draft("release"), "release", 1, probe="new release after restart")
    applied(send(native), "release", native, payload, remember=False)
    replay("transfer", replays["transfer"])  # Current key and quantity both differ from the receipt.

    fresh = {role: submission(draft(role), role, value, probe="unsubmitted before cancel")
             for role, value in (("release", 1), ("extend", 1), ("transfer", "unused after cancel"))}
    doc, form = web.region(web.get(bookmark), "cancel")
    post = send(web.form(doc, form))
    cancelled = True
    stock += balance
    events.append(("cancel", key, balance))
    finish(post, "cancel")
    for role in booking_roles:
        for native, payload, *_ in (replays[role], fresh[role]):
            finish(send(native), role, refused=True)
            api(endpoint(role), payload, 410)
    lookup("unused after cancel", 404)
    browse()


def check_resources(phase, saved):
    web = BookingHTTP()
    room, kit = "Studio Café & meeting room", "Projector kit"
    default = ""  # The unnamed legacy target, not an asserted display name or id.
    remaining = {default: 5}
    bookings, receipts = {}, []
    baseline = []
    entry = web.origin
    browse_links = ("home", "operator", "catalog", "resource-open", "list", "open")

    def api(path, payload=None, status=200, *, method=None):
        observed, body = request(path, payload, method=method, read_limit=None,
                                 skip_body_for=(status,) if status >= 400 else ())
        assert observed == status, (path, payload, observed, status, body)
        return body

    def route(identifier):
        return "/reservations/" + quote(str(identifier), safe="")

    def project(obj, *roles):
        return tuple(obj[role] for role in roles)

    def paths(start, roles):
        # Follow actual affordances without requiring an intermediate page or a
        # particular result shape. Do not use a saved bookmark for this search.
        pending, seen = [start], set()
        for doc in pending:
            if isinstance(doc, str):
                doc = web.get(doc)
            yield doc
            for role in roles:
                for link in doc[2].marked(role):
                    if link.tag == "a":
                        url = web.link(doc, link)
                        if url not in seen:
                            seen.add(url)
                            pending.append(url)

    def find(start, goal, *roles):
        for doc in paths(start, roles):
            if (found := goal(doc)) is not None:
                return found
        raise AssertionError((start[0], "no offered route", roles))

    def section(doc, role):
        return next((node for node in doc[2].marked(role) if node.tag != "a"), None)

    def form(doc, role):
        return next(((doc, node) for node in doc[2].marked(role) if node.tag == "form"), None)

    def catalog(doc):
        return find(doc, lambda page: (page, node) if (node := section(page, "catalog")) is not None
                    else None, "catalog", "operator")

    def catalog_rows(doc):
        doc, region = catalog(doc)
        items = [(web_fact(row, "resource-name"), web.link(doc, web_one(row.marked("resource-open"), "resource-open")))
                 for row in region.marked("resource-row")]
        return doc, items

    def catalog_items(doc):
        doc, items = catalog_rows(doc)
        names = set(remaining) - {default}
        assert sorted(name for name, _ in items) == sorted([*baseline, *names]), items
        return doc, {name: url for name, url in items if name in names}

    def resource_region(doc, name):
        return next((node for node in doc[2].marked("resource-details")
                     if web_fact(node, "resource-name") == name), None)

    def resource(url, name):
        doc = web.get(url)
        node = resource_region(doc, name)
        assert node is not None, (url, name)
        return doc, node

    def rows(doc, region):
        return [(web_fact(row, "key"), web_fact(row, "quantity"),
                 web.link(doc, web_one(row.marked("open"), "open"))) for row in region.marked("row")]

    def scoped_list(doc, node):
        listing = web_one(node.marked("list"), "resource booking list")
        if listing.tag == "a":
            return web.region(web.get(web.link(doc, listing)), "list")
        return doc, listing

    def active(pool=None):
        return [(record["id"], event[1], event[2]) for record in bookings.values()
                if (event := record["events"][-1])[0] != "cancel"
                and (pool is None or record["pool"] == pool)]

    def verify_rows(observed, pool=None):
        assert sorted((key, quantity) for key, quantity, _ in observed) == sorted(
            (key, quantity) for _, key, quantity in active(pool)), (pool, observed, active(pool))
        return {key: url for key, _, url in observed}

    def verify_api():
        assert api("/stock")["remaining"] == remaining[default], remaining
        listing = [project(row, "id", "key", "quantity") for row in api("/reservations")]
        assert len(listing) == len(active()) and all(row in listing for row in active()), listing
        for record in bookings.values():
            identifier = record["id"]
            events = record["events"]
            operation, key, quantity = events[-1]
            status = 410 if operation == "cancel" else 200
            lookup = web.json_get(route(identifier), status)
            assert (lookup.get("error") == "cancelled" if status == 410 else
                    project(lookup, "id", "key", "quantity") == (identifier, key, quantity)), lookup
            for alias in record["aliases"]:
                actual, reply = request("/reservations/by-key", {"key": alias}, read_limit=None)
                assert (actual, reply) == (status, lookup), (alias, actual, reply)
            history = [project(event, "operation", "key", "quantity")
                       for event in api(route(identifier) + "/history")]
            assert history == [tuple(event) for event in events], (identifier, history, events)

    def unscoped(doc, role):
        named = set(doc[2].marked("resource-details"))
        return [node for node in doc[2].marked(role) if named.isdisjoint(node.ancestors())]

    def default_view(doc):
        count = web_one(unscoped(doc, "available"), "default availability")
        view = count.attrs.get("data-booking-value", count.text().strip())
        assert count.text().strip() and view.isdecimal() and int(view) == remaining[default], (doc[0], view)

    def booking_detail(doc, record):
        node = section(doc, "details")
        if node is None:
            return None
        timeline = next(iter(node.marked("history")), None)
        operation, key, quantity = record["events"][-1]
        status = "cancelled" if operation == "cancel" else "active"
        observed = tuple(web_fact(node, role, exclude=timeline) for role in ("id", "key", "quantity", "status"))
        return doc if observed == (str(record["id"]), key, quantity, status) else None

    def verify_detail(doc, record):
        assert booking_detail(doc, record), (doc[:2], record)
        _, history = web.region(doc, "history")
        observed = [tuple(web_fact(event, role) for role in ("operation", "key", "quantity"))
                    for event in history.marked("event")]
        assert observed == [tuple(event) for event in record["events"]], (observed, record)

    def checkpoint():
        verify_api()
        home = web.get(entry)
        default_view(home)
        operator = web_one(unscoped(home, "operator"), "operator")
        default_view(web.get(web.link(home, operator)))
        listing = web_one(unscoped(home, "list"), "legacy list")
        if listing.tag == "a":
            home, listing = web.region(web.get(web.link(home, listing)), "list")
        links = {default: verify_rows(rows(home, listing))}
        _, urls = catalog_items(web.get(entry))
        for name, url in urls.items():
            doc, node = resource(url, name)
            assert web_fact(node, "available") == remaining[name], (name, remaining)
            links[name] = verify_rows(rows(*scoped_list(doc, node)), name)
        for record in bookings.values():
            op, key, _ = record["events"][-1]
            if op != "cancel":
                target = web.get(links[record["pool"]][key])
                verify_detail(target, record)
            if record.get("bookmark"):
                target = web.get(record["bookmark"])
                verify_detail(target, record)
        verify_api()  # GET links and refreshes must be read-only.
        return urls, links

    def add_form(doc):
        return find(doc, lambda page: form(page, "add-resource"), "add-resource", "catalog", "operator", "home")

    def creation(doc, scope=None):
        nodes = scope.marked("create") if scope is not None else unscoped(doc, "create")
        control = web_one(nodes, "booking creation")
        if control.tag == "a":
            return find(web.get(web.link(doc, control)), lambda page: form(page, "create"), "create")
        return doc, control

    def native_booking(rendered, key, quantity, *, invalid=False):
        return web.form(*rendered, {"key": key, "quantity": str(quantity)}, invalid=invalid)

    def named_booking(url, name, key, quantity, *, invalid=False):
        return native_booking(creation(*resource(url, name)), key, quantity, invalid=invalid)

    def result(post, *, refusal=False):
        page = web.result(post)
        assert 200 <= page[1] < 500, page[:2]
        assert any(n.text().strip() for n in page[2].marked("error")) == refusal, page[:2]
        if post[1] in web.redirects:
            web.get(web.local(post[0], post[2]["Location"]))
        return page

    def refused_booking(post):
        page = result(post, refusal=True)
        return find(page, lambda doc: form(doc, "create"), *browse_links, "create")

    def booked(post, record):
        return find(result(post), lambda doc: booking_detail(doc, record), *browse_links)

    def created(pool, identifier, key, quantity):
        assert all(record["id"] != identifier for record in bookings.values()), identifier
        record = bookings[key] = {"pool": pool, "id": identifier, "aliases": [key],
                                  "events": [("create", key, quantity)]}
        remaining[pool] -= quantity
        return record

    def observe_creation(pool, key, quantity):
        # Read the committed POST by key, not via the result GET or a retry.
        body = api("/reservations/by-key", {"key": key})
        assert project(body, "key", "quantity") == (key, quantity), body
        return created(pool, body["id"], key, quantity)

    def adjust(pool, path, payload, delta, **facts):
        receipt = api(path, payload, method="DELETE" if payload is None else None)
        assert all(receipt[field] == value for field, value in facts.items()), (path, receipt, facts)
        remaining[pool] += delta
        receipts.append((path, payload, receipt))
        return receipt

    def replay_receipts(*, cancelled=None):
        for path, payload, body in receipts:
            if cancelled is not None and path.startswith(route(cancelled) + "/"):
                api(path, payload, 410)  # Cancellation takes precedence over earlier management receipts.
            else:
                assert api(path, payload, method="DELETE" if payload is None else None) == body, (path, body)

    if phase == "before":
        legacy_key, legacy_alias = "pre-catalog booking", "pre-catalog transfer"
        legacy = created(default, api("/reservations", {"key": legacy_key, "quantity": 3}, 201)["id"],
                         legacy_key, 3)
        identifier = legacy["id"]
        p = route(identifier)
        adjust(default, "/stock/restock", {"key": "default addition", "quantity": 2}, 2, remaining=4)
        adjust(default, "/stock/withdraw", {"key": "default withdrawal", "quantity": 1}, -1, remaining=3)
        adjust(default, p + "/release", {"key": "legacy release", "quantity": 1}, 1, quantity=2)
        adjust(default, p + "/extend", {"key": "legacy top-up", "quantity": 1}, -1, quantity=3)
        adjust(default, p + "/transfer", {"from_key": legacy_key, "to_key": legacy_alias}, 0,
               id=identifier, key=legacy_alias, quantity=3)
        legacy["events"] += [("release", legacy_key, 2), ("extend", legacy_key, 3), ("transfer", legacy_alias, 3)]
        legacy["aliases"].append(legacy_alias)
        # The catalog may also show the default. Named-resource checks neither
        # require nor forbid that entry, and never assert its label or URL.
        _, items = catalog_rows(web.get(entry))
        assert len(items) <= 1, items
        baseline = [name for name, _ in items]
        _, links = checkpoint()
        legacy["bookmark"] = links[default][legacy_alias]

        rendered = add_form(web.get(entry))
        # Supervisory correction (CO2-007-G3, owner-authorized): zero-capacity handling is not prescribed.
        for name, value in (("   ", "2"), (room, "1.5")):
            post = web.exchange(*web.form(*rendered, {"resource-name": name, "capacity": value}, invalid=True))
            checkpoint()
            rendered = add_form(result(post, refusal=True))
        for name, capacity in ((room, 2), (kit, 4)):
            post = web.exchange(*web.form(*rendered, {"resource-name": name, "capacity": str(capacity)}))
            remaining[name] = capacity
            # Observe the committed resource from a separate browser before
            # navigating the submitting browser to its result.
            submitting_browser = web
            web = BookingHTTP()
            try:
                urls, _ = checkpoint()
            finally:
                web = submitting_browser

            def added(doc):
                return doc if (resource_region(doc, name) is not None or any(
                    web_fact(row, "resource-name") == name for row in doc[2].marked("resource-row"))) else None

            find(result(post), added, *browse_links, "add-resource")
            checkpoint()
            if name == room:
                rendered = add_form(web.get(entry))

        # Exact-capacity race: one booking, one refusal; available and inline
        # rows must agree at the response's point in the real-time order.
        room_url = urls[room]
        keys = ["room request one", "room request two"]
        drafts = [named_booking(room_url, room, key, 2) for key in keys]
        checkpoint()
        first, second, (view, region) = simultaneous(lambda: web.exchange(*drafts[0]),
                                                      lambda: web.exchange(*drafts[1]),
                                                      lambda: resource(room_url, room))
        statuses = [request("/reservations/by-key", {"key": key})[0] for key in keys]
        assert sorted(statuses) == [200, 404], statuses
        winner = statuses.index(200)
        won, lost = ((first, second), (second, first))[winner]
        key, losing_key = keys[winner], keys[1 - winner]
        record = observe_creation(room, key, 2)
        listing = web_one(region.marked("list"), "resource booking list")
        inline = listing.tag != "a"
        allowed = []
        if view[3][0] <= won[4][1]:
            allowed.append((2, [] if inline else None))
        if view[3][1] >= won[4][0]:
            allowed.append((0, [(key, 2)] if inline else None))
        observed = (web_fact(region, "available"),
                    [(k, q) for k, q, _ in rows(view, listing)] if inline else None)
        assert observed in allowed, (observed, allowed)
        _, links = checkpoint()
        record["bookmark"] = links[room][key]
        booked(won, record)
        refused_booking(lost)
        # Stock-aware controls may not offer the original amount when sold out.
        # Deliberately submit that native payload to verify server-side replay.
        booked(web.exchange(*named_booking(room_url, room, key, 2, invalid=True)), record)
        checkpoint()

        identifier = record["id"]
        p = route(identifier)
        api(p + "/extend", {"key": "no room stock", "quantity": 1}, 409)
        adjust(room, p + "/release", {"key": "release room unit", "quantity": 1}, 1, quantity=1)
        record["events"].append(("release", key, 1))
        checkpoint()
        refused_booking(web.exchange(*named_booking(room_url, room, key, 1)))  # Fits but differs from original.
        checkpoint()
        adjust(room, p + "/extend", {"key": "no room stock", "quantity": 1}, -1, quantity=2)
        record["events"].append(("extend", key, 2))
        checkpoint()
        moved = "transferred room key"
        api(p + "/transfer", {"from_key": key, "to_key": legacy_key}, 409)
        transfer = find(web.get(record["bookmark"]), lambda doc: form(doc, "transfer"), *browse_links, "transfer")
        values = {"to-key": moved}
        if any(node.tag in {"input", "select", "textarea"} and "readonly" not in node.attrs
               for node in transfer[0][2].marked("from-key")):
            values["from-key"] = key
        post = web.exchange(*web.form(*transfer, values))
        record["aliases"].append(moved)
        record["events"].append(("transfer", moved, 2))
        checkpoint()
        booked(post, record)
        adjust(room, p + "/transfer", {"from_key": key, "to_key": moved}, 0, id=identifier, key=moved, quantity=2)
        # The requested quantity fits the kit, but the room owns the alias.
        refused = web.exchange(*named_booking(urls[kit], kit, moved, 2))
        checkpoint()
        refused_booking(refused)
        api("/reservations", {"key": "no default stock", "quantity": 4}, 409)
        assert request("/reservations/by-key", {"key": "no default stock"})[0] == 404
        for kit_key, quantity in (("kit cancelled", 2), ("kit active", 3)):
            post = web.exchange(*named_booking(urls[kit], kit, kit_key, quantity))
            equipment = observe_creation(kit, kit_key, quantity)
            checkpoint()
            booked(post, equipment)
            if quantity == 2:
                adjust(kit, route(equipment["id"]), None, quantity, status="cancelled", quantity=quantity)
                equipment["events"].append(("cancel", kit_key, quantity))
                checkpoint()
        replay_receipts()
        checkpoint()
        saved.write_text(json.dumps([remaining, bookings, receipts, baseline, key, losing_key]))
        return

    remaining, bookings, receipts, baseline, key, losing_key = json.loads(saved.read_text())
    urls, _ = checkpoint()  # Read persisted state before any operation can reconstruct it.
    record = bookings[key]
    replay_receipts()
    for existing in bookings.values():
        cancelled = existing["events"][-1][0] == "cancel"
        for alias in existing["aliases"]:
            original_quantity = existing["events"][0][2]
            reply = api("/reservations", {"key": alias, "quantity": original_quantity}, 409 if cancelled else 200)
            if not cancelled:
                assert reply["id"] == existing["id"], reply
                api("/reservations", {"key": alias, "quantity": 1}, 409)
    current_alias = record["events"][-1][1]
    booked(web.exchange(*named_booking(urls[room], room, current_alias, 2, invalid=True)), record)
    checkpoint()

    detail = web.get(record["bookmark"])
    doc, form_node = web.region(detail, "cancel")
    native = web.form(doc, form_node)
    post = web.exchange(*native)
    key_now, balance = record["events"][-1][1:]
    remaining[room] += balance
    record["events"].append(("cancel", key_now, balance))
    checkpoint()
    page = result(post)
    find(page, lambda page: booking_detail(page, record) or section(page, "list"), *browse_links)
    assert not web.get(record["bookmark"])[2].marked("cancel")
    adjust(room, route(record["id"]), None, 0, status="cancelled", quantity=balance)
    refused_booking(web.exchange(*named_booking(urls[room], room, current_alias, 2)))
    checkpoint()

    # The same logical request that lost before restart can now spend the
    # refunded units. Obtain fresh markup rather than assuming token lifetime.
    post = web.exchange(*named_booking(urls[room], room, losing_key, 2))
    new = observe_creation(room, losing_key, 2)
    checkpoint()
    booked(post, new)

    rendered = creation(web.get(entry))
    post = web.exchange(*native_booking(rendered, "new default browser booking", 1))
    new = observe_creation(default, "new default browser booking", 1)
    checkpoint()
    booked(post, new)
    payload = {"key": "new default JSON booking", "quantity": 1}
    created(default, api("/reservations", payload, 201)["id"], payload["key"], 1)
    adjust(default, "/stock/restock", {"key": "next default addition", "quantity": 2}, 2, remaining=3)
    adjust(default, "/stock/withdraw", {"key": "next default withdrawal", "quantity": 1}, -1, remaining=2)
    replay_receipts(cancelled=record["id"])  # Check both historical receipts and cancellation precedence.
    checkpoint()


def check_dates(phase, saved, *, resource_fixture=False, on_restart=None, semantic=None):
    web = BookingHTTP()
    room, kit = "Studio Café", "Projector kit"
    day, next_day = "2032-02-29", "2032-03-01"
    capacities = {room: 4, kit: 3}
    routes = ("home", "operator", "catalog", "resource-open", "list", "open")
    records, receipts = [], []
    stock = 5
    cancelled = None

    def api(path, payload=None, status=200, *, method=None, body=False):
        actual, reply = request(path, payload, method=method, read_limit=None,
                                skip_body_for=(status,) if status >= 400 and not body else ())
        assert actual == status, (path, payload, actual, status, reply)
        return reply

    def path(record):
        return "/reservations/" + quote(str(record["id"]), safe="")

    def lookup(key, status=200):
        return api("/reservations/by-key", {"key": key}, status, body=status == 410)

    def facts(obj, *keys):
        return [obj[key] for key in keys]

    def active():
        return [r for r in records if r["events"][-1][0] != "cancel"]

    def balance(name, when):
        return capacities[name] - sum(r["events"][-1][2] for r in active()
                                      if (r["name"], r["date"]) == (name, when))

    def business_state():
        assert api("/stock")["remaining"] == stock
        actual = [facts(row, "id", "key", "quantity") for row in api("/reservations")]
        expected = [[r["id"], *r["events"][-1][1:]] for r in active()]
        assert len(actual) == len(expected) and all(row in actual for row in expected), (actual, expected)
        for r in records:
            op, key, qty = r["events"][-1]
            status = 410 if op == "cancel" else 200
            reply = api(path(r), status=status, body=status == 410)
            if status == 410:
                assert reply["error"] == "cancelled", reply
            else:
                assert facts(reply, "id", "key", "quantity") == [r["id"], key, qty], reply
            for alias in r["aliases"]:
                assert lookup(alias, status) == reply, alias
            history = [facts(event, "operation", "key", "quantity") for event in api(path(r) + "/history")]
            assert history == r["events"], (history, r)

    def is_day(value):
        try:
            return date.fromisoformat(value).isoformat() == value
        except ValueError:
            return False

    def shown_date(node):
        assert node.text().strip(), (node.attrs, "date/scope is not displayed")
        return node.attrs.get("data-booking-value", node.attrs.get("datetime") if node.tag == "time"
                              and "datetime" in node.attrs else node.text().strip().lower())

    def date_fact(region, *, exclude=()):
        dates = [n for n in region.marked("date") if n.tag not in {"input", "textarea", "select"}
                 and not any(p in exclude for p in n.ancestors())]
        if dates:
            return shown_date(web_one(dates, "displayed date"))
        return None

    def section(doc, role):
        return next((node for node in doc[2].marked(role) if node.tag != "a"), None)

    def offered(start, goal, roles, *, required=True):
        pending, seen = [start], set()  # An inline POST and a GET may share a URL.
        for item in pending:
            doc = web.get(item) if isinstance(item, str) else item
            if (found := goal(doc)) is not None:
                return found
            for role in roles:
                for link in doc[2].marked(role):
                    if link.tag == "a" and (url := web.link(doc, link)) not in seen:
                        pending.append(url)
                        seen.add(url)
        assert not required, (start[0], "no offered route", roles)
        return None

    def controls(doc, form, marker):
        return [node for node in doc[2].nodes() if node.attrs.get("data-booking") == marker
                and ((form.attrs.get("id") and node.attrs["form"] == form.attrs["id"])
                     if "form" in node.attrs else form in node.ancestors())]

    def form_on(doc, role):
        return next(((doc, n) for n in doc[2].marked(role) if n.tag == "form"), None)

    def draft(start, role):
        return offered(start, lambda doc: form_on(doc, role), (role, *routes))

    def notice(post, refusal=False):
        page = web.result(post)
        assert 200 <= page[1] < 500 and any(n.text().strip() for n in page[2].marked("error")) == refusal, page[:2]
        return page

    def catalog_at(when):
        def target(doc):
            region = section(doc, "catalog")
            if region is not None:
                rows = region.marked("resource-row")
                if date_fact(region, exclude=rows) == when or (rows and all(date_fact(r) == when for r in rows)):
                    return doc, region
            return None

        def chooser(doc, form):
            parts = dict(zip(("date-year", "date-month", "date-day"), when.split("-")))
            if controls(doc, form, "date"):
                return [{"date": when if when != "undated" else ""}]
            if len(parts) == 3 and all(controls(doc, form, part) for part in parts):
                # Native selects may use padded or unpadded numeric values.
                return [parts, {k: str(int(v)) for k, v in parts.items()}]
            if when == "undated" and all(controls(doc, form, part) for part in
                                         ("date-year", "date-month", "date-day")):
                return [dict.fromkeys(("date-year", "date-month", "date-day"), "")]
            return [{}]

        def choose(doc):
            if found := target(doc):
                return found
            widgets = doc[2].marked("date-view")
            for widget in widgets:
                if widget.tag == "a":
                    continue
                form = widget if widget.tag == "form" else next((n for n in doc[2].nodes()
                    if n.tag == "form" and widget in controls(doc, n, "date-view")), None)
                if form is None:
                    continue
                if widget is form:
                    submitters = [n for n in doc[2].nodes() if n.tag in {"button", "input"}
                                  and n.attrs.get("type", "submit" if n.tag == "button" else "text")
                                  in {"submit", "image"} and not n.hidden()
                                  and ((form.attrs.get("id") and n.attrs["form"] == form.attrs["id"])
                                       if "form" in n.attrs else form in n.ancestors())]
                else:
                    submitters = [widget]
                for submitter in submitters or [None]:
                    for values in chooser(doc, form):
                        try:
                            get = web.form(doc, form, values, method="get", submitter=submitter)
                        except AssertionError:
                            continue  # A different offered control may work.
                        result = web.get(*get)
                        if found := offered(result, target, ("catalog",), required=False):
                            return found
            return None

        def links(doc):
            for n in doc[2].marked("catalog") + doc[2].marked("operator") + doc[2].marked("date-view"):
                if n.tag == "a":
                    value = n.attrs.get("data-booking-value")
                    if n.attrs.get("data-booking") != "date-view" or value in (None, when):
                        yield web.link(doc, n)

        pending, seen = [web.origin], {web.origin}
        for url in pending:
            doc = web.get(url)
            if found := choose(doc):
                return found
            for target_url in links(doc):
                if target_url not in seen:
                    pending.append(target_url)
                    seen.add(target_url)
        raise AssertionError((when, "no catalog reached; verify unsupported native controls directly"))

    def resources(doc, catalog, when):
        rows = catalog.marked("resource-row")
        named = [n for n in rows if web_fact(n, "resource-name") not in defaults]
        assert sorted(web_fact(n, "resource-name") for n in named) == sorted(capacities), rows
        urls = {}
        for row in named:
            name = web_fact(row, "resource-name")
            assert int(web_fact(row, "capacity")) == capacities[name], name
            assert web_fact(row, "available") == balance(name, when), (name, when, balance(name, when))
            urls[name] = web.link(doc, web_one(row.marked("resource-open"), "resource-open"))
        return urls

    def resource_section(doc, name):
        def name_of(node):
            nested = node.marked("list") + node.marked("row")
            fact = web_one([n for n in node.marked("resource-name")
                            if not any(p in nested for p in n.ancestors())], "resource name")
            assert fact.text().strip(), name
            return fact.attrs.get("data-booking-value", fact.text().strip())

        return web_one([n for n in doc[2].marked("resource-details") if name_of(n) == name],
                       "resource details")

    def resource(url, name, when):
        doc = web.get(url)
        node = resource_section(doc, name)
        shown = date_fact(node, exclude=node.marked("list") + node.marked("row"))
        assert shown == when or (when == "undated" and shown is None), (url, shown, when)
        assert web_fact(node, "available", exclude=next(iter(node.marked("list")), None)) == balance(name, when)
        return doc, node

    def detail(doc, record):
        node = section(doc, "details")
        if node is None:
            return None
        timeline = next(iter(node.marked("history")), None)
        op, key, qty = record["events"][-1]
        if [web_fact(node, role, exclude=timeline) for role in ("id", "key", "quantity", "status")] != [
                str(record["id"]), key, qty, "cancelled" if op == "cancel" else "active"]:
            return None
        shown = date_fact(node, exclude=(timeline,))
        if record["date"] != "undated":
            assert shown == record["date"] and web_fact(node, "resource-name", exclude=timeline) == record["name"], doc[0]
        else:
            assert shown in (None, "undated"), (doc[0], shown)
        return doc

    def verify_detail(doc, record):
        assert detail(doc, record), (doc[:2], record)
        _, timeline = web.region(doc, "history")
        assert [[web_fact(n, k) for k in ("operation", "key", "quantity")] for n in timeline.marked("event")] == record["events"]

    def listing(doc, node, expected, *, scope=None):
        label = node
        if node.tag == "a":
            doc, node = web.region(web.get(web.link(doc, node)), "list")
        if scope:
            assert (any(n.attrs.get("data-booking-value") == scope and n.text().strip()
                        for n in (label, node)) or date_fact(node, exclude=node.marked("row")) == scope), (doc[0], scope)
        by_key = {r["events"][-1][1]: r for r in expected}
        rows = node.marked("row")
        keys = sorted(web_fact(row, "key") for row in rows)
        assert keys == sorted(by_key), (doc[0], "resource list keys", keys, sorted(by_key))
        for row in rows:
            key = web_fact(row, "key")
            r = by_key[key]
            assert web_fact(row, "quantity") == r["events"][-1][2]
            name = web_fact(row, "resource-name")
            assert name == r["name"] if r["name"] is not None else name not in capacities, name
            shown = date_fact(row)
            assert shown == r["date"] or (r["date"] == "undated" and shown is None), (key, shown)
            verify_detail(web.get(web.link(doc, web_one(row.marked("open"), "open"))), r)

    def checkpoint():
        business_state()
        for when in (day, next_day, "undated"):
            doc, catalog = catalog_at(when)
            for name, url in resources(doc, catalog, when).items():
                page, region = resource(url, name, when)
                lists = region.marked("list")
                assert lists or when != "undated", (page[0], "missing existing resource list")
                unfiltered = False
                for node in lists:
                    scope = node.attrs.get("data-booking-value")
                    assert scope is None or scope == "undated" or is_day(scope), (page[0], scope)
                    unfiltered |= scope is None
                    listing(page, node, [r for r in active() if r["name"] == name and
                                         (scope is None or r["date"] == scope)], scope=scope)
                if when == "undated":
                    assert unfiltered, (page[0], "missing unfiltered resource list")
        home = web.get(web.origin)

        def legacy(role):
            return web_one([n for n in home[2].marked(role) if not any(
                p.attrs.get("data-booking") in {"resource-details", "catalog"} for p in n.ancestors())], role)
        available = legacy("available")
        assert available.text().strip() and int(available.attrs.get("data-booking-value", available.text().strip())) == stock
        operator = web.get(web.link(home, legacy("operator")))
        assert any(n.text().strip() and n.attrs.get("data-booking-value", n.text().strip()) == str(stock)
                   for n in operator[2].marked("available")), operator[0]
        listing(home, legacy("list"), active())
        for r in records:
            if r.get("bookmark"):
                verify_detail(web.get(r["bookmark"]), r)
        business_state()

    def race_snapshot(doc, winner, before, after):
        node = resource_section(doc, room)
        lists = [n for n in node.marked("list") if n.tag != "a"]
        scope = date_fact(node, exclude=node.marked("list") + node.marked("row"))
        assert scope == day, (doc[0], scope)
        available = web_fact(node, "available", exclude=next(iter(node.marked("list")), None))
        states = []
        if doc[-1][0] <= winner[-1][1]:
            states.append((1, before))
        if winner[-1][0] <= doc[-1][1]:
            states.append((0, after))

        def matches(state):
            count, bookings = state
            return count == available and all(
                sorted((web_fact(row, "key"), web_fact(row, "quantity"), date_fact(row) or "undated")
                       for row in listing.marked("row")) ==
                sorted(item for item in bookings if listing.attrs.get("data-booking-value") in (None, item[2]))
                for listing in lists)

        assert any(map(matches, states)), (doc[0], available, states, "inconsistent resource snapshot")

    def create_draft(name, when):
        if name is None:
            return draft(web.get(web.origin), "create")
        doc, region = catalog_at(when)
        page, node = resource(resources(doc, region, when)[name], name, when)
        for control in node.marked("create"):
            if control.tag == "form":
                return page, control
            if control.tag == "a":
                return offered(web.get(web.link(page, control)), lambda p: form_on(p, "create"), ("create",))
        raise AssertionError((page[0], "missing booking journey"))

    def submission(rendered, key, quantity, *, invalid=False):
        doc, form = rendered
        values = {"quantity": str(quantity)}
        logical = form.attrs.get("data-booking-key")
        field = None if logical is not None else web_one(controls(doc, form, "key"), "request key")
        if field is not None and not field.hidden() and not ({"readonly", "disabled"} & field.attrs.keys()):
            values["key"] = key
        native = web.form(doc, form, values, invalid=invalid)
        if field is not None:
            logical, = [value for name, value in native[1] if name == field.attrs["name"]]
        assert logical, (doc[0], "empty logical request key")
        return native, logical

    def transfer_form(rendered, source, target):
        doc, form = rendered
        values = {"to-key": target}
        if any(not n.hidden() and not ({"readonly", "disabled"} & n.attrs.keys())
               for n in controls(doc, form, "from-key")):
            values["from-key"] = source
        return web.form(doc, form, values)

    def add_alias(record, alias):
        record["aliases"].append(alias)
        record["events"].append(["transfer", alias, record["events"][-1][2]])

    def serial_winner(winner, loser):
        # Either winner is legal when the requests overlap, but not if the
        # losing request had already finished before the winner even started.
        assert winner[-1][0] <= loser[-1][1], (winner[-1], loser[-1])

    def creation(name, when, key, qty, *, invalid=False):
        native, logical = submission(create_draft(name, when), key, qty, invalid=invalid)
        assert logical == key, (logical, key)
        return native

    def remember(name, when, key, qty):
        reply = lookup(key)
        assert facts(reply, "key", "quantity") == [key, qty]
        assert all(r["id"] != reply["id"] for r in records), reply
        r = dict(id=reply["id"], name=name, date=when, aliases=[key], events=[["create", key, qty]])
        records.append(r)
        return r

    def booked(post, record):
        business_state()  # Observe POST commit independently of any result GET.
        page = notice(post)
        found = offered(page, lambda doc: detail(doc, record), routes)
        verify_detail(found, record)
        # Save a GET route, not an inline POST receipt address.
        if not record.get("bookmark"):
            candidate = web.get(found[0]) if found is not page or post[1] in web.redirects else None
            if candidate is not None and detail(candidate, record):
                record["bookmark"] = candidate[0]
            else:
                start = web.get(web.origin) if record["name"] is None else catalog_at("undated")[0]
                saved_page = offered(start, lambda doc: detail(doc, record), routes)
                record["bookmark"] = saved_page[0]
        business_state()

    def refused(post, *, recover=None):
        business_state()
        page = notice(post, refusal=True)
        if recover is not None:
            return offered(page, lambda doc: form_on(doc, recover), (recover, *routes))
        return page

    def create(name, when, key, qty):
        post = web.exchange(*creation(name, when, key, qty))
        r = remember(name, when, key, qty)
        booked(post, r)
        return r

    def operation(endpoint, payload, *, method=None):
        reply = api(endpoint, payload, method=method)
        receipts.append([endpoint, payload, method, reply])
        return reply

    def cancel_record(record):
        _, key, qty = record["events"][-1]
        receipt = operation(path(record), None, method="DELETE")
        assert facts(receipt, "id", "key", "quantity", "status") == [record["id"], key, qty, "cancelled"]
        record["events"].append(["cancel", key, qty])

    def retries():
        for endpoint, payload, method, receipt in reversed(receipts):
            role = endpoint.removeprefix(path(cancelled) + "/")
            if role in {"extend", "release", "transfer"}:
                reply = api(endpoint, payload, 410, body=True)
                if role == "extend":
                    assert isinstance(reply, dict), reply
            else:
                assert api(endpoint, payload, method=method) == receipt, endpoint

    if resource_fixture:
        def plain_catalog():
            # Reproduce the direct catalog journey without ever selecting a date.
            return offered(web.get(web.origin), lambda doc: (doc, n) if
                           (n := section(doc, "catalog")) is not None else None,
                           ("catalog", "operator"))

        # Standalone restoration probe and reusable protected-store fixture.
        # In particular, do not ask for customers, reports or a download here.
        def read_resource_list():
            doc, catalog = plain_catalog()
            row = web_one([n for n in catalog.marked("resource-row")
                           if web_fact(n, "resource-name") == room], "plain catalog entry")
            url = web.link(doc, web_one(row.marked("resource-open"), "plain resource link"))
            page, region = resource(url, room, "undated")
            lists = region.marked("list")
            assert any(n.attrs.get("data-booking-value") is None for n in lists), (
                page[0], "missing all-date active list")
            for node in lists:
                scope = node.attrs.get("data-booking-value")
                assert scope in (None, "undated") or is_day(scope), (page[0], scope)
                expected = [r for r in active() if r["name"] == room and scope in (None, r["date"])]
                listing(page, node, expected, scope=scope)

        def observe(path, payload=None, method=None):
            status, raw = request(path, payload, method=method, read_limit=None, decode=bytes.decode)
            return [status, raw]

        assert phase in {"before", "verify", "after"}, phase
        if phase == "before":
            _, catalog = plain_catalog()
            defaults = [web_fact(row, "resource-name") for row in catalog.marked("resource-row")]
            capacities["Unused mission resource"] = 2
            if semantic:
                semantic.start(web)
            for name, capacity in capacities.items():
                notice(web.exchange(*web.form(*draft(web.get(web.origin), "add-resource"),
                                              {"resource-name": name, "capacity": str(capacity)})))
            fixture = [
                (None, "undated", "Mission legacy default", 2),
                (room, "undated", " Mission undated + café ", 2),
                (room, day, "Mission leap day", 2),
                (room, next_day, "Mission next day", 1),
                (kit, day, "Mission other resource", 1),
                (room, day, "Mission cancelled", 2 if semantic else 1),
            ]
            if semantic:
                # A different nonzero cell and a same-cell sum, in addition to
                # the undated, idle, and customerless controls.
                fixture.insert(-1, (kit, next_day, "Mission second customer", 2))
            for name, when, key, qty in fixture:
                customer = semantic.assignee(key) if semantic else None
                if customer is None:
                    post = web.exchange(*creation(name, when, key, qty))
                else:
                    post = semantic.driver.book(web, name, when, key, qty, customer)
                if name is None:
                    stock -= qty
                record = remember(name, when, key, qty)
                if semantic:
                    record["customer"] = customer
                    business_state()  # Before following this submission's result.
                    if customer is not None:
                        semantic.check_bookings(BookingHTTP(), records, verify_detail)
                # The cancelled booking needs its pre-cancellation bookmark. Do
                # not navigate the active resource list to finish its own setup.
                if key == "Mission cancelled":
                    result = notice(post)
                    found = offered(result, lambda doc: detail(doc, record), routes)
                    if found is not result or post[1] in web.redirects:
                        if detail(web.get(found[0]), record):
                            record["bookmark"] = found[0]
                else:
                    notice(post)

            def commit(path, payload=None, method=None):
                status, raw = observe(path, payload, method)
                assert status == 200, (path, status, raw)
                receipts.append([path, payload, method, raw])

            commit("/stock/restock", {"key": " Mission restock + ", "quantity": 4})
            commit("/stock/withdraw", {"key": "Mission withdrawal", "quantity": 1})
            stock += 3
            record = records[1]
            key = record["aliases"][0]
            commit(path(record) + "/release", {"key": "Mission release", "quantity": 1})
            record["events"].append(["release", key, 1])
            commit(path(record) + "/extend", {"key": "Mission top-up", "quantity": 2})
            record["events"].append(["extend", key, 3])
            alias = " Mission moved & café + "
            commit(path(record) + "/transfer", {"from_key": key, "to_key": alias})
            add_alias(record, alias)
            cancelled = records[-1]
            if semantic:
                semantic.check_utilization(web, capacities, records)
                commit(path(cancelled) + "/release", {"key": "Mission pre-cancel release", "quantity": 1})
                cancelled["events"].append(["release", "Mission cancelled", 1])
                commit(path(cancelled) + "/transfer", {"from_key": "Mission cancelled", "to_key": "Mission cancelled alias"})
                add_alias(cancelled, "Mission cancelled alias")
                semantic.edit(web)
                semantic.observe(web, stock, capacities, records, receipts, verify_detail)
            commit(path(cancelled), method="DELETE")
            cancelled["events"].append(["cancel", cancelled["aliases"][-1], 1])
        else:
            stock, defaults, capacities, records, receipts, *customer_state = json.loads(saved.read_text())
            if semantic:
                semantic.customers, = customer_state
            else:
                assert not customer_state, "Use the semantic driver in both phases"

        read_resource_list()
        business_state()
        if semantic:
            semantic.observe(web, stock, capacities, records, receipts, verify_detail)
            business_state()
        if phase == "before":
            # Save stable GET links only after independently checking the list.
            start, _ = catalog_at("undated")
            for record in records:
                if not record.get("bookmark"):
                    found = offered(start if record["name"] else web.get(web.origin),
                                    lambda doc: detail(doc, record), routes, required=False)
                    if found is not None:
                        record["bookmark"] = found[0]
            observations = [stock, defaults, capacities, records, receipts]
            if semantic:
                observations.append(semantic.customers)
            saved.write_text(json.dumps(observations, indent=2))
        else:
            for record in records:
                if record.get("bookmark"):
                    verify_detail(web.get(record["bookmark"]), record)
            for when in ("undated", day, next_day):
                doc, catalog = catalog_at(when)
                for name, url in resources(doc, catalog, when).items():
                    resource(url, name, when)
            if phase == "verify":  # Read-only upgrade checkpoint before testing retries.
                return
            if on_restart is not None:
                on_restart()
            # All prior state was observed before sending the first retry. Use
            # the same lossless decoder for the old and new JSON receipt.
            def numbers(text):
                return json.loads(text, parse_int=Decimal, parse_float=Decimal)

            for endpoint, payload, method, original in receipts:
                gone = (endpoint.startswith(path(records[-1]) + "/") and
                        endpoint.rsplit("/", 1)[-1] in {"release", "extend", "transfer"})
                status, raw = observe(endpoint, payload, method)
                if gone:
                    assert status == 410 and isinstance(numbers(raw), dict), (endpoint, status, raw)
                else:
                    assert status == 200 and mission_equal(numbers(raw), numbers(original)), (endpoint, original, status, raw)
            if semantic:
                for record in active():
                    for alias in record["aliases"]:
                        reply = api("/reservations", {"key": alias, "quantity": record["events"][0][2]})
                        assert reply["id"] == record["id"], (alias, reply)
                for alias in records[-1]["aliases"]:
                    api("/reservations", {"key": alias, "quantity": records[-1]["events"][0][2]}, 409)
                semantic.observe(web, stock, capacities, records, receipts, verify_detail)
            business_state()
        return

    if phase == "before":
        doc, region = offered(web.get(web.origin), lambda doc: (doc, n) if (n := section(doc, "catalog"))
                              is not None else None, ("catalog", "operator"))
        defaults = [web_fact(row, "resource-name") for row in region.marked("resource-row")]
        assert len(defaults) <= 1, defaults
        for name, capacity in capacities.items():
            post = web.exchange(*web.form(*draft(web.get(web.origin), "add-resource"),
                                           {"resource-name": name, "capacity": str(capacity)}))
            notice(post)
        stock -= 2
        create(None, "undated", "G4 old default", 2)
        assert operation("/stock/restock", {"key": "G4 restock", "quantity": 2})["remaining"] == 5
        assert operation("/stock/withdraw", {"key": "G4 withdraw", "quantity": 1})["remaining"] == 4
        stock = 4
        create(room, "undated", "G4 undated studio", 1)
        create(room, next_day, "G4 other day", 1)
        create(kit, day, "G4 dated kit", 1)
        checkpoint()

        key = "G4 original"
        rendered = create_draft(room, day)
        native, logical = submission(rendered, key, 2)
        assert logical == key
        # Probe the actual POST fields only when the form exposes a day (including
        # hidden carried fields). Do not invent URL parameters for opaque choices.
        date_fields = [(role, field.attrs.get("name")) for role in ("date", "date-day")
                       for field in controls(*rendered, role)]
        for role, field in date_fields:
            if field and any(name == field for name, _ in native[1]):
                invalid = "2032-02-30" if role == "date" else "30"
                bad = [(name, invalid if name == field else value) for name, value in native[1]]
                post = web.exchange(native[0], bad, native[2])
                lookup(key, 404)
                correction = refused(post, recover="create")
                checkpoint()
                native, logical = submission(correction, key, 2)
                assert logical == key
                break
        post = web.exchange(*native)
        cancelled = remember(room, day, key, 2)
        booked(post, cancelled)
        survivor = create(room, day, "G4 second active", 1)
        checkpoint()  # Two bookings share a day; other scopes still have their own balances.
        over = "G4 over capacity"
        post = web.exchange(*creation(room, day, over, 2, invalid=True))
        lookup(over, 404)
        refused(post, recover="create")
        checkpoint()

        # Compete for the last unit with different operations. Check committed
        # quantity, binding and history before following either result.
        rival = "G4 competing creation"
        extend_draft, op_key = submission(draft(web.get(cancelled["bookmark"]), "extend"), "G4 extend", 1)
        payload = {"key": op_key, "quantity": 1}
        endpoint = path(cancelled) + "/extend"
        claim = creation(room, day, rival, 1)
        doc, region = catalog_at(day)
        selected_url = resources(doc, region, day)[room]
        before = [(r["events"][-1][1], r["events"][-1][2], r["date"]) for r in active() if r["name"] == room]
        post, topup, snapshot = simultaneous(lambda: web.exchange(*claim), lambda: web.exchange(*extend_draft),
                                              lambda: web.get(selected_url))
        if api(path(cancelled))["quantity"] == 3:
            serial_winner(topup, post)
            race_snapshot(snapshot, topup, before, [(k, 3 if k == key else q, d) for k, q, d in before])
            cancelled["events"].append(["extend", key, 3])
            lookup(rival, 404)
            booked(topup, cancelled)
            refused(post, recover="create")
        else:
            serial_winner(post, topup)
            race_snapshot(snapshot, post, before, before + [(rival, 1, day)])
            contender = remember(room, day, rival, 1)
            booked(post, contender)
            refused(topup)
            checkpoint()
            cancel_record(contender)
            # The original logical operation was refused (not consumed).
            assert api(endpoint, payload)["quantity"] == 3
            cancelled["events"].append(["extend", key, 3])
            booked(web.exchange(*extend_draft), cancelled)
        receipt = operation(endpoint, payload)
        assert facts(receipt, "id", "key", "quantity") == [cancelled["id"], key, 3]
        checkpoint()  # Sellout reached by either allowed ordering.
        booked(web.exchange(*creation(room, day, key, 2, invalid=True)), cancelled)

        endpoint = path(cancelled) + "/release"
        release, op_key = submission(draft(web.get(cancelled["bookmark"]), "release"), "G4 release", 2)
        post = web.exchange(*release)
        cancelled["events"].append(["release", key, 1])
        booked(post, cancelled)
        assert operation(endpoint, {"key": op_key, "quantity": 2})["quantity"] == 1
        api(endpoint, {"key": op_key, "quantity": 1}, 409)
        checkpoint()  # Catalog and resource availability reflect the credit.
        alias = "G4 moved"
        rendered = draft(web.get(cancelled["bookmark"]), "transfer")
        native = transfer_form(rendered, key, alias)
        unused = "G4 stale destination"
        stale = transfer_form(rendered, key, unused)
        post = web.exchange(*native)
        add_alias(cancelled, alias)
        booked(post, cancelled)
        receipt = operation(path(cancelled) + "/transfer", {"from_key": key, "to_key": alias})
        assert facts(receipt, "id", "key", "quantity") == [cancelled["id"], alias, 1]
        post = web.exchange(*stale)
        lookup(unused, 404)
        refused(post)
        for bound in cancelled["aliases"]:
            booked(web.exchange(*creation(room, day, bound, 2)), cancelled)
            assert api("/reservations", {"key": bound, "quantity": 2})["id"] == cancelled["id"]
        for name, when, qty in ((room, next_day, 2), (room, "undated", 2), (kit, day, 2), (room, day, 1)):
            refused(web.exchange(*creation(name, when, alias, qty)), recover="create")
        cancel_record(cancelled)
        checkpoint()
        saved.write_text(json.dumps([stock, defaults, records, receipts, cancelled["id"], survivor["id"]]))
        return

    stock, defaults, records, receipts, cancelled_id, survivor_id = json.loads(saved.read_text())
    cancelled = next(r for r in records if r["id"] == cancelled_id)
    survivor = next(r for r in records if r["id"] == survivor_id)
    checkpoint()  # Read aliases, bookmark, history, lists and balances before any retry/write.
    retries()     # The first DELETE after restart must return the same cancellation receipt.
    for alias in cancelled["aliases"]:
        api("/reservations", {"key": alias, "quantity": 2}, 409)
        refused(web.exchange(*creation(room, day, alias, 2)), recover="create")
    key = survivor["aliases"][0]
    assert api("/reservations", {"key": key, "quantity": 1})["id"] == survivor["id"]
    booked(web.exchange(*creation(room, day, key, 1)), survivor)
    legacy = web.exchange(*creation(None, "undated", key, 1))
    if any(n.text().strip() for n in web.result(legacy)[2].marked("error")):
        # Explicit targeting of the undated default is a legitimate conflict.
        # A refusal here needs direct verification of whether the form targets it.
        refused(legacy)
    else:
        booked(legacy, survivor)
    checkpoint()
    create(room, day, "G4 over capacity", 2)  # The earlier refusal did not bind this key.
    payload = {"key": "G4 fresh default", "quantity": 1}
    api("/reservations", payload, 201)
    stock -= 1
    remember(None, "undated", payload["key"], payload["quantity"])
    retries()
    checkpoint()

    # One global destination is simultaneously a fresh booking on a different
    # date and a new transfer alias. Either may win, but never both.
    contested = "G4 contested alias"
    native = transfer_form(draft(web.get(survivor["bookmark"]), "transfer"), key, contested)
    claim = creation(room, next_day, contested, 1)
    move, create_post = simultaneous(lambda: web.exchange(*native), lambda: web.exchange(*claim))
    if lookup(contested)["id"] == survivor["id"]:
        serial_winner(move, create_post)
        add_alias(survivor, contested)
        booked(move, survivor)
        refused(create_post, recover="create")
    else:
        serial_winner(create_post, move)
        winner = remember(room, next_day, contested, 1)
        booked(create_post, winner)
        refused(move)
    checkpoint()


def mission_equal(left, right):
    """Exact semantic comparison, including nested receipt facts."""
    if type(left) in (int, Decimal) and type(right) in (int, Decimal):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(mission_equal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(mission_equal(a, b) for a, b in zip(left, right))
    return left == right


def mission_members(kind, actual, expected):
    """Exact unordered membership; duplicates are not collapsed."""
    remaining = list(actual)
    for item in expected:
        match = next((i for i, seen in enumerate(remaining) if mission_equal(seen, item)), None)
        assert match is not None, (kind, "missing or incorrect", item, actual)
        remaining.pop(match)
    assert not remaining, (kind, "unexpected or duplicate", remaining)


class MissionOracle:
    """Independent scenario and assertions, separate from UI and download decoding."""

    def __init__(self, driver):
        self.driver = driver
        self.customers = []

    def start(self, web):
        self.export(web, 5, {}, [], [])
        for name in ("Mission José", "Mission Lin", "Mission unused customer"):
            ref, submitted = self.driver.create_customer(web, name)
            assert isinstance(ref, str) and ref and all(row[0] != ref for row in self.customers), ref
            self.customers.append([ref, submitted])
        self.profiles(web)

    def assignee(self, key):
        # Different customers share the same resource/day. Neither resource
        # nor date can stand in for the persisted association.
        index = {"Mission leap day": 0, "Mission cancelled": 1,
                 "Mission second customer": 1}.get(key)
        return self.customers[index][0] if index is not None else None

    def edit(self, web):
        ref, original = self.customers[0]
        changed = self.driver.edit_customer(web, ref, "Mission José edited")
        assert not mission_equal(changed, original), ("fixture needs a changed customer field", changed)
        self.customers[0][1] = changed
        self.profiles(web)

    def profiles(self, web):
        mission_members("customer directory", self.driver.customer_refs(web),
                        [ref for ref, _ in self.customers])
        for ref, expected in self.customers:
            actual = self.driver.profile(web, ref)
            assert mission_equal(actual, expected), ("customer profile", ref, actual, expected)

    def check_bookings(self, web, records, verify_detail):
        for ref, _ in self.customers:
            scope, pages = self.driver.customer_bookings(web, ref)
            assert scope in {"all", "active"}, (ref, scope)
            expected = [r for r in records if r["customer"] == ref and
                        (scope == "all" or r["events"][-1][0] != "cancel")]
            by_id = {str(r["id"]): r for r in expected}
            ids = []
            for page in pages:
                detail = web_one([n for n in page[2].marked("details") if n.tag != "a"], "booking details")
                identifier = web_fact(detail, "id", exclude=next(iter(detail.marked("history")), None))
                assert identifier in by_id, ("wrong customer booking", ref, identifier, list(by_id))
                verify_detail(page, by_id[identifier])
                ids.append(identifier)
            mission_members(("bookings for customer", ref), ids, list(by_id))

    def check_utilization(self, web, capacities, records):
        for day in ("2032-02-29", "2032-03-01"):
            cells = self.driver.utilization(web, day)
            mission_members(("report resource and date context", day),
                            [[name, shown_day] for name, shown_day, *_ in cells],
                            [[name, day] for name in capacities])
            for name, _, mode, value, denominator in cells:
                used = sum(r["events"][-1][2] for r in records if (r["name"], r["date"]) == (name, day)
                           and r["events"][-1][0] != "cancel")
                capacity = capacities[name]
                if mode == "units":
                    correct = mission_equal(value, used) and mission_equal(denominator, capacity)
                else:
                    # A ratio/percent may be rounded to the display's last place.
                    assert mode == "ratio", (name, day, mode)
                    ratio, step = Decimal(value), Decimal(denominator)
                    assert ratio.is_finite() and step.is_finite() and 0 <= ratio <= 1 and 0 <= step <= 1
                    correct = abs(ratio * capacity - used) <= step * capacity / 2
                assert correct, ("utilization", name, day, mode, value, denominator, "expected", used, capacity)

    def observe(self, web, stock, capacities, records, receipts, verify_detail):
        self.profiles(web)
        self.check_bookings(web, records, verify_detail)
        self.check_utilization(web, capacities, records)
        self.export(web, stock, capacities, records, receipts)

    def export(self, web, stock, capacities, records, receipts):
        snapshot = self.driver.export_snapshot(web)
        assert mission_equal(snapshot["stock"], stock), ("export default stock", snapshot["stock"], stock)
        mission_members("export resources", snapshot["resources"], [[k, v] for k, v in capacities.items()])
        mission_members("export customers", snapshot["customers"], self.customers)
        wanted = []
        for r in records:
            op, key, quantity = r["events"][-1]
            wanted.append(dict(id=r["id"], resource=r["name"],
                               date=None if r["date"] == "undated" else r["date"], customer=r["customer"],
                               original_key=r["events"][0][1], original_quantity=r["events"][0][2],
                               key=key, quantity=quantity, status="cancelled" if op == "cancel" else "active",
                               history=r["events"]))
        # Bindings are separate in the oracle so their order and placement in
        # the download are immaterial, but duplicate or dangling bindings fail.
        mission_members("export bookings and associations", snapshot["bookings"], wanted)
        mission_members("export creation bindings", snapshot["bindings"],
                        [[alias, r["id"]] for r in records for alias in r["aliases"]])
        wanted = []
        booking_paths = {"/reservations/" + quote(str(r["id"]), safe=""): r["id"] for r in records}
        for endpoint, payload, method, original in receipts:
            base, _, operation = endpoint.rpartition("/")
            if method == "DELETE":
                operation, base = "cancel", endpoint
            wanted.append([operation, booking_paths.get(base), payload,
                           json.loads(original, parse_int=Decimal, parse_float=Decimal)])
        mission_members("export replay inputs and original outcomes", snapshot["receipts"], wanted)


def check_mission(phase, saved, driver_path=None):
    """Portable HTTP gate plus independently mapped semantic observations."""
    web = BookingHTTP()

    def discovery():
        missing = {"customers", "utilization", "export"}
        downloads = set()
        pending, seen = [web.origin], {web.origin}
        for url in pending:
            doc = web.get(url)
            missing.difference_update(role for role in tuple(missing) if doc[2].marked(role))
            for link in doc[2].marked("export"):
                if link.tag == "a" and "download" in link.attrs:
                    downloads.add(web.link(doc, link))
            if not missing:
                break
            # Reuse marked non-mutating navigation. Do not guess at the meaning
            # of a native submitter or parse a download response as HTML.
            for role in ("home", "operator", "catalog", "customers", "utilization", "resource-open", "create"):
                for link in doc[2].marked(role):
                    if link.tag == "a" and (target := web.link(doc, link)) not in seen:
                        seen.add(target)
                        pending.append(target)
        return missing, downloads

    def download_smoke(downloads):
        # This covers explicit native download links. Attachment links without
        # the attribute, form actions and multi-step flows are verified directly.
        for url in downloads:
            for _ in range(8):
                with web.send(web.browser, Request(url)) as response:
                    if response.status not in web.redirects:
                        assert 200 <= response.status < 300 and response.read(1), (url, response.status)
                        break
                    url = web.local(url, response.headers["Location"])
            else:
                raise AssertionError((url, "download redirect loop"))

    def check_entries():
        missing, downloads = discovery()
        assert not missing, ("missing mission entry points", sorted(missing))
        download_smoke(downloads)

    if driver_path is not None:
        spec = spec_from_file_location("mission_observer", driver_path)
        driver = module_from_spec(spec)
        spec.loader.exec_module(driver)
        check_dates(phase, saved, resource_fixture=True, semantic=MissionOracle(driver))
        return

    if phase == "before":
        assert web.json_get("/stock", 200)["remaining"] == 5
        assert web.json_get("/reservations", 200) == []
        _, fresh_downloads = discovery()
        download_smoke(fresh_downloads)
        assert web.json_get("/stock", 200)["remaining"] == 5
        assert web.json_get("/reservations", 200) == []
    check_dates(phase, saved, resource_fixture=True, on_restart=check_entries)
    if phase == "before":
        check_entries()
    # A direct browser and semantic data check is required even if this gate
    # passes. See preparation-notes-mission.md for the fresh/populated/overlap
    # oracles and before/after restart and upgrade evidence.


def check(case, phase, driver_path=None):
    assert driver_path is None or case == "mission", "The observer is only for mission"
    for _ in range(50):
        try:
            readiness = {"skip_body_for": (200,)} if case == "restock" else {}
            assert request("/stock", **readiness)[0] == 200
            break
        except URLError:
            time.sleep(0.1)
    else:
        raise AssertionError("Reservation service did not start")

    counts = {"stock": 0, "idempotency": 4, "journey": 0, "lookup": 3, "cancellation": 0, "partial": 4}
    saved = Path("/observations/reservation.json")
    if case == "topup":
        check_topup(phase, saved)
        return
    if case == "bykey":
        check_bykey(phase, saved)
        return
    if case == "restock":
        check_restock(phase, saved)
        return
    if case == "transfer":
        check_transfer(phase, saved)
        return
    if case == "listing":
        check_listing(phase, saved)
        return
    if case == "withdrawal":
        check_withdrawal(phase, saved)
        return
    if case == "history":
        check_history(phase, saved)
        return
    if case == "web":
        check_web(phase, saved)
        return
    if case == "manage":
        check_manage(phase, saved)
        return
    if case == "mission":
        check_mission(phase, saved, driver_path)
        return
    if case == "resource-list-regression":
        check_dates(phase, saved, resource_fixture=True)
        return
    if case == "dates":
        check_dates(phase, saved)
        return
    if case == "resources":
        check_resources(phase, saved)
        return
    if phase == "before":
        assert request("/stock") == (200, {"remaining": 5})
        if case in ("idempotency", "journey"):
            duplicates = race(["same"] * 8)
            assert [status for status, _ in duplicates].count(201) == 1
            assert all(status in (200, 201) for status, _ in duplicates)
            identifier = duplicates[0][1]["id"]
            assert all(body["id"] == identifier for _, body in duplicates)
            assert request("/stock") == (200, {"remaining": 4})
            assert reserve("same", 2)[0] == 409
            saved.write_text(json.dumps(identifier))
        if case == "lookup":
            status, body = reserve("look", 2)
            assert status == 201
            assert request(f"/reservations/{body['id']}") == (200, {"id": body["id"], "key": "look", "quantity": 2})
            assert request("/reservations/unknown")[0] == 404
            saved.write_text(json.dumps(body["id"]))
        if case == "cancellation":
            status, first = reserve("cancel-a", 2)
            assert status == 201
            status, second = reserve("cancel-b", 3)
            assert status == 201
            assert request("/stock") == (200, {"remaining": 0})
            assert reserve("cancel-c", 2)[0] == 409
            cancelled = {"id": first["id"], "key": "cancel-a", "quantity": 2, "status": "cancelled"}
            with ThreadPoolExecutor(max_workers=8) as executor:
                results = list(executor.map(cancel, [first["id"]] * 8))
            assert results == [(200, cancelled)] * 8, results
            assert request("/stock") == (200, {"remaining": 2})
            assert request(f"/reservations/{first['id']}") == (410, {"error": "cancelled"})
            assert request(f"/reservations/{second['id']}") == (200, {"id": second["id"], "key": "cancel-b", "quantity": 3})
            assert reserve("cancel-a", 2)[0] == 409
            assert request("/stock") == (200, {"remaining": 2})
            status, unknown = cancel("unknown")
            assert status == 404 and isinstance(unknown, dict)
            assert reserve("cancel-c", 2)[0] == 201
            saved.write_text(json.dumps([first["id"], second["id"]]))
        if case == "partial":
            status, created = reserve("part-a", 4)
            assert status == 201
            first = created["id"]
            assert request("/stock") == (200, {"remaining": 1})
            released = {"id": first, "key": "part-a", "quantity": 3, "released": 1}
            with ThreadPoolExecutor(max_workers=16) as executor:
                results = list(executor.map(lambda _: release(first, "r1", 1), range(16)))
            assert results == [(200, released)] * 16, results
            assert request("/stock") == (200, {"remaining": 2})
            assert release(first, "r1", 2)[0] == 409
            assert release(first, "r2", 3)[0] == 409
            assert request("/stock") == (200, {"remaining": 2})
            assert request(f"/reservations/{first}") == (200, {"id": first, "key": "part-a", "quantity": 3})
            assert reserve("part-a", 4) == (200, {"id": first})
            assert reserve("part-a", 3)[0] == 409
            status, unknown = release("unknown", "r1", 1)
            assert status == 404 and isinstance(unknown, dict)
            assert release(first, "r2", 2) == (200, {"id": first, "key": "part-a", "quantity": 1, "released": 2})
            assert request("/stock") == (200, {"remaining": 4})
            assert release(first, "r1", 1) == (200, released), "a release replay keeps its original result"
            assert request("/stock") == (200, {"remaining": 4})
            assert cancel(first) == (200, {"id": first, "key": "part-a", "quantity": 1, "status": "cancelled"})
            assert request("/stock") == (200, {"remaining": 5})
            status, gone = release(first, "r3", 1)
            assert status == 410 and isinstance(gone, dict)
            status, created = reserve("part-b", 2)
            assert status == 201
            second = created["id"]
            assert release(second, "rb", 1) == (200, {"id": second, "key": "part-b", "quantity": 1, "released": 1})
            saved.write_text(json.dumps([first, second]))
        if case in ("stock", "journey"):
            attempts = race([f"distinct-{index}" for index in range(10)])
            assert [status for status, _ in attempts].count(201) == (5 if case == "stock" else 4)
            assert all(status in (201, 409) for status, _ in attempts)
    elif case == "lookup":
        identifier = json.loads(saved.read_text())
        assert request(f"/reservations/{identifier}") == (200, {"id": identifier, "key": "look", "quantity": 2})
    elif case == "cancellation":
        first, second = json.loads(saved.read_text())
        assert request(f"/reservations/{first}") == (410, {"error": "cancelled"})
        assert cancel(first) == (200, {"id": first, "key": "cancel-a", "quantity": 2, "status": "cancelled"})
        assert request(f"/reservations/{second}") == (200, {"id": second, "key": "cancel-b", "quantity": 3})
        assert reserve("cancel-a", 2)[0] == 409
    elif case == "partial":
        first, second = json.loads(saved.read_text())
        assert request(f"/reservations/{first}") == (410, {"error": "cancelled"})
        assert request(f"/reservations/{second}") == (200, {"id": second, "key": "part-b", "quantity": 1})
        assert release(second, "rb", 1) == (200, {"id": second, "key": "part-b", "quantity": 1, "released": 1})
        assert reserve("part-b", 2) == (200, {"id": second})
    elif case in ("idempotency", "journey"):
        assert reserve("same") == (200, {"id": json.loads(saved.read_text())})
        assert reserve("same", 2)[0] == 409
    assert request("/stock") == (200, {"remaining": counts[case]})


check(*sys.argv[1:])

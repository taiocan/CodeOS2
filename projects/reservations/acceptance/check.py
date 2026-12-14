"""Black-box checks with the verifier's own persistent observations."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
from threading import Barrier
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def request(path, data=None, method=None, *, skip_body_for=(), read_limit=4096):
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
        return response.status, json.loads(response.read(read_limit))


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


def check(case, phase):
    for _ in range(50):
        try:
            assert request("/stock")[0] == 200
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

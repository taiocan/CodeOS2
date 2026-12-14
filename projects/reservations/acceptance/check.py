"""Black-box checks with the verifier's own persistent observations."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def request(path, data=None, method=None):
    query = Request("http://127.0.0.1:8080" + path,
                    data=None if data is None else json.dumps(data).encode(),
                    headers={"Content-Type": "application/json"}, method=method)
    try:
        response = urlopen(query, timeout=4)
    except HTTPError as error:
        response = error
    with response:
        return response.status, json.loads(response.read(4096))


def reserve(key, quantity=1):
    return request("/reservations", {"key": key, "quantity": quantity})


def race(keys):
    with ThreadPoolExecutor(max_workers=len(keys)) as executor:
        return list(executor.map(reserve, keys))


def cancel(identifier):
    return request(f"/reservations/{identifier}", method="DELETE")


def release(identifier, key, quantity):
    return request(f"/reservations/{identifier}/release", {"key": key, "quantity": quantity})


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

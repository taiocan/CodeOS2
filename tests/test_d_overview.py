"""The overview comes only from the specification and identified journals. Agent reports prove nothing."""
from contextlib import closing
import hashlib
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from codeos2 import dashboard
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal

A, B, C = "a" * 40, "b" * 40, "c" * 40
SPEC = {"title": "x", "direction": [], "upgrades": [
    {"id": "ZED-9", "title": "Synthetic upgrade", "outcome": "o", "capabilities": [], "depends_on": [], "objectives": [
        {"id": "ZED-9-Q", "title": "First", "outcome": "o", "depends_on": []},
        {"id": "ZED-9-P", "title": "Second", "outcome": "o", "depends_on": ["ZED-9-Q"]}]},
    {"id": "ABC-1", "title": "Plain upgrade", "outcome": "o", "capabilities": [], "depends_on": []}]}


class OverviewTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(root)
        self.state = root / ".codeos2"
        self.state.mkdir()
        Path("spec").mkdir()
        self.spec(SPEC)
        self.enterContext(patch.object(journal, "DATABASE", Path(".codeos2/events.sqlite3")))

    def spec(self, value):
        Path("spec/project.json").write_text(json.dumps(value))

    def journal(self, path, *events, started=1.0, spend=0, reservations=(), intervals=(), legacy=False):
        path = self.state / path / "events.sqlite3"
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, ts REAL, layer TEXT, body TEXT)")
            db.execute("CREATE TABLE budget (id INTEGER PRIMARY KEY, started REAL, spend INTEGER)")
            db.execute("INSERT INTO budget VALUES (1, ?, ?)", (started, spend))
            if not legacy:
                db.execute("CREATE TABLE reservations (request_id TEXT PRIMARY KEY, maximum INTEGER, actual INTEGER)")
                db.execute("CREATE TABLE intervals (observation_id TEXT, operation_id TEXT, started_at REAL, ended_at REAL)")
                db.executemany("INSERT INTO reservations VALUES (?, ?, ?)", reservations)
                db.executemany("INSERT INTO intervals VALUES ('o', 'p', ?, ?)", intervals)
        self.add(path, *events)
        return path

    def add(self, path, *events):
        with closing(sqlite3.connect(path)) as db, db:
            for ts, layer, body in events:
                db.execute("INSERT INTO events VALUES (NULL, ?, ?, ?)",
                           (ts, layer, body if isinstance(body, str) else json.dumps(body)))

    def entries(self):
        return {entry["id"]: entry for upgrade in dashboard.overview()["upgrades"] for entry in upgrade["objectives"]}

    def test_specification_alone_gives_unstarted_objectives(self):
        upgrades = dashboard.overview()["upgrades"]
        self.assertEqual([(u["id"], u["title"], u["registered"]) for u in upgrades],
                         [("ZED-9", "Synthetic upgrade", True), ("ABC-1", "Plain upgrade", True)])
        self.assertEqual([entry["id"] for entry in upgrades[0]["objectives"]], ["ZED-9-Q", "ZED-9-P"])
        entry = upgrades[0]["objectives"][0]
        self.assertEqual((entry["registered"], entry["development"], entry["verification"]["verdict"],
                          entry["acceptance"]["state"], entry["agent"], entry["authorizations"]),
                         (True, "Not started", "none", "none", None, []))
        self.assertEqual(upgrades[0]["totals"], {"spent_usd": 0, "reserved_usd": 0, "active_seconds": 0,
                                                 "active_complete": True, "complete": True})
        self.assertEqual(dashboard.overview()["warnings"], [])
        self.assertEqual(list(self.state.iterdir()), [], "Reading creates nothing")

    def test_new_objectives_and_work_appear_without_code_changes(self):
        dashboard.overview()
        spec = json.loads(json.dumps(SPEC))
        spec["upgrades"][0]["objectives"].append({"id": "ZED-9-NEW", "title": "Added", "outcome": "o", "depends_on": []})
        self.spec(spec)
        self.journal("deep/er/checkout/.codeos2", (5, "direction", {"authorization": "open", "upgrade": "ZED-9",
                                                                    "objective": "extra", "title": "Extra work"}))
        self.journal("other", (6, "direction", {"authorization": "open", "upgrade": "NOPE-7"}))
        self.journal("whole", (7, "direction", {"authorization": "open", "upgrade": "ABC-1",
                                                      "objective": None, "title": None}))
        upgrades = dashboard.overview()["upgrades"]
        self.assertEqual([(u["id"], u["registered"]) for u in upgrades],
                         [("ZED-9", True), ("ABC-1", True), ("NOPE-7", False)])
        self.assertEqual([(e["id"], e["title"], e["registered"], e["development"]) for e in upgrades[0]["objectives"]], [
            ("ZED-9-Q", "First", True, "Not started"), ("ZED-9-P", "Second", True, "Not started"),
            ("ZED-9-NEW", "Added", True, "Not started"), ("extra", "Extra work", False, "Authorized")])
        self.assertEqual([(e["id"], e["title"], e["registered"]) for u in upgrades[1:] for e in u["objectives"]],
                         [("ABC-1", "Plain upgrade", True), ("NOPE-7", "NOPE-7", False)])

    def test_resources_are_kept_apart_and_accumulate(self):
        now = time.time()
        self.journal("one", (1, "direction", {"authorization": "closed", "upgrade": "ZED-9", "objective": "ZED-9-Q",
                                              "limit_usd": 8, "limit_seconds": 100}),
                     started=10.5, spend=2_000_000, reservations=[("r", 3_000_000, 2_000_000)],
                     intervals=[(100, 160), (150, 200), (300, 310)])
        self.journal("two", (2, "direction", {"authorization": "open", "upgrade": "ZED-9", "objective": "ZED-9-P", "previous":
                                              {"started": 10.5, "spent_usd": 2.0, "active_seconds": 110}}),
                     started=20.5, spend=1_500_000, reservations=[("r", 1_000_000, None), ("s", 900_000, 500_000)],
                     intervals=[(now - 50, None), (now - 40, now - 30)])
        self.journal("old", (3, "direction", {"authorization": "closed", "upgrade": "ZED-9", "objective": "ZED-9-Q"}),
                     started=5.5, spend=250_000, legacy=True)
        upgrade = dashboard.overview()["upgrades"][0]
        first, second = upgrade["objectives"]
        self.assertEqual([a["journal"] for a in first["authorizations"]], ["old/events.sqlite3", "one/events.sqlite3"])
        old, one = first["authorizations"]
        self.assertEqual((old["spent_usd"], old["reserved_usd"], old["active_seconds"], old["limit_usd"], old["history"]),
                         (0.25, 0, None, None, None))
        self.assertEqual((one["state"], one["spent_usd"], one["reserved_usd"], one["active_seconds"], one["limit_usd"],
                          one["limit_seconds"]), ("closed", 2.0, 0, 110, 8, 100))
        (two,) = second["authorizations"]
        self.assertAlmostEqual(two["spent_usd"], 0.5)
        self.assertAlmostEqual(two["reserved_usd"], 1.0)
        self.assertAlmostEqual(two["active_seconds"], 50, delta=5)
        self.assertEqual(two["history"], "linked")
        totals = upgrade["totals"]
        self.assertAlmostEqual(totals["spent_usd"], 2.75)
        self.assertAlmostEqual(totals["reserved_usd"], 1.0)
        self.assertAlmostEqual(totals["active_seconds"], 160, delta=5)
        self.assertIs(totals["active_complete"], False)
        self.assertIs(totals["complete"], True)

    def test_changed_or_missing_history_is_visible(self):
        link = {"authorization": "open", "upgrade": "ZED-9", "objective": "ZED-9-P",
                "previous": {"started": 10.5, "spent_usd": 2.0, "active_seconds": 60}}
        self.journal("two", (2, "direction", link), started=20.5)
        history = lambda: self.entries()["ZED-9-P"]["authorizations"][0]["history"]
        self.assertEqual(history(), "missing")
        self.assertIs(dashboard.overview()["upgrades"][0]["totals"]["complete"], False)
        one = self.journal("one", (1, "direction", {"authorization": "closed", "upgrade": "ZED-9", "objective": "ZED-9-Q"}),
                           started=10.5, spend=2_000_000, intervals=[(100, 160)])
        self.assertEqual(history(), "linked")
        self.assertIs(dashboard.overview()["upgrades"][0]["totals"]["complete"], True)
        for change in ("DELETE FROM intervals", "UPDATE budget SET spend = 0"):
            saved = one.read_bytes()
            with closing(sqlite3.connect(one)) as db, db:
                db.execute(change)
            self.assertEqual(history(), "changed", change)
            self.assertIs(dashboard.overview()["upgrades"][0]["totals"]["complete"], False)
            one.write_bytes(saved)
        self.assertEqual(history(), "linked")

    def test_development_comes_from_host_records(self):
        state = {"authorization": "open", "upgrade": "ZED-9", "objective": "ZED-9-Q"}
        path = self.journal("one", (1, "direction", state),
                            (2, "intelligence", {"source": "FreeHand", "activity": "tool_start", "status": "Accepted"}))
        development = lambda: self.entries()["ZED-9-Q"]["development"]
        self.assertEqual(development(), "Authorized", "Agent activity does not establish execution")
        for interval, expected in (((1, 2), "Paused"), ((3, None), "Active")):
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("INSERT INTO intervals VALUES ('o', 'p', ?, ?)", interval)
            self.assertEqual(development(), expected)
        self.journal("done", (9, "direction", {**state, "authorization": "closed"}), intervals=[(1, None)])
        self.assertEqual(development(), "Active")
        self.add(path, (10, "direction", {**state, "authorization": "closed"}))
        self.assertEqual(development(), "Closed")

    def test_only_trusted_evidence_verifies_or_accepts(self):
        path = self.journal("one", (1, "direction", {"authorization": "open", "upgrade": "ZED-9", "objective": "ZED-9-Q"}))
        claim = {"verdict": "pass", "acceptance": "working baseline", "candidate": A}
        self.add(path, (2, "intelligence", {**claim, "source": "Owner"}), (3, "trust", {**claim, "source": "FreeHand"}),
                 (4, "trust", claim), (5, "trust", {**claim, "source": "check", "candidate": "A" * 40}),
                 (6, "trust", {"source": "FreeHand", "status": "Locally verified", "candidate": A}),
                 (7, "trust", {"source": "GitHub Actions", "status": "Locally verified", "candidate": A}),
                 (8, "trust", {"source": "check", "verdict": "perhaps", "candidate": A}),
                 (9, "intelligence", {"source": "FreeHand", "activity": "finished"}))
        entry = self.entries()["ZED-9-Q"]
        self.assertEqual((entry["verification"]["verdict"], entry["acceptance"]["state"]), ("none", "none"))
        self.assertEqual(entry["agent"], {"activity": "finished", "ts": 9})
        self.add(path, (10, "trust", {"source": "Owner", "acceptance": "working baseline", "candidate": A}))
        self.assertEqual(self.entries()["ZED-9-Q"]["acceptance"]["state"], "none", "Unverified work cannot be accepted")
        self.add(path, (11, "trust", {"source": "Host verifier", "status": "Locally verified", "candidate": A}))
        entry = self.entries()["ZED-9-Q"]
        self.assertEqual({key: entry["verification"][key] for key in ("verdict", "candidate", "source", "evidence", "ts")},
                         {"verdict": "pass", "candidate": A, "source": "Host verifier", "evidence": None, "ts": 11})
        self.assertEqual({key: entry["acceptance"][key] for key in ("state", "candidate", "source", "ts")},
                         {"state": "working baseline", "candidate": A, "source": "Owner", "ts": 10})
        # A failed later candidate changes the verification but not what was accepted.
        self.add(path, (12, "trust", {"source": "check", "verdict": "fail", "candidate": B, "evidence": "log"}))
        entry = self.entries()["ZED-9-Q"]
        self.assertEqual((entry["verification"]["verdict"], entry["verification"]["evidence"],
                          entry["acceptance"]["candidate"]), ("fail", "log", A))
        # The accepted candidate failing afterwards withdraws its acceptance.
        self.add(path, (13, "trust", {"source": "check", "verdict": "fail", "candidate": A}))
        self.assertEqual(self.entries()["ZED-9-Q"]["acceptance"]["state"], "none")

    def test_integration_needs_hosted_main_and_outranks_a_working_baseline(self):
        path = self.journal("one", (1, "direction", {"authorization": "open", "upgrade": "ZED-9", "objective": "ZED-9-Q"}),
                            (2, "trust", {"source": "GitHub Actions", "status": "Independently verified", "candidate": C}),
                            (3, "trust", {"source": "Host runner", "status": "Integrated", "candidate": C}),
                            (4, "trust", {"source": "Host runner", "acceptance": "working baseline", "candidate": C}))
        self.assertEqual(self.entries()["ZED-9-Q"]["acceptance"]["state"], "none")
        self.add(path, (5, "trust", {"source": "GitHub main", "status": "Integrated", "candidate": C}),
                 (6, "trust", {"source": "Owner", "acceptance": "working baseline", "candidate": C}))
        self.assertEqual(self.entries()["ZED-9-Q"]["acceptance"]["state"], "integrated")
        self.add(path, (7, "trust", {"source": "GitHub Actions", "status": "Rejected by hosted verification", "candidate": B}))
        self.assertEqual(self.entries()["ZED-9-Q"]["verification"]["verdict"], "fail")

    def test_evidence_can_name_another_objective(self):
        self.journal("one", (1, "direction", {"authorization": "closed", "upgrade": "ZED-9", "objective": "ZED-9-Q"}),
                     (9, "trust", {"source": "check", "verdict": "pass", "candidate": A, "objective": "ZED-9-P"}))
        self.journal("two", (2, "direction", {"authorization": "closed", "upgrade": "ABC-1"}),
                     (8, "trust", {"source": "check", "verdict": "fail", "candidate": B, "upgrade": "ZED-9",
                                   "objective": "ZED-9-P"}))
        entries = self.entries()
        self.assertEqual((entries["ZED-9-P"]["verification"]["verdict"], entries["ZED-9-P"]["verification"]["candidate"]),
                         ("pass", A), "Order by time across journals")
        self.assertEqual((entries["ZED-9-P"]["development"], entries["ZED-9-P"]["authorizations"]),
                         ("Under another authorization", []))
        self.assertEqual([entries[name]["verification"]["verdict"] for name in ("ZED-9-Q", "ABC-1")], ["none", "none"])

    def test_bad_or_foreign_files_are_ignored_and_journals_stay_unchanged(self):
        good = self.journal("good", (1, "direction", {"authorization": "open", "upgrade": "ZED-9", "objective": "ZED-9-Q"}),
                            (2, "trust", "{broken"), (3, "trust", "[]"), (4, "trust", {"source": ["x"], "candidate": 4}))
        self.journal("unidentified", (1, "direction", {"upgrade": "GHOST-1", "intent": "x"}))
        self.journal("wrong-layer", (1, "intelligence", {"authorization": "open", "upgrade": "GHOST-2"}))
        self.journal("wrong-type", (1, "direction", {"authorization": "open", "upgrade": ["GHOST-3"]}))
        for name, content in (("text", b"not a database"), ("empty", b"")):
            (self.state / name).mkdir()
            (self.state / name / "events.sqlite3").write_bytes(content)
        (self.state / "copy").mkdir()
        (self.state / "copy/events.old.sqlite3").write_bytes(good.read_bytes())
        (self.state / "directory/events.sqlite3").mkdir(parents=True)
        with TemporaryDirectory() as outside:
            foreign = Path(outside) / "events.sqlite3"
            foreign.write_bytes(good.read_bytes())
            (self.state / "link").mkdir()
            (self.state / "link/events.sqlite3").symlink_to(foreign)
            (self.state / "linked-directory").symlink_to(outside)
            files = lambda: {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
                             for p in sorted(self.state.rglob("*")) if p.is_file()}
            before = files()
            connect, opened = sqlite3.connect, []
            with patch.object(sqlite3, "connect", lambda *a, **k: opened.append((str(a[0]), k.get("uri"))) or connect(*a, **k)):
                result = dashboard.overview()
            upgrades = result["upgrades"]
            self.assertTrue(opened and all("mode=ro" in name and uri for name, uri in opened), opened)
            self.assertEqual(files(), before)
        self.assertEqual([u["id"] for u in upgrades], ["ZED-9", "ABC-1"])
        self.assertEqual(len(upgrades[0]["objectives"][0]["authorizations"]), 1)
        warned = " ".join(result["warnings"])
        for path in ("good/events.sqlite3", "text/events.sqlite3", "empty/events.sqlite3"):
            self.assertIn(path, warned)
        for path in ("unidentified", "wrong-layer", "wrong-type", "link/", "linked-directory", "events.old"):
            self.assertNotIn(path, warned)
        self.assertEqual({u["totals"]["complete"] for u in upgrades}, {False}, "Unattributable damage makes every total incomplete")

    def test_http_endpoint_serves_the_current_overview(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Dashboard)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_port
        with patch.object(dashboard, "PORT", port), patch.object(dashboard.Dashboard, "log_message", lambda *_: None):
            def get(host=f"127.0.0.1:{port}"):
                with urlopen(Request(f"http://127.0.0.1:{port}/overview", headers={"Host": host}), timeout=5) as response:
                    return response.headers, json.load(response)
            headers, body = get()
            self.assertEqual(body, json.loads(json.dumps(dashboard.overview())))
            self.assertIn("application/json", headers["Content-Type"])
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.journal("one", (1, "direction", {"authorization": "open", "upgrade": "NOPE-7"}))
            self.assertEqual(get()[1]["upgrades"][-1]["id"], "NOPE-7")
            with self.assertRaises(HTTPError) as refused:
                get("evil.example")
            self.assertEqual(refused.exception.code, 403)


if __name__ == "__main__":
    unittest.main()

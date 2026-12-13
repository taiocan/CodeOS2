from contextlib import closing
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from codeos2 import dashboard
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal


A, B, C = (symbol * 40 for symbol in "abc")


def authorization(state="open", **fields):
    return "direction", dict(authorization=state, upgrade="U", **fields)


def trust(source, candidate=A, **fields):
    return "trust", dict(source=source, candidate=candidate, **fields)


class DashboardOverviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        Path("spec").mkdir()
        Path("spec/project.json").write_text(json.dumps({"upgrades": [
            {"id": "U", "title": "Registered upgrade", "objectives": [
                {"id": "beta", "title": "Beta"}, {"id": "alpha", "title": "Alpha"}, {"id": "idle"},
            ]},
            {"id": "next", "title": "Next upgrade"},
        ]}))
        self.root = Path("journals")
        self.root.mkdir()
        for mock in (patch.object(journal, "DATABASE", self.root / "events.sqlite3"),
                     patch.object(dashboard.time, "time", return_value=100)):
            mock.start()
            self.addCleanup(mock.stop)

    def write(self, folder, events, *, budget=None, intervals=None, reservations=None):
        path = self.root / folder / "events.sqlite3"
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
        try:
            with db:
                db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, ts REAL, layer TEXT, body TEXT)")
                db.executemany("INSERT INTO events VALUES (NULL, ?, ?, ?)",
                               ((ts, layer, json.dumps(body)) for ts, (layer, body) in events))
                if budget is not None:
                    db.execute("CREATE TABLE budget (started REAL, spend INTEGER)")
                    db.execute("INSERT INTO budget VALUES (?, ?)", budget)
                if intervals is not None:
                    db.execute("CREATE TABLE intervals (started_at REAL, ended_at REAL)")
                    db.executemany("INSERT INTO intervals VALUES (?, ?)", intervals)
                if reservations is not None:
                    db.execute("CREATE TABLE reservations (maximum INTEGER, actual INTEGER)")
                    db.executemany("INSERT INTO reservations VALUES (?, ?)", reservations)
        finally:
            db.close()
        return path

    def test_discovery_order_legacy_resources_and_history(self):
        legacy = self.write("z/archive/deep", [(7, authorization("closed", objective="alpha"))],
                            budget=(5, 500000), intervals=[(5, 9), (8, 17)])
        current = self.write("a", [
            (20, authorization("closed", objective="superseded")),
            (22, authorization(objective="alpha", title="Not the spec title", limit_usd=8, limit_seconds=50,
                               previous=dict(started=5, spent_usd=.51, active_seconds=12))),
        ], budget=(19, 2500000), intervals=[(20, 40), (25, 45), (80, None)],
           reservations=[(500000, None), (600000, 400000)])
        self.write("old", [(25, authorization(objective="extra", title="Extra objective"))])
        self.write("foreign", [(27, ("direction", dict(authorization="open", upgrade="foreign",
                                                       objective=None, title="Outside register")))])
        self.write("ignored", [(30, trust("Host verifier", status="Locally verified")), (31, ("trust", []))])
        Path("outside").mkdir()
        (Path("outside") / "events.sqlite3").write_text("not SQLite")
        (self.root / "linked-directory").symlink_to(Path("outside").absolute(), target_is_directory=True)
        (self.root / "linked-file").mkdir()
        (self.root / "linked-file/events.sqlite3").symlink_to(current.absolute())
        before = {path: path.read_bytes() for path in (legacy, current)}

        view = dashboard.overview()
        self.assertEqual(view, dashboard.overview())
        self.assertEqual(view["warnings"], [])
        self.assertEqual([u["id"] for u in view["upgrades"]], ["U", "next", "foreign"])
        upgrade, _, unregistered = view["upgrades"]
        self.assertEqual([e["id"] for e in upgrade["objectives"]], ["beta", "alpha", "idle", "extra"])
        _, alpha, idle, extra = upgrade["objectives"]
        self.assertEqual(alpha["title"], "Alpha")
        self.assertEqual(alpha["development"], "Active")
        self.assertEqual(idle["development"], "Not started")
        self.assertFalse(extra["registered"])
        self.assertEqual(extra["development"], "Authorized")
        self.assertEqual(extra["authorizations"][0]["active_seconds"], None)
        self.assertEqual(unregistered["objectives"][0]["id"], "foreign")
        self.assertFalse(unregistered["objectives"][0]["registered"])
        self.assertEqual(alpha["authorizations"][0]["journal"], "z/archive/deep/events.sqlite3")
        self.assertEqual(alpha["authorizations"][1], dict(journal="a/events.sqlite3", state="open", limit_usd=8,
                         limit_seconds=50, spent_usd=2, reserved_usd=.5, active_seconds=45, history="linked"))
        self.assertEqual(upgrade["totals"], dict(spent_usd=2.5, reserved_usd=.5,
                         active_seconds=57, active_complete=False, complete=True))
        self.assertEqual({path: path.read_bytes() for path in before}, before)

        with closing(sqlite3.connect(legacy)) as db, db:
            db.execute("UPDATE budget SET spend=200000")
        self.assertEqual(dashboard.overview()["upgrades"][0]["objectives"][1]["authorizations"][1]["history"], "changed")
        legacy.unlink()
        self.assertEqual(dashboard.overview()["upgrades"][0]["objectives"][1]["authorizations"][0]["history"], "missing")

    def test_evidence_is_candidate_specific_and_independent_of_activity(self):
        self.write("old", [
            (1, authorization("closed", objective="alpha")),
            (12, trust("Host verifier", status="Locally verified")),
            (13, trust("GitHub main", status="Integrated")),
            (18, trust("GitHub Actions", B, status="Independently verified", evidence="run")),
            (19, trust("Owner", B, acceptance="working baseline")),
            (44, trust("GitHub Actions", B, status="Rejected by hosted verification", evidence="failure")),
            (45, trust("FreeHand", B, verdict="pass", activity="claimed success")),
            (46, trust("Other", "Z" * 40, verdict="pass")),
        ])
        self.write("new", [
            (23, authorization()),
            (22, trust("Owner", C, acceptance="working baseline", objective="beta")),
            (21, trust("Host verifier", C, verdict="pass", objective="beta")),
            (24, trust("GitHub main", C, status="Integrated", upgrade="next")),
            (25, trust("GitHub main", C, status="Integrated", objective="alpha")),
            (28, trust("Host verifier", C, verdict="pass", objective="idle", upgrade=None)),
            (30, trust("Owner", A, acceptance="working baseline", objective="alpha")),
        ], intervals=[(23, 24)])
        view = dashboard.overview()
        beta, alpha, idle, base = view["upgrades"][0]["objectives"]
        self.assertEqual(alpha["development"], "Closed")
        self.assertEqual(alpha["agent"], dict(activity="claimed success", ts=45))
        self.assertEqual(alpha["verification"], dict(verdict="fail", candidate=B, source="GitHub Actions",
                                                     evidence="failure", ts=44))
        self.assertEqual(alpha["acceptance"], dict(state="integrated", candidate=A, source="GitHub main", ts=13))
        self.assertEqual(beta["development"], "Under another authorization")
        self.assertEqual(beta["acceptance"]["state"], "working baseline")
        self.assertEqual(idle["verification"]["verdict"], "pass")
        self.assertEqual(base["development"], "Paused")
        self.assertEqual(view["upgrades"][1]["objectives"][0]["acceptance"]["state"], "none")
        self.write("followup", [(55, authorization(objective="alpha")), (56, trust("Other", A, verdict="fail"))])
        self.assertEqual(dashboard.overview()["upgrades"][0]["objectives"][1]["acceptance"]["state"], "none")

    def test_damaged_journals_warn_but_valid_events_survive(self):
        broken = self.root / "broken"
        broken.mkdir()
        (broken / "events.sqlite3").write_text("not SQLite")
        self.write("mixed", [(1, authorization(objective="alpha")), (2, ("trust", "not an object")),
                             (3, trust("GitHub Actions", verdict="pass"))])
        view = dashboard.overview()
        self.assertEqual(len(view["warnings"]), 2)
        for folder in ("broken", "mixed"):
            self.assertTrue(any(f"{folder}/events.sqlite3" in warning for warning in view["warnings"]))
        self.assertTrue(all(not upgrade["totals"]["complete"] for upgrade in view["upgrades"]))
        self.assertEqual(view["upgrades"][0]["objectives"][1]["verification"]["verdict"], "pass")

    def test_legacy_columns_and_null_fields(self):
        journal = self.write("old", [(1, authorization(objective="alpha", previous=None, limit_seconds=None))])
        with closing(sqlite3.connect(journal)) as db, db:
            db.execute("CREATE TABLE budget (spend INTEGER)")
            db.execute("INSERT INTO budget VALUES (1999999)")
            db.execute("CREATE TABLE intervals (started_at REAL)")
            db.execute("INSERT INTO intervals VALUES (99)")
        view = dashboard.overview()
        self.assertFalse(view["warnings"])
        alpha = view["upgrades"][0]["objectives"][1]
        self.assertEqual(alpha["development"], "Active")
        self.assertEqual(alpha["authorizations"][0], dict(journal="old/events.sqlite3", state="open",
                         limit_usd=None, limit_seconds=None, spent_usd=1.999999, reserved_usd=0,
                         active_seconds=1, history=None))

    def test_http_overview_headers_body_and_host_check(self):
        for host, code in [(f"localhost:{dashboard.PORT}", b"200"), ("elsewhere", b"403")]:
            request = unittest.mock.Mock()
            request.makefile.return_value = io.BytesIO(f"GET /overview HTTP/1.0\r\nHost: {host}\r\n\r\n".encode())
            with patch.object(dashboard.Dashboard, "log_message"):
                dashboard.Dashboard(request, ("127.0.0.1", 0), None)
            response = b"".join(call.args[0] for call in request.sendall.call_args_list)
            headers, body = response.split(b"\r\n\r\n", 1)
            self.assertEqual(headers.split()[1], code)
            if code == b"200":
                self.assertIn(b"Content-Type: application/json", headers)
                self.assertIn(b"Cache-Control: no-store", headers)
                self.assertEqual(json.loads(body), dashboard.overview())

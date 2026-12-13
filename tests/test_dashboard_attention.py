from contextlib import closing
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
from test_dashboard_overview import A, B, C, authorization, trust


class DashboardAttentionTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp)
        Path("spec").mkdir()
        Path("spec/project.json").write_text(json.dumps({"upgrades": [
            {"id": "U", "objectives": [{"id": "beta"}, {"id": "alpha"}, {"id": "idle"}]},
            {"id": "next"},
        ]}))
        self.root = Path("journals")
        self.enterContext(patch.object(journal, "DATABASE", self.root / "events.sqlite3"))

    def write(self, folder, events, *, budget=None, intervals=()):
        path = self.root / folder / "events.sqlite3"
        path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, ts REAL, layer TEXT, body TEXT)")
            db.executemany("INSERT INTO events VALUES (NULL, ?, ?, ?)",
                           ((ts, layer, json.dumps(body)) for ts, (layer, body) in events))
            if budget is not None:
                db.execute("CREATE TABLE budget (started REAL, spend INTEGER)")
                db.execute("INSERT INTO budget VALUES (?, ?)", budget)
            if intervals:
                db.execute("CREATE TABLE intervals (started_at REAL, ended_at REAL)")
                db.executemany("INSERT INTO intervals VALUES (?, ?)", intervals)
        return path

    def test_attention_is_ordered_and_open_limits_are_distinct_from_history(self):
        beta = self.write("beta", [
            (1, authorization(objective="beta", previous={"started": 90})),
            (2, authorization("closed", objective="beta", limit_usd=1)),
            (3, trust("Host verifier", verdict="pass")),
            (4, trust("GitHub main", status="Authorization incident")),
            (5, trust("Owner", B, status="Reconciled")),
            (6, trust("GitHub main", C, status="Authorization incident")),
            (7, trust("Owner", C, status="Reconciled")),
        ], budget=(1, 2000000))
        self.write("alpha", [
            (10, authorization(objective="alpha", limit_seconds=5,
                               previous=dict(started=1, spent_usd=1, active_seconds=0))),
            (11, trust("Host verifier", B, verdict="pass")),
            (12, trust("Owner", B, acceptance="working baseline")),
        ], budget=(10, None), intervals=[(10, 16)])
        self.write("own", [(20, authorization())])
        path = self.write("extra", [(21, authorization(objective="extra"))])
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE budget (started REAL)")
        self.write("foreign", [(22, ("direction", dict(authorization="open", upgrade="foreign")))])

        upgrade, next_upgrade, foreign = dashboard.overview()["upgrades"]
        self.assertIsNone(upgrade["acceptance"])
        self.assertEqual([entry["kind"] for entry in upgrade["objectives"]],
                         ["objective", "objective", "objective", "upgrade", "unregistered"])
        self.assertEqual(next_upgrade["objectives"][0]["kind"], "upgrade")
        self.assertEqual(foreign["objectives"][0]["kind"], "unregistered")
        spending = [record["spent_usd"] for entry in upgrade["objectives"] for record in entry["authorizations"]]
        self.assertEqual(spending, [2, None, None, None])
        self.assertEqual(upgrade["totals"]["spent_usd"], 2)
        attention = [(item["entry"], item["reason"]) for item in upgrade["attention"]]
        self.assertEqual(attention, [("beta", "authorization incident"), ("beta", "awaiting decision"),
                                     ("beta", "history missing"), ("alpha", "history changed"),
                                     ("alpha", "limit exceeded")])

        spec_path = Path("spec/project.json")
        spec = json.loads(spec_path.read_text())
        spec["upgrades"][0]["acceptance"] = {"status": "accepted"}
        spec_path.write_text(json.dumps(spec))
        upgrade = dashboard.overview()["upgrades"][0]
        self.assertEqual(upgrade["acceptance"], "accepted")
        self.assertEqual([(item["entry"], item["reason"]) for item in upgrade["attention"]],
                         attention[:1] + attention[2:])

        layer, body = trust("Owner", A, status="Reconciled")
        with closing(sqlite3.connect(beta)) as db, db:
            db.execute("INSERT INTO events VALUES (NULL, ?, ?, ?)", (23, layer, json.dumps(body)))
        upgrade = dashboard.overview()["upgrades"][0]
        self.assertEqual([(item["entry"], item["reason"]) for item in upgrade["attention"]], attention[2:])

    def test_requirements_follow_direction_and_stop_at_any_heading(self):
        spec_path = Path("spec/project.json")
        spec = json.loads(spec_path.read_text())
        spec["direction"] = ["z.md", "missing.md", "a.md"]
        spec_path.write_text(json.dumps(spec))
        Path("z.md").write_text("# Title\n## First\n- **Not a statement**\n#### Not a requirement\n"
                                "**Not in First**\n### Second ###\n**Take this.**\n**Not this.**\n")
        Path("a.md").write_text("## Third\n```md\n### Example\n**Not a statement**\n```\n**Use this.**\n")
        self.assertEqual(dashboard.overview()["requirements"], [
            dict(document="z.md", heading="First", statement=None),
            dict(document="z.md", heading="Second", statement="Take this."),
            dict(document="a.md", heading="Third", statement="Use this."),
        ])

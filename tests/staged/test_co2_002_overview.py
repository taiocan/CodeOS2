"""CO2-002-A overview behaviour. Written by Claude Code, held on the host. Reuses the overview fixture of
tests/test_d_overview.py: real SQLite journals and a real specification in a temporary directory."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
import unittest

try:
    import test_d_overview as fixture
except ImportError:  # Run as a staged check from tests/staged, next to the permanent tests.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import test_d_overview as fixture

from codeos2 import dashboard

A, B = fixture.A, fixture.B


def direction(objective=None, state="closed", upgrade="ZED-9", **more):
    body = {"authorization": state, "upgrade": upgrade, **more}
    if objective:
        body["objective"] = objective
    return body


class Overview(unittest.TestCase):
    setUp = fixture.OverviewTests.setUp
    spec = fixture.OverviewTests.spec
    journal = fixture.OverviewTests.journal
    add = fixture.OverviewTests.add
    entries = fixture.OverviewTests.entries

    def upgrades(self):
        return {upgrade["id"]: upgrade for upgrade in dashboard.overview()["upgrades"]}

    def attention(self, upgrade="ZED-9"):
        return {(item["entry"], item["reason"]) for item in self.upgrades()[upgrade]["attention"]}

    def test_entries_say_what_kind_of_work_they_are(self):
        self.journal("whole", (1, "direction", direction()))
        self.journal("side", (2, "direction", direction("side")))
        self.journal("new", (3, "direction", direction("NEW-1", upgrade="NEW-1")))
        upgrades = self.upgrades()
        kinds = {(u, e["id"]): e["kind"] for u, upgrade in upgrades.items() for e in upgrade["objectives"]}
        self.assertEqual(kinds, {("ZED-9", "ZED-9-Q"): "objective", ("ZED-9", "ZED-9-P"): "objective",
                                 ("ZED-9", "ZED-9"): "upgrade", ("ZED-9", "side"): "unregistered",
                                 ("ABC-1", "ABC-1"): "upgrade", ("NEW-1", "NEW-1"): "unregistered"})

    def test_upgrade_acceptance_comes_only_from_the_protected_specification(self):
        self.journal("claim", (1, "direction", direction("ZED-9-Q")),
                     (2, "trust", {"source": "Owner", "acceptance": "accepted", "upgrade": "ZED-9", "candidate": A}))
        self.assertEqual({u: upgrade["acceptance"] for u, upgrade in self.upgrades().items()},
                         {"ZED-9": None, "ABC-1": None})
        spec = json.loads(json.dumps(fixture.SPEC))
        spec["upgrades"][1]["acceptance"] = {"status": "accepted", "verified_framework_baseline": A}
        self.spec(spec)
        self.assertEqual({u: upgrade["acceptance"] for u, upgrade in self.upgrades().items()},
                         {"ZED-9": None, "ABC-1": "accepted"})

    def test_missing_spend_is_missing_not_zero(self):
        path = self.journal("one", (1, "direction", direction("ZED-9-Q")), spend=1_000_000)
        spend = lambda: self.entries()["ZED-9-Q"]["authorizations"][0]["spent_usd"]
        self.assertEqual(spend(), 1.0)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE budget SET spend = NULL")
        self.assertIsNone(spend())
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DROP TABLE budget")
        self.assertIsNone(spend())
        self.assertEqual(self.upgrades()["ZED-9"]["totals"]["spent_usd"], 0, "Totals add only known spend")

    def test_history_link_comes_from_any_authorization_event(self):
        self.journal("one", (1, "direction", direction("ZED-9-Q")), started=10.5, spend=2_000_000, intervals=[(100, 160)])
        link = {"started": 10.5, "spent_usd": 2.0, "active_seconds": 60}
        self.journal("two", (2, "direction", direction("ZED-9-P", state="open", previous=link)),
                     (3, "direction", direction("ZED-9-P", state="closed")), started=20.5)
        self.assertEqual(self.entries()["ZED-9-P"]["authorizations"][0]["history"], "linked")
        self.assertIs(self.upgrades()["ZED-9"]["totals"]["complete"], True)

    def test_attention_is_derived_and_ends_with_resolution(self):
        now = time.time()
        self.journal("q", (1, "direction", direction("ZED-9-Q")),
                     (2, "trust", {"source": "Host verifier", "status": "Locally verified", "candidate": A}))
        incident = self.journal("p", (1, "direction", direction("ZED-9-P")),
                                (2, "trust", {"source": "GitHub main", "status": "Authorization incident", "candidate": B}))
        self.journal("over", (1, "direction", direction("side", state="open", limit_seconds=10)), intervals=[(now - 100, None)])
        self.journal("past", (1, "direction", direction("past", limit_usd=1, limit_seconds=5)), spend=2_000_000,
                     intervals=[(1, 50)])
        self.journal("lost", (1, "direction", direction("gap", previous={"started": 999.5, "spent_usd": 1, "active_seconds": 1})))
        expected = {("ZED-9-Q", "awaiting decision"), ("ZED-9-P", "authorization incident"),
                    ("side", "limit exceeded"), ("gap", "history missing")}
        self.assertEqual(self.attention(), expected, "A closed overrun is history, not a decision")
        self.assertEqual(dashboard.overview(), dashboard.overview(), "Derived deterministically")
        self.add(incident, (3, "trust", {"source": "Owner", "status": "Reconciled", "candidate": B}))
        expected.discard(("ZED-9-P", "authorization incident"))
        self.assertEqual(self.attention(), expected)
        self.journal("baseline", (5, "trust", {"source": "Owner", "acceptance": "working baseline", "candidate": A,
                                              "upgrade": "ZED-9", "objective": "ZED-9-Q"}),
                     (4, "direction", direction("ZED-9-Q")))
        expected.discard(("ZED-9-Q", "awaiting decision"))
        self.assertEqual(self.attention(), expected)
        self.add(incident, (6, "trust", {"source": "GitHub main", "status": "Authorization incident", "candidate": A}))
        self.journal("q2", (7, "direction", direction("ZED-9-Q")),
                     (8, "trust", {"source": "Host verifier", "status": "Locally verified", "candidate": B}))
        expected |= {("ZED-9-P", "authorization incident"), ("ZED-9-Q", "awaiting decision")}
        self.assertEqual(self.attention(), expected)
        spec = json.loads(json.dumps(fixture.SPEC))
        spec["upgrades"][0]["acceptance"] = {"status": "accepted"}
        self.spec(spec)
        expected.discard(("ZED-9-Q", "awaiting decision"))
        self.assertEqual(self.attention(), expected,
                         "Acceptance resolves the decision, not an incident recorded before it")
        later = self.journal("q3", (9, "direction", direction("ZED-9-Q")),
                             (10, "trust", {"source": "GitHub main", "status": "Authorization incident", "candidate": B}))
        expected.add(("ZED-9-Q", "authorization incident"))
        self.assertEqual(self.attention(), expected, "An incident recorded after acceptance needs attention")
        self.add(incident, (11, "trust", {"source": "Owner", "status": "Reconciled", "candidate": A}))
        self.add(later, (12, "trust", {"source": "Owner", "status": "Reconciled", "candidate": B}))
        self.assertEqual(self.attention(), {("side", "limit exceeded"), ("gap", "history missing")},
                         "Only reconciliation by the Owner ends an incident")

    def test_requirements_are_projected_from_the_protected_direction_documents(self):
        spec = json.loads(json.dumps(fixture.SPEC))
        spec["direction"] = ["charter.md", "DONE.md"]
        self.spec(spec)
        Path("charter.md").write_text(
            "# Charter\n\n## 1. Purpose\n\nWhy.\n\n## 8. Universal Simplicity Principle\n\n"
            "**Always strive to make everything as simple as possible, but not simpler.**\n\n- Eliminate before adding.\n\n"
            "### Minimum Sufficient Complexity\n\nA permanent requirement:\n\n"
            "**Treat every additional mechanism as a liability.**\n")
        expected = [
            {"document": "charter.md", "heading": "1. Purpose", "statement": None},
            {"document": "charter.md", "heading": "8. Universal Simplicity Principle",
             "statement": "Always strive to make everything as simple as possible, but not simpler."},
            {"document": "charter.md", "heading": "Minimum Sufficient Complexity",
             "statement": "Treat every additional mechanism as a liability."}]
        self.assertEqual(dashboard.overview()["requirements"], expected, "A missing direction document is skipped")
        with Path("charter.md").open("a") as charter:
            charter.write("\n### A new requirement\n\n**Be brief.**\n")
        self.assertEqual(dashboard.overview()["requirements"][-1],
                         {"document": "charter.md", "heading": "A new requirement", "statement": "Be brief."})


if __name__ == "__main__":
    unittest.main()

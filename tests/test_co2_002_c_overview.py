"""The dashboard projects permanent objectives and contracts without changing journals."""
import json
import unittest

from codeos2 import dashboard
import test_d_overview as fixture


class DashboardProjectionTests(unittest.TestCase):
    setUp = fixture.OverviewTests.setUp
    spec = fixture.OverviewTests.spec
    journal = fixture.OverviewTests.journal
    add = fixture.OverviewTests.add
    entries = fixture.OverviewTests.entries

    def test_projects_protected_objectives_and_registered_outcomes(self):
        self.assertEqual(dashboard.overview()["objectives"], [])
        objectives = [{"id": "second", "title": "Second", "statement": "Statement", "capabilities": ["One"]},
                      {"id": "first", "title": "First", "statement": "Statement", "capabilities": [],
                       "direction": "Not active"}]
        self.spec({**fixture.SPEC, "objectives": objectives})
        self.journal("extra", (1, "direction", {"upgrade": "EXTRA", "authorization": "open"}))
        overview = dashboard.overview()
        self.assertEqual(overview["objectives"], objectives)
        self.assertEqual({u["id"]: u["outcome"] for u in overview["upgrades"]},
                         {"ZED-9": "o", "ABC-1": "o", "EXTRA": None})

    def test_projects_mission_principles_and_registered_success_conditions(self):
        overview = dashboard.overview()
        self.assertIsNone(overview["mission"])
        self.assertEqual(overview["principles"], [])
        principles = [{"id": "simplicity", "title": "Simplicity", "statement": "Simple."}]
        upgrade = {**fixture.SPEC["upgrades"][0], "objectives": [
            {"id": "ZED-9-Q", "title": "Q", "outcome": "Understood.", "acceptance_conditions": ["Checks pass."]},
            {"id": "ZED-9-R", "title": "R"}]}
        self.spec({**fixture.SPEC, "mission": "Why.", "principles": principles,
                   "upgrades": [upgrade, *fixture.SPEC["upgrades"][1:]]})
        overview = dashboard.overview()
        self.assertEqual((overview["mission"], overview["principles"]), ("Why.", principles))
        entries = {e["id"]: e for u in overview["upgrades"] for e in u["objectives"]}
        self.assertEqual((entries["ZED-9-Q"]["outcome"], entries["ZED-9-Q"]["acceptance_conditions"]),
                         ("Understood.", ["Checks pass."]))
        self.assertNotIn("outcome", entries["ZED-9-R"])
        self.assertNotIn("acceptance_conditions", entries["ZED-9-R"])

    def test_projects_only_contract_fields_from_matching_journal_paths(self):
        event = (1, "direction", {"upgrade": "ZED-9", "objective": "ZED-9-Q", "authorization": "closed"})
        self.journal("objectives/q/checkout/.codeos2", event)
        self.journal("legacy", event)
        (self.state / "legacy/contract.json").write_text('{"intent": "Ignore"}')
        path = "objectives/q/contract.json"
        contract = self.state / path

        def projections():
            return {record["journal"]: record.get("contract")
                    for record in self.entries()["ZED-9-Q"]["authorizations"]}

        missing = {"objectives/q/checkout/.codeos2/events.sqlite3": None, "legacy/events.sqlite3": None}
        self.assertEqual(projections(), missing)
        for content in (b"{", b"[]", b"null", b"\xff"):
            with self.subTest(content=content):
                contract.write_bytes(content)
                self.assertEqual(projections(), missing)
        fields = {"intent": "Deliver", "scope": {"include": ["src"]}, "checks": ["unit", "integration"]}
        contract.write_text(json.dumps({**fields, "path": "ignored", "extra": "ignored"}))
        self.assertEqual(projections(), {**missing, "objectives/q/checkout/.codeos2/events.sqlite3":
                                        {"path": path, **fields}})
        contract.write_text("{}")
        self.assertEqual(projections()["objectives/q/checkout/.codeos2/events.sqlite3"], {"path": path})

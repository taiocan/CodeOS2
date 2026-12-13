"""Portfolio metadata is a read-only projection of the project specification."""
from pathlib import Path
import unittest

from codeos2 import dashboard
import test_d_overview as fixture


class PortfolioOverviewTests(unittest.TestCase):
    setUp = fixture.OverviewTests.setUp
    spec = fixture.OverviewTests.spec

    def test_metadata_presence_and_missing_reference_order(self):
        Path("spec/edc.md").write_text("contract", encoding="utf-8")
        Path("spec/directory").mkdir()
        metadata = {
            "core_capabilities": [], "disposition": "superseded", "superseded_by": "CO2-2",
            "edc": "spec/edc.md", "architecture": "spec/directory",
            "edc_revisions": ["Owner-approved revision"], "constraints": "Read only",
            "depends_on": ["CO2-0"],
        }
        absolute = str(Path("spec/edc.md").resolve())
        self.spec({"upgrades": [
            {"id": "CO2-1", **metadata},
            {"id": "CO2-2", "edc": absolute, "architecture": "spec/absent/file.md"},
            {"id": "CO2-3"},
        ]})
        before = set(Path.cwd().rglob("*"))
        first, second, third = dashboard.overview()["upgrades"]
        self.assertEqual({field: first[field] for field in metadata}, metadata)
        self.assertEqual(first["missing_references"], ["spec/directory"])
        self.assertEqual(second["missing_references"], [absolute, "spec/absent/file.md"])
        self.assertEqual(third["missing_references"], [])
        self.assertTrue(metadata.keys().isdisjoint(third))
        self.assertEqual(set(Path.cwd().rglob("*")), before)

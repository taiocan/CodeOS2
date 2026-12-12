"""Product requirements are projected separately from architectural requirements."""
from pathlib import Path
import unittest

from codeos2 import dashboard
import test_d_overview as fixture


class ProductRequirementsTests(unittest.TestCase):
    setUp = fixture.OverviewTests.setUp
    spec = fixture.OverviewTests.spec

    def test_missing_product_fields_have_empty_defaults(self):
        result = dashboard.overview()
        self.assertEqual(result["product_requirements"], [])
        self.assertIsNone(result["repository"])

    def test_product_fields_are_projected_without_rewriting(self):
        document = "architecture.md"
        Path(document).write_text("## Architecture\n**Keep it read-only.**\n", encoding="utf-8")
        requirements = [
            {"id": "R-2", "statement": "Show evidence.", "links": ["codeos2/dashboard.py", "../secret"]},
            {"id": "R-1", "statement": "Show requirements."},
        ]
        repository = "https://github.com/o/r"
        self.spec({**fixture.SPEC, "direction": [document], "product_requirements": requirements,
                   "repository": repository})
        result = dashboard.overview()
        self.assertEqual(result["product_requirements"], requirements)
        self.assertEqual(result["repository"], repository)
        self.assertEqual(result["requirements"], [
            {"document": document, "heading": "Architecture", "statement": "Keep it read-only."},
        ])

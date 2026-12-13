"""Artifact revisions come from literal path changes on protected main."""
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from codeos2 import dashboard
import test_co2_003_c_overview as git_fixture
import test_d_overview as overview_fixture


class ArtifactOverviewTests(unittest.TestCase):
    setUp = overview_fixture.OverviewTests.setUp
    spec = overview_fixture.OverviewTests.spec
    git = staticmethod(git_fixture.ObjectiveRegisterTests.git)

    def test_file_revisions_use_main_and_attribute_changes_to_the_merge(self):
        self.git("init", "-q", "-b", "main", "--object-format=sha1")
        edc, architecture = "spec/edc[1].md", "spec/architecture.md"
        for path in (edc, architecture):
            Path(path).write_text("base")
        self.git("add", "--", edc, architecture)
        self.git("commit", "-qm", "Base")
        base = self.git("rev-parse", "HEAD")
        self.git("checkout", "-qb", "topic")
        Path(edc).write_text("topic")
        self.git("commit", "-qam", "Topic changes EDC")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "topic", "-m", "Integrate topic")
        merge = self.git("rev-parse", "HEAD")
        Path("spec/edc1.md").write_text("Do not match this file as a glob")
        self.git("add", "spec/edc1.md")
        self.git("commit", "-qm", "Unrelated change on main")
        self.git("checkout", "-q", "topic")
        Path(architecture).write_text("Only changed on topic")
        self.git("commit", "-qam", "Topic changes architecture")
        self.spec({"upgrades": [{"id": "CO2-1", "edc": edc, "architecture": architecture,
                                "objectives": [{"id": "CO2-1-A", "contract": "./" + edc,
                                                "architecture": architecture}]}]})
        upgrade, = dashboard.overview()["upgrades"]
        objective, = upgrade["objectives"]
        self.assertEqual((upgrade["edc_revision"], upgrade["architecture_revision"]), (merge, base))
        self.assertEqual((objective["contract_revision"], objective["architecture_revision"]), (merge, base))
        self.assertEqual(objective["architecture"], architecture)
        self.assertEqual(upgrade["missing_references"], [])
        self.assertEqual(objective["missing_references"], [])

    def test_missing_invalid_untracked_and_unavailable_history(self):
        Path("spec/directory").mkdir()
        Path("spec/untracked.md").touch()
        absolute = str(Path("spec/untracked.md").resolve())
        self.spec({"upgrades": [{"id": "CO2-1", "edc": "spec/untracked.md", "objectives": [
            {"id": "CO2-1-A", "contract": absolute, "architecture": "spec/directory"},
            {"id": "CO2-1-B", "contract": "spec/untracked.md"},
            {"id": "CO2-1-C"},
        ]}]})

        def check_overview():
            upgrade, = dashboard.overview()["upgrades"]
            invalid, valid, undefined = upgrade["objectives"]
            self.assertEqual(invalid["missing_references"], [absolute, "spec/directory"])
            self.assertEqual(valid["missing_references"], [])
            self.assertEqual(undefined["missing_references"], [])
            self.assertNotIn("architecture", undefined)
            for item in (upgrade, invalid, valid, undefined):
                self.assertFalse(any(key.endswith("_revision") for key in item))

        check_overview()  # No working-directory repository.
        self.git("init", "-q", "-b", "main")
        self.git("commit", "-qm", "Base", "--allow-empty")
        check_overview()  # No matching commit.
        with patch.object(dashboard.subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 2)):
            check_overview()

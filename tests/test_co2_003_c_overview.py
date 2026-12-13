"""Registered meaning and protected-main integration are read-only projections."""
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from codeos2 import dashboard
import test_d_overview as fixture


class ObjectiveRegisterTests(unittest.TestCase):
    setUp = fixture.OverviewTests.setUp
    spec = fixture.OverviewTests.spec
    journal = fixture.OverviewTests.journal
    add = fixture.OverviewTests.add

    def test_registered_fields_are_copied_only_where_present(self):
        spec = json.loads(json.dumps(fixture.SPEC))
        meaning = dict(outcome=["Show the objective"], scope="Dashboard only",
                       acceptance_conditions=["Show evidence", "Show scope"], constraints="Read only",
                       contrasting=["No separate register"], contract="projects/p/contract.json")
        spec["upgrades"][0]["objectives"][0].update(meaning)
        self.spec(spec)
        first, second = dashboard.overview()["upgrades"][0]["objectives"]
        self.assertEqual({field: first[field] for field in meaning}, meaning)
        self.assertEqual(set(meaning).intersection(second), {"outcome"})

    @staticmethod
    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", *args], text=True,
        ).strip()

    def test_only_the_newest_matching_first_parent_commit_integrates(self):
        self.git("init", "-q", "-b", "main", "--object-format=sha1")
        self.git("commit", "-qm", "Base", "--allow-empty")
        base = self.git("rev-parse", "HEAD")
        base_tree = self.git("rev-parse", "HEAD^{tree}")
        Path("product").write_text("Verified content")
        self.git("add", "product")
        tree = self.git("write-tree")
        candidate = self.git("commit-tree", tree, "-p", base, "-m", "Verified candidate")
        self.git("branch", "candidate", candidate)
        merge = self.git("commit-tree", base_tree, "-p", base, "-p", candidate, "-m", "Merge with base content")
        self.git("update-ref", "refs/heads/main", merge)
        direction = (1, "direction", {"authorization": "closed", "upgrade": "ZED-9", "objective": "ZED-9-Q"})
        pass_event = {"source": "GitHub Actions", "verdict": "pass", "candidate": candidate}
        journal = self.journal("one", direction, (2, "trust", pass_event))

        def state():
            upgrade = dashboard.overview()["upgrades"][0]
            return upgrade["objectives"][0]["acceptance"], upgrade["attention"]

        none = dict(state="none", candidate=None, source=None, ts=None)
        self.assertEqual(state(), (none, [{"entry": "ZED-9-Q", "reason": "awaiting decision"}]))
        older = self.git("commit-tree", tree, "-p", merge, "-m", "First integration")
        newest = self.git("commit-tree", tree, "-p", older, "-m", "Newest integration")
        tip = self.git("commit-tree", base_tree, "-p", newest, "-m", "Different tree at tip")
        self.git("update-ref", "refs/heads/main", tip)
        self.assertEqual(state(), (dict(state="integrated", candidate=newest,
                                        source="Protected main, same tree as " + candidate[:12], ts=None), []))
        with patch.object(dashboard.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(state()[0], none)
        self.add(journal, (3, "trust", {**pass_event, "verdict": "fail"}),
                 (4, "trust", {**pass_event, "source": "FreeHand"}))
        self.assertEqual(state(), (none, []))

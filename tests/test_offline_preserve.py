"""Omission keeps earlier framework-suite logs without attributing them to the current attempt."""
from pathlib import Path
import unittest
from unittest.mock import patch

import test_offline_maintenance as fixture
from codeos2.objective.verify import Sandbox, offline

PROJECT = fixture.PROJECT


class PreserveEarlierLogs(unittest.TestCase):
    setUp, git, write, commit = (fixture.OfflineMaintenanceTests.setUp, fixture.OfflineMaintenanceTests.git,
                                 fixture.OfflineMaintenanceTests.write, fixture.OfflineMaintenanceTests.commit)

    def test_earlier_suite_logs_are_kept_outside_the_attempt_logs(self):
        self.write(fixture.CASE, "changed\n")
        candidate = self.commit()
        evidence = self.root / "evidence" / candidate
        evidence.mkdir(parents=True)
        for name in fixture.FRAMEWORK:
            (evidence / name).write_text(f"earlier {name}\n")
        with patch.object(Sandbox, "run", side_effect=lambda *a, **k: a[5].write_text("ok\n") or True):
            box = self.root / "box"
            box.mkdir()
            offline(self.objective, candidate, Sandbox(box, 30), evidence, require_checks=True)
        self.assertEqual({log.name for log in evidence.glob("*.log")}, {*fixture.STRUCTURAL, fixture.NOTE})
        kept = [p for p in (self.root / "evidence").iterdir() if p.is_dir() and p != evidence]
        self.assertEqual(len(kept), 1)
        self.assertEqual({p.name: p.read_text() for p in kept[0].iterdir()},
                         {name: f"earlier {name}\n" for name in fixture.FRAMEWORK})


if __name__ == "__main__":
    unittest.main()

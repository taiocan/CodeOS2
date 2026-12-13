"""The engineering journal works independently of its read-only viewer."""
from contextlib import chdir, closing
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from codeos2 import dashboard, journal


class JournalTests(unittest.TestCase):
    def test_trusted_writers_share_the_journal_without_the_dashboard_file(self):
        package = Path(journal.__file__).parent
        with TemporaryDirectory() as workdir:
            shutil.copytree(package, Path(workdir) / "codeos2",
                            ignore=shutil.ignore_patterns("dashboard.py", "__pycache__"))
            subprocess.run([sys.executable, "-EB", "-c", '''
from contextlib import closing
import json
from pathlib import Path
from stat import S_IMODE
import sys

from codeos2 import budget, hosted, journal, objective, relay, vm, watch

assert "codeos2.dashboard" not in sys.modules
assert journal.DATABASE == Path(".codeos2/events.sqlite3")
assert budget.connect is vm.connect is journal.connect
budget.ledger(initialize=True)
assert S_IMODE(journal.DATABASE.parent.stat().st_mode) == 0o700
writers = (journal, relay, watch, hosted, objective)
for writer in writers:
    writer.record("trust", writer=writer.__name__)
with closing(vm.connect()) as db:
    rows = db.execute("SELECT id, layer, body FROM events ORDER BY id").fetchall()
assert [(i, layer, json.loads(body)) for i, layer, body in rows] == [
    (i, "trust", {"writer": writer.__name__}) for i, writer in enumerate(writers, 1)
]
'''], cwd=workdir, check=True, timeout=10)

    def test_overview_and_identity_follow_the_current_journal(self):
        with TemporaryDirectory() as workdir, chdir(workdir):
            Path("spec").mkdir()
            Path("spec/project.json").write_text('{"upgrades": []}', encoding="utf-8")
            original_identity = dashboard.identity()
            with patch.object(journal, "DATABASE", Path("redirected/local.sqlite3")):
                journal.record("direction", authorization="open", upgrade="TEST")
                self.assertNotEqual(dashboard.identity(), original_identity)
                upgrade, = dashboard.overview()["upgrades"]
                self.assertEqual(upgrade["id"], "TEST")
            self.assertEqual(dashboard.identity(), original_identity)
            self.assertEqual(dashboard.overview()["upgrades"], [])

    def test_event_stream_waits_without_initializing_the_journal(self):
        with TemporaryDirectory() as workdir:
            path = Path(workdir) / "state/local.sqlite3"
            handler = Mock(path="/events?after=1", headers={"Host": f"localhost:{dashboard.PORT}"})
            heartbeats = []
            events = []

            def write(body):
                if body == b": heartbeat\n\n":
                    heartbeats.append(body)
                    if len(heartbeats) == 1:
                        self.assertFalse(path.parent.exists())
                        path.parent.mkdir()
                        path.touch()
                    else:
                        self.assertEqual(path.stat().st_size, 0)
                        journal.record("trust", status="before cursor")
                        journal.record("trust", status="visible")
                else:
                    events.append(body)
                    raise BrokenPipeError

            handler.wfile.write.side_effect = write
            with patch.object(journal, "DATABASE", path), patch.object(dashboard.time, "sleep"):
                dashboard.Dashboard.do_GET(handler)
            self.assertEqual(len(heartbeats), 2)
            event, = events
            cursor, data = event.splitlines()[:2]
            self.assertEqual(cursor, b"id: 2")
            self.assertEqual(json.loads(data.removeprefix(b"data: "))["status"], "visible")
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone(), (2,))

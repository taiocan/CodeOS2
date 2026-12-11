"""Production relay streaming and runner resume under authoritative authorization."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request, build_opener

from codeos2 import budget, relay, runner

MONTH = 30 * 24 * 3600
FIRST = b'data: {"type":"fixture.first"}\n\n'
COMPLETED = b"data: " + json.dumps({"type": "response.completed", "response": {
    "status": "completed", "model": relay.MODEL, "service_tier": "default",
    "usage": {"input_tokens": 1000, "output_tokens": 100},
}}).encode() + b"\n\n"


def open_ledger(age=0, **options):
    with patch("codeos2.budget.time.time", return_value=time.time() - age):
        return budget.ledger(initialize=True, **options)[0]


class Fixture(unittest.TestCase):
    def setUp(self):
        self.reset()

    def reset(self):
        """Give each case its own ledger."""
        self.doCleanups()
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / ".codeos2").mkdir()
        self.database = self.root / ".codeos2/events.sqlite3"
        self.enterContext(patch("codeos2.dashboard.DATABASE", self.database))


class RelayStreamTests(Fixture):
    def stream(self, script):
        """Send one request through the real relay to a real loopback HTTP provider.

        Script items are bytes to send, seconds to stay quiet, or "headers".
        Returns the status, the body and the time the relay ended the response.
        """
        stop = Event()
        self.upstream_calls = 0
        case = self

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                case.upstream_calls += 1
                self.rfile.read(int(self.headers["Content-Length"]))
                try:
                    for item in script:
                        if item == "headers":
                            self.send_response(200)
                            self.send_header("Content-Type", "text/event-stream")
                            self.end_headers()
                        elif isinstance(item, bytes):
                            self.wfile.write(item)
                            self.wfile.flush()
                        elif stop.wait(item):
                            return
                except OSError:
                    pass

        class Opener:
            def open(self, outbound, timeout):
                url = f"http://127.0.0.1:{provider.server_port}/"
                return build_opener().open(Request(url, outbound.data), timeout=timeout)

        settings = {"CODEOS2_MODEL": relay.MODEL, "OPENAI_API_KEY": "fixture",
                    "CODEOS2_OUTPUT_TOKEN_CAP": str(relay.OUTPUT_CAP),
                    "CODEOS2_REQUEST_COST_CAP": str(relay.REQUEST_CAP)}
        path = self.root / "relay.sock"
        client = http.client.HTTPConnection("localhost")
        with (ThreadingHTTPServer(("127.0.0.1", 0), Provider) as provider,
              patch.dict(os.environ, settings),
              patch.object(relay, "build_opener", return_value=Opener()),
              relay.server(path) as server):
            threads = [Thread(target=item.serve_forever) for item in (provider, server)]
            for thread in threads:
                thread.start()
            try:
                client.sock = socket.socket(socket.AF_UNIX)
                client.sock.settimeout(10)
                client.sock.connect(str(path))
                client.request("POST", "/v1/responses", json.dumps({
                    "model": relay.MODEL, "stream": True, "input": "fixture",
                }))
                try:
                    response = client.getresponse()
                    status, body = response.status, response.read()
                except http.client.RemoteDisconnected:
                    status, body = None, b""
                except TimeoutError:
                    self.fail("The relay held the request open past its authorization")
                ended = time.time()
                # Reconciliation may follow the last forwarded byte.
                settle = time.monotonic() + 1
                while (COMPLETED in body and budget.snapshot()["spend"] == relay.REQUEST_CAP
                       and time.monotonic() < settle):
                    time.sleep(0.02)
                return status, body, ended
            finally:
                stop.set()
                client.close()
                provider.shutdown()
                server.shutdown()
                for thread in threads:
                    thread.join(4)

    def assert_delivered(self, script):
        status, body, _ = self.stream(script)
        self.assertEqual(status, 200)
        self.assertEqual(body, FIRST + COMPLETED, "The stream must arrive complete and unaltered")
        self.assertEqual(self.upstream_calls, 1)
        self.assertEqual(budget.snapshot()["spend"], relay.cost(1000, 0, 100))

    def test_quiet_periods_do_not_end_an_authorized_stream(self):
        open_ledger(durable=True, expiry=time.time() + 60)
        # One pause falls between events and one inside an event line.
        self.assert_delivered(["headers", FIRST, 3, COMPLETED[:20], 3, COMPLETED[20:]])

    def test_exhaustion_ends_a_quiet_request_and_keeps_its_reservation(self):
        for limit in ("expiry", "active"):
            for phase, opening in (("before headers", [12, "headers"]), ("mid-stream", ["headers", FIRST, 12])):
                with self.subTest(limit=limit, phase=phase):
                    self.reset()
                    cutoff = time.time() + 2
                    if limit == "expiry":
                        open_ledger(durable=True, expiry=cutoff)
                    else:
                        open_ledger(durable=True)
                        budget.reconcile_interval("run:open", "run", cutoff - budget.SECONDS, None)
                    _, body, ended = self.stream([*opening, COMPLETED])
                    self.assertEqual(self.upstream_calls, 1)
                    self.assertLess(ended, cutoff + 3)
                    self.assertNotIn(b"response.completed", body)
                    self.assertEqual(budget.snapshot()["spend"], relay.REQUEST_CAP)

    def test_durable_authorization_streams_after_a_long_pause(self):
        for age in (0, MONTH):
            with self.subTest(age=age):
                self.reset()
                open_ledger(age, durable=True)
                self.assert_delivered(["headers", FIRST, COMPLETED])


class RunnerResumeTests(Fixture):
    def resume(self, deadline, pending=None, git=None, diff=b""):
        """Resume the production runner. Return its launches, preparation and error."""
        project = self.root / "project"
        project.mkdir()
        (project / "contract.json").write_text(json.dumps({
            "intent": "pilot", "interface": "fixture", "checks": ["journey"],
        }))
        session = {"project": str(project), "base": "base", "vm": "pilot", "guest_repo": "/guest",
                   "deadline": deadline, "freehand_session": "native", "attempt": 0}
        if pending:
            session["pending"] = pending
        self.checkpoint = self.root / ".codeos2/session.json"
        runner.save_session(self.checkpoint, session)
        self.saved = self.checkpoint.read_bytes()
        real_popen = subprocess.Popen
        launches = []

        def launch(command, *args, **kwargs):
            launches.append(command)
            return real_popen(["/bin/sh", "-c", "exit 0"], *args, **kwargs)

        prepare = Mock()
        self.watch = Mock(side_effect=ValueError("Fixture stops at hosted observation"))
        with (
            patch.object(runner, "Path", side_effect=lambda path: self.root / path),
            patch.object(runner, "git", side_effect=git or ["base", "base refs/heads/main", ""]),
            patch.object(runner, "guest", return_value=SimpleNamespace(stdout=diff)),
            patch.object(runner, "watch", self.watch),
            patch.object(runner.subprocess, "Popen", side_effect=launch),
            self.assertRaises((ValueError, TimeoutError)) as stopped,
        ):
            runner.run(SimpleNamespace(project=project, vm="pilot", guest_repo="/guest", resume=True), prepare)
        return launches, prepare, stopped.exception

    def authorize(self, kind):
        """Return the checkpoint deadline that matches the SQLite authorization."""
        self.reset()
        expiry = time.time() + 600 if kind == "explicit expiry" else None
        started = open_ledger(durable=kind != "legacy", expiry=expiry)
        return started + budget.SECONDS if expiry is None else expiry

    def test_resume_requires_the_authorized_deadline(self):
        hosted = {"candidate": "candidate", "tree": "tree", "run_id": "1"}
        for kind in ("legacy", "explicit expiry", "durable"):
            with self.subTest(kind=kind, shift=0):
                launches, prepare, _ = self.resume(self.authorize(kind))
                self.assertEqual(len(launches), 1)
                prepare.assert_called()
            for shift in (86400, -60):
                for pending in (None, hosted):
                    with self.subTest(kind=kind, shift=shift, pending=bool(pending)):
                        launches, prepare, error = self.resume(self.authorize(kind) + shift, pending)
                        self.assertIsInstance(error, ValueError)
                        self.assertEqual(launches, [])
                        prepare.assert_not_called()
                        self.watch.assert_not_called()
                        self.assertEqual(self.checkpoint.read_bytes(), self.saved)
                        self.assertEqual(budget.snapshot()["active"], 0)

    def test_durable_authorization_resumes_after_a_long_pause(self):
        for age in (0, MONTH):
            with self.subTest(age=age):
                self.reset()
                started = open_ledger(age, durable=True)
                budget.reconcile_interval("earlier", "earlier", started, started + 100)
                launches, _, _ = self.resume(started + budget.SECONDS)
                self.assertEqual(len(launches), 1)
                command = launches[0]
                bounds = [float(item) for item in command[:command.index("ssh")]
                          if item.replace(".", "", 1).isdigit()]
                self.assertEqual(len(bounds), 1)
                self.assertGreater(bounds[0], budget.SECONDS - 200)
                self.assertLessEqual(bounds[0], budget.SECONDS - 100 + 10,
                                     "The run is bounded by the remaining active allowance")
                with sqlite3.connect(self.database) as db:
                    self.assertEqual(db.execute(
                        "SELECT count(*), count(ended_at) FROM intervals").fetchone(), (2, 2))
                self.assertLess(budget.snapshot()["active"], 110, "The pause itself is not charged")

    def test_hosted_cutoff_comes_from_the_authorization(self):
        """The start + SECONDS checkpoint value of a durable authorization is not a cutoff."""
        for kind in ("legacy", "explicit expiry", "durable"):
            with self.subTest(kind=kind, stage="observe"):
                deadline = self.authorize(kind)
                self.resume(deadline, {"candidate": "candidate", "tree": "tree", "run_id": "1"})
                self.watch.assert_called_once_with(
                    "1", deadline=None if kind == "durable" else deadline, baseline="base")
            with self.subTest(kind=kind, stage="dispatch"):
                deadline = self.authorize(kind)
                replies = {"rev-parse": "base", "ls-remote": "base refs/heads/main",
                           "write-tree": "tree", "commit-tree": "candidate"}
                runs = json.dumps({"workflow_runs": [
                    {"id": 1, "head_sha": "base", "display_title": "Verify candidate"}]})
                with (patch.object(runner, "command") as command, patch.object(runner, "inspect"),
                      patch.object(runner, "call", return_value=runs)):
                    self.resume(deadline, git=lambda name, *args: replies.get(name, ""), diff=b"patch")
                sent = [item for call in command.call_args_list for item in call.args[0]
                        if str(item).startswith("deadline=")]
                # B2 owns hosted enforcement for durable work without an expiry.
                self.assertEqual(sent, [] if kind == "durable" else [f"deadline={int(deadline)}"])

    def test_legacy_authorization_still_expires_after_a_long_pause(self):
        started = open_ledger(MONTH)
        launches, prepare, _ = self.resume(started + budget.SECONDS)
        self.assertEqual(launches, [])
        prepare.assert_not_called()

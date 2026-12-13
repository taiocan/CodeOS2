from contextlib import closing
import sqlite3
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from codeos2 import budget, dashboard, relay, runner
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal

# CO2-015-A migration: real-format revisions instead of placeholders; verdicts are read from the journal.
BASE, MAIN, CANDIDATE = "b" * 40, "a" * 40, "c" * 40


def trusted_verdicts(database, candidate):
    """Trusted local verdicts recorded for a candidate, however the runner records them."""
    with closing(sqlite3.connect(database)) as db:
        bodies = [json.loads(body) for body, in db.execute("SELECT body FROM events WHERE layer='trust'")]
    return [body.get("verdict") or "pass" for body in bodies if body.get("candidate") == candidate
            and (body.get("verdict") in ("pass", "fail") or body.get("status") == "Locally verified")]


class ModelControls(unittest.TestCase):
    def test_sol_configuration_and_usage(self):
        usage = {"status": "completed", "model": relay.SOL, "service_tier": "default",
                 "usage": {"input_tokens": 272000, "output_tokens": 32768}}
        self.assertEqual(relay.completion_charge(usage, 32768, relay.SOL), 1108448)
        self.assertIsNone(relay.completion_charge(usage, relay.OUTPUT_CAP))
        usage["usage"]["input_tokens"] += 1
        self.assertIsNone(relay.completion_charge(usage, 32768, relay.SOL))
        with TemporaryDirectory() as directory, patch.dict(os.environ, {
            "CODEOS2_MODEL": relay.SOL, "CODEOS2_OUTPUT_TOKEN_CAP": "32768",
            "CODEOS2_REQUEST_COST_CAP": "1108448", "OPENAI_API_KEY": "test",
        }):
            with relay.server(Path(directory) / "relay.sock") as server:
                self.assertEqual(server.model, relay.SOL)
            with patch.dict(os.environ, {"CODEOS2_REQUEST_COST_CAP": "1108447"}):
                with self.assertRaises(ValueError):
                    relay.server(Path(directory) / "relay.sock")

    def test_sol_rejects_large_bodies_and_images_before_reservation(self):
        handler = object.__new__(relay.Relay)
        handler.path = "/v1/responses"
        handler.server = SimpleNamespace(model=relay.SOL)
        handler.send_error = Mock()
        handler.rfile = Mock()
        handler.headers = {"Content-Length": "256001"}
        with patch.object(relay, "reserve") as reserve:
            handler.do_POST()
            self.assertEqual(handler.send_error.call_args.args[0], 413)
            handler.rfile.read.assert_not_called()
            body = json.dumps({"model": relay.SOL, "stream": True, "input": [{
                "role": "user", "content": [{"type": "input_image", "image_url": "data:image/png,abc"}],
            }]}).encode()
            handler.headers = {"Content-Length": str(len(body))}
            handler.rfile = io.BytesIO(body)
            handler.do_POST()
            self.assertEqual(handler.send_error.call_args.args[0], 400)
            reserve.assert_not_called()

    def test_stream_reconciles_after_downstream_disconnect(self):
        handler = object.__new__(relay.Relay)
        handler.server = SimpleNamespace(model=relay.SOL, output_cap=32768, request_cap=1108448)
        handler.wfile = Mock()
        handler.wfile.write.side_effect = BrokenPipeError
        response = {"type": "response.completed", "response": {
            "model": relay.SOL, "status": "completed", "service_tier": "default",
            "usage": {"input_tokens": 20, "input_tokens_details": {"cached_tokens": 10}, "output_tokens": 10},
        }}
        stream = io.BytesIO(b"data: {}\n\ndata: " + json.dumps(response).encode() + b"\n\n")
        with patch.object(relay, "snapshot", return_value={"active": 0, "expiry": None}), \
                patch.object(relay, "reconcile", return_value=(0, 139)) as reconcile, patch.object(relay, "record"):
            handler.stream(stream, SimpleNamespace(expired=lambda: False), "request")
        reconcile.assert_called_once_with(1108448, 139, request_id="request")


@unittest.skipUnless(hasattr(os, "pidfd_open") and Path("/proc/locks").is_file(), "requires Linux pidfds")
class GuestAccounting(unittest.TestCase):
    def test_posix_lock_identity_and_cutoff(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            pidfile = root / "qemu.pid"
            # The file contents deliberately name the wrong PID; only the kernel lock counts.
            pidfile.write_text(str(os.getpid()))
            code = "import fcntl, sys, time; f = open(sys.argv[1], 'r+'); fcntl.lockf(f, fcntl.LOCK_EX); print('locked', flush=True); time.sleep(30)"
            with subprocess.Popen(["qemu-system-test", "-c", code, str(pidfile)], executable=sys.executable,
                                  stdout=subprocess.PIPE, text=True) as process:
                try:
                    self.assertEqual(process.stdout.readline().strip(), "locked")
                    self.assertEqual(runner.lock_holder(pidfile), process.pid)
                    with patch.object(journal, "DATABASE", root / "ledger.sqlite3"), \
                            patch.object(relay, "SECONDS", 0.2):
                        budget.ledger(initialize=True, durable=True)
                        activity = runner.GuestActivity(pidfile, time.time())
                        activity.discover()
                        deadline = time.monotonic() + 5
                        while activity.interval is not None and time.monotonic() < deadline:
                            time.sleep(0.01)
                        self.assertIsNone(activity.interval)
                        self.assertTrue(runner.threads_stopped(process.pid))
                        charged = budget.snapshot()["active"]
                        time.sleep(0.02)
                        self.assertEqual(budget.snapshot()["active"], charged)
                        with self.assertRaises(TimeoutError):
                            activity.resume()
                finally:
                    process.kill()


class FreeHandCompletion(unittest.TestCase):
    def test_last_result_controls_completion_and_resume_keeps_session(self):
        session = {"attempt": 1, "freehand_session": "native-id"}
        events = [{"type": "session", "id": "native-id"}, {"type": "result", "status": "replied"},
                  {"type": "result", "status": "incomplete"}]
        process = SimpleNamespace(stdout=[json.dumps(event) for event in events], wait=lambda: 0, poll=lambda: 0)
        args = SimpleNamespace(vm="guest", guest_repo="/repo", resume=True)
        with TemporaryDirectory() as directory, patch.object(runner, "record"), patch.object(runner, "guest"), \
                patch.object(runner, "reconcile_interval", create=True), patch.object(runner.subprocess, "Popen") as start:
            start.return_value.__enter__.return_value = process
            path = Path(directory) / "session.json"
            with self.assertRaisesRegex(ValueError, "did not finish"):
                runner.freehand_turn(args, path, session, "fix", lambda: 60, None, framework=True)
            self.assertNotIn("turn_finished", session)
            self.assertEqual(json.loads(path.read_text())["freehand_session"], "native-id")
            self.assertIn("--effort medium --resume native-id", start.call_args.args[0][-1])
            for status in ("done", "replied"):
                with self.subTest(status=status):
                    process.stdout[-1] = json.dumps({"type": "result", "status": status})
                    runner.freehand_turn(args, path, session, "fix", lambda: 60, None, framework=True)
                    self.assertTrue(session.pop("turn_finished"))


class FrameworkVerification(unittest.TestCase):
    def test_local_success_orders_guest_and_model_access_and_stays_terminal(self):
        order = []
        activity = SimpleNamespace(resume=lambda: order.append("resume"), suspend=lambda: order.append("suspend"))
        contract = {"intent": "improve", "interface": "compatible", "checks": ["test"],
                    "scope": ["codeos2/"], "rounds": 1, "verifier": "verify.sh", "mode": "framework"}
        with TemporaryDirectory() as directory, patch.object(runner, "git") as git, \
                patch.object(runner, "ledger", return_value=(100, 0)), \
                patch.object(runner, "snapshot", return_value={"active": 0, "expiry": None}), \
                patch.object(runner, "seed_guest"), patch.object(journal, "DATABASE", Path(directory) / "events.sqlite3"), \
                patch.object(runner, "freehand_turn"), \
                patch.object(runner, "framework_candidate", return_value=(CANDIDATE, "tree")), \
                patch.object(runner, "verify_local", side_effect=lambda _verifier, mode, *_: order.append(mode)):
            git.side_effect = lambda *args: {"rev-parse": BASE, "ls-remote": MAIN + " refs/heads/main"}.get(args[0], "")
            project = Path(directory)
            (project / "verify.sh").touch()
            args = SimpleNamespace(project=directory, vm="guest", guest_repo="/repo", resume=False)
            path = project / "session.json"
            hooks = (activity, lambda: order.append("model"), lambda: order.append("close"), activity.suspend)
            runner.run_framework(args, path, contract, None, *hooks)
            self.assertEqual(order, ["resume", "resume", "model", "close", "suspend", "offline", "resume", "guest", "suspend"])
            git.assert_called_with("update-ref", f"refs/heads/candidates/{CANDIDATE}", CANDIDATE)
            self.assertEqual(trusted_verdicts(Path(directory) / "events.sqlite3", CANDIDATE), ["pass"])
            checkpoint = json.loads(path.read_text())
            self.assertEqual(checkpoint["outcome"], "verified")
            args.resume = True
            order.clear()
            runner.run_framework(args, path, contract, checkpoint, *hooks)
            self.assertEqual(order, [])


    def test_round_limit_and_failed_resume_does_not_touch_guest(self):
        for rounds in (0, 2):
            with self.subTest(rounds=rounds), TemporaryDirectory() as directory:
                root = Path(directory)
                state = root / ".codeos2"
                state.mkdir()
                path = state / "session.json"
                (state / "live-approved-base").write_text(BASE)
                contract = {"intent": "improve", "interface": "compatible", "checks": ["test"],
                            "scope": ["codeos2/"], "rounds": rounds, "verifier": "verify.sh", "mode": "framework"}
                (root / "verify.sh").touch()
                (root / "contract.json").write_text(json.dumps(contract))
                args = SimpleNamespace(project=root, vm="guest", guest_repo="/repo", resume=False)
                with patch.object(runner, "Path", side_effect=lambda path: root / path if str(path).startswith(".codeos2") else Path(path)), \
                        patch.object(runner, "git", side_effect=lambda *args: {
                            "rev-parse": BASE, "ls-remote": MAIN + " refs/heads/main"}.get(args[0], "")), \
                        patch.object(journal, "DATABASE", state / "events.sqlite3"), \
                        patch.object(runner, "GuestActivity") as activity, patch.object(runner, "guest") as guest, \
                        patch.object(runner, "relay_server") as relay_server, \
                        patch.object(runner, "ensure_dashboard"), patch.object(runner, "record"), \
                        patch.object(runner, "freehand_turn") as turn, patch.object(runner, "seed_guest"), \
                        patch.object(runner, "framework_candidate", side_effect=ValueError("invalid tree")):
                    budget.ledger(initialize=True, durable=True)
                    hooks = (activity.return_value, Mock(), Mock(), Mock())
                    with self.assertRaisesRegex(ValueError, "feedback rounds exhausted"):
                        runner.run_framework(args, path, contract, None, *hooks)
                    self.assertEqual(turn.call_count, rounds + 1)
                    self.assertNotIn("Verifier feedback", turn.call_args_list[0].args[3])
                    for call in turn.call_args_list[1:]:
                        self.assertIn("Verifier feedback: invalid tree", call.args[3])
                    self.assertEqual(json.loads(path.read_text())["outcome"], "failed")
                    activity.reset_mock()
                    turn.reset_mock()
                    args.resume = True
                    with self.assertRaisesRegex(ValueError, "feedback rounds exhausted"):
                        runner.start(args)
                    activity.assert_not_called()
                    guest.assert_not_called()
                    relay_server.assert_not_called()
                    turn.assert_not_called()

    def test_existing_expiring_ledger_is_refused_without_changes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "contract.json").write_text(json.dumps({"mode": "framework"}))
            db = root / "events.sqlite3"
            with patch.object(runner, "Path", side_effect=lambda path: root / path if str(path).startswith(".codeos2") else Path(path)), \
                    patch.object(journal, "DATABASE", db), patch.object(runner, "GuestActivity") as activity:
                budget.ledger(initialize=True, expiry=time.time() + 100)
                budget.reserve(100, request_id="keep")
                before = db.read_bytes()
                args = SimpleNamespace(project=root, vm="guest", guest_repo="/repo", resume=False)
                with self.assertRaisesRegex(ValueError, "without expiry"):
                    runner.start(args)
                activity.assert_not_called()
                self.assertEqual(db.read_bytes(), before)

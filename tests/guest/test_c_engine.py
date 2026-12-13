"""A framework objective through the production runner, with real FreeHand in the real guest.

A scripted loopback provider replaces the model. A local process stands in for QEMU, so candidate
code can run in a sandbox. The maintainer checks real QEMU suspension separately.
"""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from uuid import uuid4

KEY = "sk-canary-" + uuid4().hex
VM = "codeos2-pilot"
BIN = str(Path(__file__).with_name("bin"))
SETTINGS = {"CODEOS2_MODEL": "gpt-6.2-sol", "CODEOS2_OUTPUT_TOKEN_CAP": "32768",
            "CODEOS2_REQUEST_COST_CAP": "1108448", "CODEOS2_BUDGET_CAP": "8000000", "CODEOS2_ACTIVE_SECONDS": "2700"}
STAND_IN = """
import fcntl, os, sys, time
stream = open(sys.argv[-1], "a+")
fcntl.lockf(stream, fcntl.LOCK_EX)
stream.truncate(0); stream.write(f"{os.getpid()}\\n"); stream.flush()
time.sleep(600)
"""
VERIFIER = """
cd "$(dirname "$0")"
state=$(sed 's/.*) //' /proc/$(cat "$ROOT/.codeos2/guest/qemu.pid")/stat | cut -c1)
relay=closed
[ "$1" = offline ] || ! ssh -o BatchMode=yes -- codeos2-pilot 'bash -c "</dev/tcp/127.0.0.1/8766"' 2>/dev/null || relay=open
echo "$1 $2 $state $relay ${OPENAI_API_KEY:-nokey}" >> log
[ ! -s failures ] || { head -1 failures; sed -i 1d failures; exit 1; }
"""


class Provider(BaseHTTPRequestHandler):
    """Plays scripted shell commands. None ends a turn."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        owner, raw = self.server, self.rfile.read(int(self.headers["Content-Length"]))
        body = json.loads(raw)
        owner.log.append({"bytes": len(raw), "body": body})
        time.sleep(owner.delay)
        summary = not body.get("tools")
        step = owner.script.pop(0) if owner.script and not summary else None
        if step:
            output = [{"type": "function_call", "id": "f", "call_id": f"c{len(owner.log)}", "name": "bash",
                       "status": "completed", "arguments": json.dumps({"command": step, "description": "Fixture"})}]
        else:
            output = [{"type": "message", "id": "m", "role": "assistant", "status": "completed", "content": [
                {"type": "output_text", "text": "## Goal\nscripted" if summary else "Done.", "annotations": []}]}]
        if owner.opaque and not summary:
            output.insert(0, {"type": "reasoning", "id": "r", "summary": [], "encrypted_content": "e" * owner.opaque})
        response = {"id": "r", "status": "completed", "model": body["model"], "service_tier": "default",
                    "output": output, "usage": {
                        "input_tokens": len(raw) // 8, "output_tokens": 50, "total_tokens": len(raw) // 8 + 50,
                        "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        events = [{"type": "response.output_item.done", "output_index": n, "item": item}
                  for n, item in enumerate(output)]
        for event in (*events, {"type": "response.completed", "response": response}):
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())


def ssh(script):
    return subprocess.run(["/usr/bin/ssh", "-o", "BatchMode=yes", VM, script],
                          capture_output=True, text=True, timeout=30).stdout


def edit(path="codeos2/value.py"):
    return f"echo '# edit' >> {path} && git add -A && git commit -qm edit"


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "host"
        self.home = f"/home/pilot/check-{uuid4().hex[:12]}"
        self.repo = self.home + "/workspace"
        self.addCleanup(ssh, f"rm -rf {self.home} {self.home}-tmp")
        self.environment = {**os.environ, **SETTINGS, "PATH": BIN + ":" + os.environ["PATH"], "OPENAI_API_KEY": KEY,
                            "CHECK_GUEST_HOME": self.home, "CHECK_GH_LOG": str(self.root / "../gh"),
                            "ROOT": str(self.root), "GIT_CONFIG_GLOBAL": "/dev/null"}
        for role in ("AUTHOR", "COMMITTER"):
            self.environment |= {f"GIT_{role}_NAME": "fixture", f"GIT_{role}_EMAIL": "fixture@codeos2.invalid"}
        self.root.mkdir()
        origin = self.root.with_name("origin")
        self.git("init", "-q", "--bare", str(origin))
        self.git("init", "-q", "-b", "main")
        (self.root / "codeos2").mkdir()
        (self.root / "codeos2/value.py").write_text("VALUE = 1\n")
        (self.root / "README.md").write_text("fixture\n")
        (self.root / ".gitignore").write_text(".codeos2/\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "main")
        self.git("remote", "add", "origin", str(origin))
        self.git("push", "-q", "origin", "main")
        self.published = self.git("ls-remote", "origin")
        self.git("checkout", "-qb", "reference")  # Host-only work that must never reach the guest.
        (self.root / "codeos2/value.py").write_text("VALUE = 'reference'\n")
        self.git("commit", "-qam", "reference")
        self.secret = self.git("rev-parse", "HEAD")
        self.git("checkout", "-qb", "work", "main")
        (self.root / "codeos2/value.py").write_text("VALUE = 2\n")
        self.git("commit", "-qam", "unpromoted baseline")
        self.base = self.git("rev-parse", "HEAD")
        state = self.root / ".codeos2"
        self.objective = state / "objective"
        self.objective.mkdir(parents=True)
        (state / "guest").mkdir()
        (state / "live-approved-base").write_text(self.base + "\n")
        (self.objective / "verify.sh").write_text(VERIFIER)
        (self.objective / "failures").write_text("")
        self.contract(rounds=2)
        pidfile = state / "guest/qemu.pid"
        self.vm = subprocess.Popen(["qemu-system-x86_64", "-c", STAND_IN, "-pidfile", str(pidfile)],
                                   executable=sys.executable)
        self.addCleanup(self.vm.wait)
        self.addCleanup(self.vm.kill)
        self.wait(lambda: pidfile.exists() and pidfile.read_text().endswith("\n"))
        self.provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        self.provider.log, self.provider.script, self.provider.delay, self.provider.opaque = [], [], 0, 0
        Thread(target=self.provider.serve_forever, daemon=True).start()
        self.addCleanup(self.provider.server_close)
        self.addCleanup(self.provider.shutdown)

    def contract(self, **changes):
        (self.objective / "contract.json").write_text(json.dumps({
            "mode": "framework", "intent": "Fixture intent.", "interface": "Fixture interface.",
            "checks": ["fixture"], "scope": ["codeos2/"], "verifier": "verify.sh", **changes}))

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, env=self.environment, check=True,
                              capture_output=True, text=True).stdout.strip()

    def wait(self, condition, seconds=40):
        limit = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), limit, "The scenario did not reach the expected point")
            time.sleep(0.02)

    def start(self, resume=False, **environment):
        return subprocess.Popen(
            [sys.executable, "-B", __file__, "--child", str(self.provider.server_port), str(self.objective),
             self.repo, *(["--resume"] if resume else [])], cwd=self.root, text=True, start_new_session=True,
            env={**self.environment, **environment}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def finish(self, process):
        output, _ = process.communicate(timeout=90)
        self.assertNotIn(KEY, output)
        self.assertEqual(Path(f"/proc/{self.vm.pid}/stat").read_text().rsplit(")", 1)[1].split()[0], "T",
                         "The guest must be suspended on exit")
        return process.returncode, output

    def rows(self, query):
        with closing(sqlite3.connect(self.root / ".codeos2/events.sqlite3")) as db:
            return db.execute(query).fetchall()

    def candidates(self):
        return self.git("for-each-ref", "--format=%(objectname)", "refs/heads/candidates").split()

    def checks(self):
        path = self.objective / "log"
        return [line.split() for line in path.read_text().splitlines()] if path.exists() else []

    def assert_settled(self):
        self.assertEqual(self.rows("SELECT count(*) FROM reservations WHERE actual IS NULL"), [(0,)])
        self.assertEqual(self.rows("SELECT count(*) FROM intervals WHERE ended_at IS NULL"), [(0,)])
        self.assertEqual(self.rows("SELECT spend FROM budget"), self.rows("SELECT sum(actual) FROM reservations"))

    def test_feedback_leads_to_one_local_candidate_in_one_session(self):
        # The ledger already holds another launcher's history. A fresh objective continues it.
        tables = ("budget", "reservations", "intervals", "interval_terminations", "events")
        history = subprocess.run([sys.executable, "-B", "-c", """
import time
from codeos2 import budget
import importlib, importlib.util; journal = importlib.import_module("codeos2.journal" if importlib.util.find_spec("codeos2.journal") else "codeos2.dashboard")  # CO2-006 migration
budget.ledger(initialize=True, durable=True)
budget.reserve(1108448, "earlier-request")
budget.reconcile(1108448, 373157, "earlier-request")
now = time.time()
budget.reconcile_interval("vm-earlier:open", "vm-earlier", now - 400, None)
budget.reconcile_interval("vm-earlier:terminal", "vm-earlier", now - 400, now - 96)
journal.record("trust", source="earlier launcher", status="Earlier evidence")
"""], cwd=self.root, env=self.environment, capture_output=True, text=True)
        self.assertEqual(history.returncode, 0, history.stderr)
        earlier = {table: self.rows(f"SELECT * FROM {table}") for table in tables}
        (self.objective / "failures").write_text("FAIL: test_alpha\n")
        probe = f"(git rev-list --all; git cat-file -e {self.secret} && echo LEAK; env; ls -A ~ $TMPDIR) > $HOME/probe 2>&1; true"
        self.provider.script = [probe, edit("README.md"), None, "git revert --no-edit HEAD && " + edit(), None, edit()]
        code, output = self.finish(self.start())
        self.assertEqual(code, 0, output)
        sent = [entry["body"] for entry in self.provider.log]
        self.assertEqual(len({body["prompt_cache_key"] for body in sent}), 1, "One native session")
        first = json.dumps(sent[0]["input"])
        self.assertIn("Fixture intent.", first)
        self.assertIn("Fixture interface.", first)
        self.assertNotIn("test_alpha", first)
        self.assertIn("test_alpha", json.dumps(sent[-1]["input"]))
        self.assertEqual({body["reasoning"]["effort"] for body in sent}, {"medium"})
        # The out-of-scope change used a round without reaching the verifier.
        runs = self.checks()
        self.assertEqual([run[0] for run in runs], ["offline", "offline", "guest"])
        self.assertEqual([run[2] == "T" for run in runs], [True, True, False], "Only guest checks run the guest")
        self.assertEqual({(run[3], run[4]) for run in runs}, {("closed", "nokey")})
        (candidate,) = self.candidates()
        self.assertEqual(candidate, runs[-1][1])
        self.assertNotEqual(candidate, runs[0][1])
        self.assertEqual(self.git("rev-list", "--parents", "-n1", candidate), f"{candidate} {self.base}")
        self.assertEqual(self.git("diff", "--name-only", self.base, candidate), "codeos2/value.py")
        # A locally verified framework candidate waits for the maintainer's signature.
        self.assertFalse((self.root / "../gh").exists(), "No hosted dispatch")
        self.assertEqual(self.git("ls-remote", "origin"), self.published, "Nothing is pushed")
        self.assertEqual(self.rows("SELECT count(*) FROM events WHERE json_extract(body, '$.status') IN "
                                   "('Independently verified', 'Integrated')"), [(0,)])
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.rows("SELECT durable, expiry FROM budget"), [(1, None)])
        for table in tables[1:]:
            self.assertLessEqual(set(earlier[table]), set(self.rows(f"SELECT * FROM {table}")), f"{table} history is kept")
        self.assertEqual(self.rows("SELECT started FROM budget"), [(earlier["budget"][0][1],)], "Same authorization")
        # The candidate stays outside the code and checkout that govern it.
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD"), "work")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.assertEqual((self.root / "codeos2/value.py").read_text(), "VALUE = 2\n")
        self.assert_settled()
        probe = ssh(f"cat {self.home}/probe")
        self.assertEqual(set(probe.split()) & {self.base, self.secret, "LEAK"}, {self.base})
        self.assertNotIn(KEY, probe)
        self.assertEqual(ssh(f"grep -rl {KEY} {self.home} {self.home}-tmp"), "")
        # A finished objective does not start again.
        requests = len(self.provider.log)
        self.finish(self.start(resume=True))
        self.assertEqual((len(self.provider.log), self.candidates()), (requests, [candidate]))

    def test_interruption_keeps_session_accounting_and_allowance(self):
        self.provider.script = ["echo once >> ~/once", edit()]
        process = self.start()
        self.wait(lambda: self.provider.log)
        self.provider.delay = 3
        self.wait(lambda: len(self.provider.log) >= 2)
        time.sleep(0.3)
        os.killpg(process.pid, signal.SIGINT)
        code, _ = self.finish(process)
        self.assertNotEqual(code, 0)
        self.assert_settled()
        session = self.provider.log[0]["body"]["prompt_cache_key"]
        before = (len(self.provider.log), self.rows("SELECT count(*) FROM intervals"))
        for changed in ({"CODEOS2_BUDGET_CAP": "9000000"}, {"CODEOS2_ACTIVE_SECONDS": "2701"}):
            code, _ = self.finish(self.start(resume=True, **changed))
            self.assertNotEqual(code, 0, "Resuming must not change the allowance")
            self.assertEqual((len(self.provider.log), self.candidates()), (before[0], []))
        self.provider.delay, self.provider.script = 0, [edit()]
        code, output = self.finish(self.start(resume=True))
        self.assertEqual(code, 0, output)
        self.assertEqual({entry["body"]["prompt_cache_key"] for entry in self.provider.log}, {session})
        self.assertEqual(ssh(f"cat {self.home}/once"), "once\n", "No repeated work")
        self.assertEqual(len(self.candidates()), 1)
        self.assert_settled()

    def test_oversized_request_triggers_native_compaction(self):
        self.provider.opaque = 10_000
        self.provider.script = ["head -c 7500 /dev/urandom | base64"] * 18 + [edit()]
        code, output = self.finish(self.start())
        self.assertEqual(code, 0, output)
        self.assertTrue(any(not entry["body"].get("tools") for entry in self.provider.log), "FreeHand must compact")
        self.assertGreater(max(entry["bytes"] for entry in self.provider.log), 200_000)
        self.assertLessEqual(max(entry["bytes"] for entry in self.provider.log), 256_000 + 1_000)
        self.assertEqual(len(self.candidates()), 1)

    def test_engine_stop_is_not_a_candidate_or_a_feedback_round(self):
        self.provider.opaque = 30_000  # Too little visible text to compact.
        self.provider.script = ["true"] * 12
        code, _ = self.finish(self.start())
        self.assertNotEqual(code, 0)
        self.assertEqual((self.checks(), self.candidates()), ([], []))
        # Refused requests never reach the provider, so count the turns in FreeHand's own transcript.
        turns = ssh(f"cat {self.home}/.freehand/sessions/*/transcript.json | grep -o 'Fixture intent.' | wc -l")
        self.assertEqual(turns.strip(), "1", "A stop must not start another turn")

    def test_last_failed_round_ends_the_objective(self):
        self.contract(rounds=0)
        (self.objective / "failures").write_text("FAIL: test_alpha\nFAIL: test_alpha\n")
        self.provider.script = [edit(), None, edit()]
        for resume in (False, True):
            code, _ = self.finish(self.start(resume=resume))
            self.assertNotEqual(code, 0)
        self.assertEqual((len(self.provider.log), len(self.checks()), self.candidates()), (2, 1, []))

    def test_fresh_objective_refuses_a_guest_with_other_material(self):
        for place in (f"{self.home}/old-checks/test_x.py", f"{self.home}-tmp/test_x.py",
                      f"{self.home}/.freehand/sessions/old/transcript.json", f"{self.repo}/test_x.py"):
            with self.subTest(place=place.removeprefix(self.home)):
                ssh(f"rm -rf {self.home} {self.home}-tmp; mkdir -p $(dirname {place}); echo protected > {place}")
                code, _ = self.finish(self.start())
                self.assertNotEqual(code, 0)
                self.assertEqual(self.provider.log, [])
                self.assertEqual(ssh(f"cat {place}"), "protected\n", "Refuse it. Do not delete it")
                for name in ("session.json", "events.sqlite3"):
                    (self.root / ".codeos2" / name).unlink(missing_ok=True)


def child(port, objective, repo, resume):
    from codeos2 import relay, runner

    def provider(request, timeout):
        return urlopen(Request(f"http://127.0.0.1:{port}/", request.data), timeout=timeout)

    with (patch.object(relay, "build_opener", return_value=SimpleNamespace(open=provider)),
          patch.object(runner, "ensure_dashboard", return_value="fixture")):
        runner.start(SimpleNamespace(project=objective, vm=VM, guest_repo=repo, resume=resume, entry_point="terminal"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(sys.argv[2], sys.argv[3], sys.argv[4], "--resume" in sys.argv)
    else:
        unittest.main(verbosity=2)

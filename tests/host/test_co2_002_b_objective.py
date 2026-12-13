"""CO2-002-B reusable objective execution. Written by Claude Code, held on the host.

Each test builds a throwaway protected origin, a maintainer clone and objective directories, then drives the
mechanism only through its entry point: python3 -B -m codeos2.objective STEP DIRECTORY [ARGS]. Docker and socat
are recording stubs (checks/bin), so nothing here needs a container runtime, a guest or the network.
"""
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

STUBS = Path(__file__).resolve().with_name("bin")
CANDIDATE = os.environ.get("PYTHONPATH", "").split(os.pathsep)[0] or str(Path(__file__).resolve().parents[1])
SPEC = {"title": "Synthetic", "upgrades": [{"id": "ZED-9", "title": "Synthetic upgrade", "objectives": [
    {"id": "ZED-9-A", "title": "Dashboard-like objective"}, {"id": "ZED-9-B", "title": "Runner-like objective"}]}]}


def git(cwd, *args, **kw):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True, **kw).stdout.strip()


class Objective(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="co2-002-b-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.log = self.root / "stub.log"
        home = self.root / "home"; home.mkdir()
        self.env = {**os.environ, "HOME": str(home), "PATH": f"{STUBS}{os.pathsep}{os.environ['PATH']}",
                    "PYTHONPATH": CANDIDATE, "STUB_LOG": str(self.log), "STUB_MARKERS": "",
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.invalid",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.invalid"}
        origin = self.root / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, env=self.env)
        self.repo = self.root / "repo"
        subprocess.run(["git", "clone", "-q", str(origin), str(self.repo)], check=True, env=self.env, capture_output=True)
        git(self.repo, "checkout", "-q", "-b", "main", env=self.env)
        # The protected baseline is the framework under test: the mechanism runs from the baseline, as in production.
        for part in ("codeos2", "tests", "scripts"):
            if Path(CANDIDATE, part).is_dir():
                shutil.copytree(Path(CANDIDATE, part), self.repo / part, symlinks=True,
                                ignore=shutil.ignore_patterns("__pycache__"))
        self.write("spec/project.json", json.dumps(SPEC))
        self.write("tests/test_baseline.py", "# BASELINE-MARKER\nimport unittest\n")
        self.write("tests/guest/test_guest.py", "# GUEST-MARKER\nimport unittest\n")
        self.write(".gitignore", ".codeos2/\n")
        git(self.repo, "add", "-A", env=self.env); git(self.repo, "commit", "-qm", "baseline", env=self.env)
        git(self.repo, "push", "-q", "origin", "main", env=self.env)
        state = self.repo / ".codeos2"
        (state / "guest").mkdir(parents=True); (state / "ubuntu").mkdir()
        (state / "ubuntu/pilot-key").write_text("dummy key\n"); (state / "guest/known_hosts").write_text("dummy\n")
        (state / "guest/restricted").touch()  # scripts/setup-guest marks a provisioned, network-restricted guest
        (state / "guest/setup.lock").touch()  # scripts/setup-guest creates and holds this lock for guest operations
        self.previous = state / "previous/events.sqlite3"
        self.ledger(self.previous, spend=250000, intervals=[(10.0, 40.0)])

    def write(self, name, text, mode=None):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if mode:
            path.chmod(mode)

    def ledger(self, path, spend=0, intervals=(), open_interval=False):
        """A ledger made by the integrated budget module itself, as an earlier authorization leaves it."""
        path.parent.mkdir(parents=True, exist_ok=True)
        script = f"""
import sys
from codeos2 import budget
import importlib, importlib.util; journal = importlib.import_module("codeos2.journal" if importlib.util.find_spec("codeos2.journal") else "codeos2.dashboard")  # CO2-006 migration
journal.DATABASE = __import__("pathlib").Path({str(path)!r})
budget.ledger(initialize=True, durable=True)
for i, (start, end) in enumerate({list(intervals)!r}):
    budget.reconcile_interval(f"o{{i}}", f"i{{i}}", start, None)
    budget.reconcile_interval(f"o{{i}}:stop", f"i{{i}}", start, end)
if {open_interval!r}:
    budget.reconcile_interval("live", "live", 50.0, None)
with journal.connect() as db:
    db.execute("UPDATE budget SET spend=? WHERE id=1", ({spend},))
if not {open_interval!r}:
    journal.record("direction", authorization="closed", source="Owner")
"""
        subprocess.run([sys.executable, "-B", "-c", script], check=True, env=self.env, cwd=self.repo,
                       capture_output=True, text=True)

    def objective(self, name, objective, scope, checks, guest=None, usd=1, seconds=600):
        directory = self.repo / ".codeos2" / name
        (directory / "checks").mkdir(parents=True)
        contract = {"mode": "framework", "objective": objective, "intent": f"Synthetic {name}.",
                    "interface": "Synthetic.", "checks": ["synthetic"], "scope": scope, "rounds": 1,
                    "authorization": {"limit_usd": usd, "limit_seconds": seconds, "model": "gpt-6.2-sol",
                                      "previous": "previous/events.sqlite3"}}
        if guest is not None:
            contract["guest_checks"] = guest if isinstance(guest, dict) else {"omit": True, "justification": "Dashboard files only."}
        (directory / "contract.json").write_text(json.dumps(contract))
        for file, text in checks.items():
            (directory / "checks" / file).write_text(text)
        return directory

    def step(self, *args, markers=(), exit_code=0):
        self.env["STUB_MARKERS"], self.env["STUB_EXIT"] = ",".join(markers), str(exit_code)
        return subprocess.run([sys.executable, "-B", "-m", "codeos2.objective", *map(str, args)], cwd=self.repo,
                              env=self.env, capture_output=True, text=True, timeout=120)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def events(self, directory):
        with sqlite3.connect(directory / "checkout/.codeos2/events.sqlite3") as db:
            return [json.loads(body) for layer, body in db.execute("SELECT layer, body FROM events ORDER BY id")
                    if layer == "direction" and "authorization" in json.loads(body)]

    def opened(self, directory):
        result = self.step("pin", directory)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.step("open", directory)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return directory / "checkout"

    def candidate(self, checkout, changes, message="candidate"):
        """A candidate commit on the objective's baseline, made in the maintainer clone."""
        work = self.root / ("work-" + message)
        git(self.repo, "worktree", "add", "-q", "--detach", str(work), git(checkout, "rev-parse", "HEAD"), env=self.env)
        for name, value in changes.items():
            path = work / name
            if value is None:
                git(work, "rm", "-q", name, env=self.env)
                continue
            text, mode = value if isinstance(value, tuple) else (value, None)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            if mode:
                path.chmod(mode)
        git(work, "add", "-A", "--force", env=self.env); git(work, "commit", "-qm", message, env=self.env)
        return git(work, "rev-parse", "HEAD")

    def changed(self, name, marker="# changed"):
        """A real baseline file with one appended line."""
        return (self.repo / name).read_text() + marker + "\n"

    def evidence(self, directory, candidate):
        place = directory / "evidence" / candidate
        return " ".join(p.read_text(errors="replace") for p in place.rglob("*") if p.is_file()) if place.exists() else ""

    def test_identity_limits_and_history_come_from_protected_sources(self):
        directory = self.objective("zed-9-a", "ZED-9-A", ["codeos2/dashboard.py", "tests/"],
                                   {"test_a.py": "import unittest\n"}, guest=False, usd=1.5, seconds=600)
        checkout = self.opened(directory)
        self.assertEqual(git(checkout, "rev-parse", "HEAD"), git(self.repo, "rev-parse", "origin/main"))
        self.assertEqual(git(checkout, "rev-parse", "--abbrev-ref", "HEAD"), "codeos2/zed-9-a-freehand")
        (opened,) = self.events(directory)
        self.assertEqual({k: opened.get(k) for k in ("authorization", "source", "upgrade", "objective", "title",
                                                      "limit_usd", "limit_seconds")},
                         {"authorization": "open", "source": "Owner", "upgrade": "ZED-9", "objective": "ZED-9-A",
                          "title": "Dashboard-like objective", "limit_usd": 1.5, "limit_seconds": 600})
        self.assertEqual(opened["baseline"], git(self.repo, "rev-parse", "origin/main"))
        self.assertEqual(opened["pins"], hashlib.sha256((directory / "pins.txt").read_bytes()).hexdigest())
        self.assertEqual(opened["previous"]["spent_usd"], 0.25)
        self.assertAlmostEqual(opened["previous"]["active_seconds"], 30.0, places=3)
        self.assertEqual((checkout / ".codeos2/live-approved-base").read_text().strip(), git(checkout, "rev-parse", "HEAD"))
        self.assertEqual((checkout / ".codeos2/guest").resolve(), (self.repo / ".codeos2/guest").resolve())
        self.assertNotEqual(self.step("open", directory).returncode, 0, "A ledger is never reset")
        self.assertEqual(len(self.events(directory)), 1)
        result = self.step("close", directory)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        closed = self.events(directory)[-1]
        self.assertEqual(closed["authorization"], "closed")
        self.assertEqual({k: closed.get(k) for k in opened if k != "authorization"},
                         {k: opened[k] for k in opened if k != "authorization"})
        self.assertEqual(stat.S_IMODE((checkout / ".codeos2/events.sqlite3").stat().st_mode), 0o400)

    def test_unregistered_objectives_unpinned_checks_and_open_work_are_refused(self):
        unknown = self.objective("unknown", "ZED-9-Z", ["tests/"], {"test_u.py": "import unittest\n"}, guest=False)
        self.step("pin", unknown)
        self.assertNotEqual(self.step("open", unknown).returncode, 0, "Not in the protected specification")
        self.assertFalse((unknown / "checkout").exists())
        changed = self.objective("changed", "ZED-9-A", ["tests/"], {"test_c.py": "import unittest\n"}, guest=False)
        self.step("pin", changed)
        (changed / "checks/test_c.py").write_text("import unittest  # edited after pinning\n")
        self.assertNotEqual(self.step("open", changed).returncode, 0, "A pinned check changed")
        self.assertFalse((changed / "checkout/.codeos2/events.sqlite3").exists())
        added = self.objective("added", "ZED-9-A", ["tests/"], {"test_d.py": "import unittest\n"}, guest=False)
        self.step("pin", added)
        (added / "checks/test_extra.py").write_text("import unittest\n")
        self.assertNotEqual(self.step("open", added).returncode, 0, "An unpinned check appeared")
        self.ledger(self.previous.with_name("busy.sqlite3"), open_interval=True)
        busy = self.objective("busy", "ZED-9-A", ["tests/"], {"test_b.py": "import unittest\n"}, guest=False)
        contract = json.loads((busy / "contract.json").read_text())
        contract["authorization"]["previous"] = "previous/busy.sqlite3"
        (busy / "contract.json").write_text(json.dumps(contract))
        self.step("pin", busy)
        self.assertNotEqual(self.step("open", busy).returncode, 0, "The previous authorization is still active")
        self.assertFalse((busy / "checkout/.codeos2/events.sqlite3").exists())
        live = self.objective("live", "ZED-9-A", ["tests/"], {"test_l.py": "import unittest\n"}, guest=False)
        checkout = self.opened(live)
        self.ledger_interval(checkout / ".codeos2/events.sqlite3")
        self.assertNotEqual(self.step("close", live).returncode, 0, "Close waits for open intervals")
        self.assertEqual([e["authorization"] for e in self.events(live)], ["open"])

    def ledger_interval(self, path):
        script = f"""
from codeos2 import budget
import importlib, importlib.util; journal = importlib.import_module("codeos2.journal" if importlib.util.find_spec("codeos2.journal") else "codeos2.dashboard")  # CO2-006 migration
journal.DATABASE = __import__("pathlib").Path({str(path)!r})
budget.reconcile_interval("live", "live", 50.0, None)
"""
        subprocess.run([sys.executable, "-B", "-c", script], check=True, env=self.env, cwd=self.repo, capture_output=True)

    def test_permitted_changes_come_from_the_contract_scope(self):
        directory = self.objective("zed-9-a", "ZED-9-A", ["codeos2/dashboard.py", "tests/"],
                                   {"test_a.py": "import unittest\n"}, guest=False)
        checkout = self.opened(directory)
        refused = {
            "outside scope": {"codeos2/runner.py": self.changed("codeos2/runner.py")},
            "existing test modified": {"tests/test_baseline.py": "import unittest\n"},
            "existing test deleted": {"tests/test_baseline.py": None},
            "new executable file": {"tests/test_tool.py": ("import unittest\n", 0o755)},
            "objective directory": {".codeos2/zed-9-a/checks/test_a.py": "import unittest\n"},
        }
        for reason, changes in refused.items():
            with self.subTest(reason):
                self.log.unlink(missing_ok=True)
                candidate = self.candidate(checkout, changes, reason.replace(" ", "-"))
                result = self.step("verify", directory, "offline", candidate)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Change not allowed", result.stdout)
                self.assertEqual([c for c in self.calls() if c["tool"] == "docker"], [], "No suite runs")
        allowed = self.candidate(checkout, {"codeos2/dashboard.py": self.changed("codeos2/dashboard.py"), "tests/test_new.py": "import unittest\n"},
                                 "allowed")
        self.log.unlink(missing_ok=True)
        self.assertEqual(self.step("verify", directory, "offline", allowed).returncode, 0)
        self.assertTrue(any(c["tool"] == "docker" for c in self.calls()))

    def test_verification_definitions_come_from_the_baseline_and_the_pinned_checks(self):
        directory = self.objective("zed-9-a", "ZED-9-A", ["codeos2/dashboard.py", "tests/"],
                                   {"test_a.py": "# OBJECTIVE-MARKER\nimport unittest\n"}, guest=False)
        checkout = self.opened(directory)
        candidate = self.candidate(checkout, {"codeos2/dashboard.py": self.changed("codeos2/dashboard.py"),
                                              "tests/test_own.py": "# CANDIDATE-MARKER\nimport unittest\n"})
        markers = ("BASELINE-MARKER", "OBJECTIVE-MARKER", "CANDIDATE-MARKER")
        result = self.step("verify", directory, "offline", candidate, markers=markers)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        seen = set().union(*(set(c["found"]) for c in self.calls() if c["tool"] == "docker"))
        self.assertEqual(seen, set(markers), "Baseline tests, objective checks and candidate tests all run")
        self.assertTrue((directory / "evidence" / candidate).is_dir(), "Logs stay on the host")
        self.log.unlink()
        result = self.step("verify", directory, "offline", candidate, exit_code=1)
        self.assertNotEqual(result.returncode, 0, "A failing suite fails verification")
        (directory / "checks/test_a.py").write_text("# OBJECTIVE-MARKER\nimport unittest  # edited\n")
        self.log.unlink()
        self.assertNotEqual(self.step("verify", directory, "offline", candidate).returncode, 0, "Pins guard the checks")
        self.assertEqual([c for c in self.calls() if c["tool"] == "docker"], [])

    def test_materially_different_objectives_need_no_executable_difference(self):
        dashboard = self.objective("zed-9-a", "ZED-9-A", ["codeos2/dashboard.py", "tests/"],
                                   {"test_a.py": "import unittest\n"}, guest=False, usd=1, seconds=600)
        runner = self.objective("zed-9-b", "ZED-9-B", ["codeos2/runner.py", "tests/"],
                                {"test_b.py": "import unittest\n", "test_b2.py": "import unittest\n"}, usd=2, seconds=900)
        for directory in (dashboard, runner):
            self.assertEqual(sorted(p.name for p in directory.iterdir()), ["checks", "contract.json"])
        a, b = self.opened(dashboard), self.opened(runner)
        self.assertEqual([(e["objective"], e["title"], e["limit_usd"], e["limit_seconds"]) for e in
                          (self.events(dashboard)[0], self.events(runner)[0])],
                         [("ZED-9-A", "Dashboard-like objective", 1, 600), ("ZED-9-B", "Runner-like objective", 2, 900)])
        first = self.candidate(a, {"codeos2/dashboard.py": self.changed("codeos2/dashboard.py")}, "dashboard")
        second = self.candidate(b, {"codeos2/runner.py": self.changed("codeos2/runner.py")}, "runner")
        self.assertIn("Change not allowed", self.step("verify", dashboard, "offline", second).stdout)
        self.assertIn("Change not allowed", self.step("verify", runner, "offline", first).stdout)
        for directory, candidate in ((dashboard, first), (runner, second)):
            self.assertEqual(self.step("verify", directory, "offline", candidate).returncode, 0)
        self.log.unlink()
        result = self.step("verify", dashboard, "guest", first, markers=("GUEST-MARKER",))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), [], "Guest checks the owner ruled out do not run")
        self.assertIn("Guest checks not applicable", self.evidence(dashboard, first))
        self.assertIn("Dashboard files only.", self.evidence(dashboard, first))
        # Guest checks for the runner-like objective need the real guest, kept awake and charged; a sandbox has none.
        # Without an identifiable guest the step fails closed: no suite, no forward. The real-guest demonstration
        # exercises the path where they run.
        result = self.step("verify", runner, "guest", second, markers=("GUEST-MARKER",))
        self.assertNotEqual(result.returncode, 0, "Guest checks cannot be skipped when the guest is unavailable")
        self.assertEqual(self.calls(), [], "Nothing runs without an established guest")


    def test_an_active_objective_keeps_its_baseline_pins_and_guest_checks(self):
        directory = self.objective("zed-9-a", "ZED-9-A", ["codeos2/dashboard.py", "tests/"],
                                   {"test_a.py": "import unittest\n"}, guest=False)
        checkout = self.opened(directory)
        candidate = self.candidate(checkout, {"codeos2/dashboard.py": self.changed("codeos2/dashboard.py")})
        pins = (directory / "pins.txt").read_bytes()
        (directory / "checks/test_a.py").write_text("import unittest  # weakened while active\n")
        self.assertNotEqual(self.step("pin", directory).returncode, 0, "No repinning while the authorization is open")
        self.assertEqual((directory / "pins.txt").read_bytes(), pins)
        self.assertNotEqual(self.step("verify", directory, "offline", candidate).returncode, 0)
        (directory / "checks/test_a.py").write_text("import unittest\n")
        self.assertEqual(self.step("verify", directory, "offline", candidate).returncode, 0)
        self.write("codeos2/runner.py", self.changed("codeos2/runner.py", "# later main"))
        git(self.repo, "commit", "-qam", "later main", env=self.env); git(self.repo, "push", "-q", "origin", "main", env=self.env)
        git(checkout, "reset", "-q", "--hard", git(self.repo, "rev-parse", "HEAD"), env=self.env)
        self.log.unlink(missing_ok=True)
        self.assertNotEqual(self.step("verify", directory, "offline", candidate).returncode, 0,
                            "Verification stays bound to the baseline recorded at opening")
        self.assertEqual([c for c in self.calls() if c["tool"] == "docker"], [])
        invalid = {"directory scope": (["codeos2/", "tests/"], {"omit": True, "justification": "Broad."}),
                   "no justification": (["codeos2/dashboard.py", "tests/"], {"omit": True, "justification": " "})}
        for reason, (scope, guest) in invalid.items():
            with self.subTest(reason):
                other = self.objective("omit-" + reason.replace(" ", "-"), "ZED-9-A", scope,
                                       {"test_o.py": "import unittest\n"}, guest=guest)
                self.step("pin", other)
                self.assertNotEqual(self.step("open", other).returncode, 0, "Guest checks are omitted only when justified")
                self.assertFalse((other / "checkout/.codeos2/events.sqlite3").exists())

    def test_changes_to_the_trusted_mechanism_during_an_authorization_are_refused(self):
        directory = self.objective("zed-9-a", "ZED-9-A", ["codeos2/dashboard.py", "tests/"],
                                   {"test_a.py": "import unittest\n"}, guest=False)
        checkout = self.opened(directory)
        candidate = self.candidate(checkout, {"codeos2/dashboard.py": self.changed("codeos2/dashboard.py")})
        self.assertEqual(self.step("verify", directory, "offline", candidate).returncode, 0)
        for name in ("codeos2/runner.py", "codeos2/accept.py", "codeos2/objective/__init__.py", "codeos2/added.py"):
            with self.subTest(name):
                path = self.repo / name  # the maintainer checkout's codeos2/, which python -m codeos2.objective runs
                original = path.read_bytes() if path.exists() else None
                path.write_bytes((original or b"") + b"# changed during the authorization\n")
                self.log.unlink(missing_ok=True)
                result = self.step("verify", directory, "offline", candidate)
                self.assertNotEqual(result.returncode, 0, "The verifier identity is bound to the authorization")
                self.assertEqual([c for c in self.calls() if c["tool"] == "docker"], [], "No suite runs")
                self.assertNotEqual(self.step("close", directory).returncode, 0, "Every step fails closed")
                path.write_bytes(original) if original is not None else path.unlink()
        self.assertEqual(self.step("verify", directory, "offline", candidate).returncode, 0, "Restored identity verifies")

if __name__ == "__main__":
    unittest.main()

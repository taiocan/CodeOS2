"""Two distinct authorizations through the same maintainer commands."""
import json
import os
from contextlib import contextmanager, nullcontext
from pathlib import Path
import shutil
import sqlite3
from stat import S_IMODE
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import codeos2
from codeos2.objective import Objective
from codeos2.objective.guest import ssh
from codeos2.objective.verify import Sandbox, offline, verify


class ObjectiveTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "main"
        self.root.mkdir()
        self.env = {**os.environ, **{f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER")
                                     for key, value in (("NAME", "Owner"), ("EMAIL", "owner@example.test"))}}
        self.git("init", "-qb", "main")
        self.git("init", "-q", "--bare", str(self.home / "origin"))
        self.git("remote", "add", "origin", str(self.home / "origin"))
        (self.root / "tests").mkdir()
        (self.root / "tests/test_baseline.py").touch()
        (self.root / "tests/guest").mkdir()
        (self.root / "tests/guest/test_guest.py").touch()
        (self.root / ".gitignore").write_text(".codeos2/\n")
        (self.root / "spec").mkdir()
        (self.root / "spec/project.json").write_text(json.dumps({"upgrades": [
            {"id": "UP", "objectives": [{"id": "A", "title": "Offline"}, {"id": "B", "title": "Guest"}]}]}))
        (self.root / "value.py").write_text("value = 1\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Protected main")
        self.git("push", "-q", "origin", "main")
        # The protected baseline need not already contain the maintainer CLI.
        source = Path(codeos2.__file__).resolve().parent
        shutil.copytree(source, self.root / "codeos2", ignore=shutil.ignore_patterns("__pycache__"))
        state = self.root / ".codeos2"
        state.mkdir()
        with sqlite3.connect(state / "previous.sqlite3") as db:
            db.executescript("CREATE TABLE budget (id, started, spend); INSERT INTO budget VALUES (1, 50, 20);"
                             "CREATE TABLE intervals (started_at, ended_at); INSERT INTO intervals VALUES (51, 60);"
                             "CREATE TABLE events (id INTEGER PRIMARY KEY, layer, body);")
            db.execute("INSERT INTO events VALUES (NULL, 'direction', ?)", (json.dumps({"authorization": "closed"}),))

    def git(self, *args, data=None):
        return subprocess.run(["git", *args], cwd=self.root, env=self.env, input=data,
                              capture_output=True, text=True, check=True).stdout.strip()

    def cli(self, step, path, *args, success=True):
        result = subprocess.run([sys.executable, "-B", "-m", "codeos2.objective", step, str(path), *args],
                                cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, int(not success), result.stdout + result.stderr)
        return result.stdout + result.stderr

    def prepare(self, name, objective, scope, limits, omit=None):
        path = self.root / name if name.startswith(".codeos2/") else self.home / name
        path.mkdir()
        (path / "checks").mkdir()
        (path / "checks" / ("test_owner.py" if omit else "owner.mjs")).touch()
        contract = {"mode": "framework", "objective": objective, "intent": name, "interface": "fixture",
                    "checks": ["independent"], "scope": scope, "rounds": 1,
                    "authorization": dict(zip(("limit_usd", "limit_seconds", "model", "previous"),
                                              (*limits, "gpt-5.4-mini-2026-03-17", "previous.sqlite3")))}
        if omit is not None:
            contract["guest_checks"] = omit
        (path / "contract.json").write_text(json.dumps(contract))
        self.cli("pin", path)
        return path

    def candidate(self, base, path, mode="100644"):
        env = {**self.env, "GIT_INDEX_FILE": str(self.home / "index")}
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.root, env=env, text=True).strip()
        git("read-tree", base)
        blob = self.git("hash-object", "-w", "--stdin", data="# changed\n")
        git("update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}")
        return self.git("commit-tree", git("write-tree"), "-p", base, "-m", "Fixture candidate")

    def test_two_objectives(self):
        omit = {"omit": True, "justification": "Test-only additions"}
        paths = [self.prepare(".codeos2/owner objective", "A", ["tests/"], (1.25, 90), omit),
                 self.prepare("guest", "B", ["value.py"], (4, 400))]
        for path in paths:
            with self.subTest(path=path):
                self.cli("open", path)
                objective = Objective(self.root, path).load()
                self.assertEqual(objective.authorization["previous"],
                                 {"started": 50, "spent_usd": 0.00002, "active_seconds": 9})
                self.assertEqual(objective.base, self.git("rev-parse", "main"))
                self.assertEqual(objective.runner_environment()["CODEOS2_BUDGET_CAP"], str(objective.cap))
                allowed = "tests/test_added.py" if objective.omission else "value.py"
                candidate = self.candidate(objective.base, allowed)
                calls = []
                def sandbox_run(box, runtime, mounts, workdir, env, command, log, *, user=None):
                    calls.append((runtime, mounts, env, command))
                    return True
                box_root = self.home / f"box-{objective.model}-{objective.seconds}"
                box_root.mkdir()
                with patch.object(Sandbox, "run", sandbox_run), patch.dict(os.environ, {
                        "CODEOS2_NODE_IMAGE": "node@sha256:" + "a" * 64}):
                    offline(objective, candidate, Sandbox(box_root, 10), self.home)
                self.assertTrue(any("/candidate/tests" in cmd for _, _, _, cmd in calls))
                self.assertTrue(any("/baseline/tests" in cmd for _, _, _, cmd in calls))
                self.assertEqual(calls[-1][3][-1], "/checks" if objective.omission else "/checks/owner.mjs")
                if objective.omission:
                    # No machine or SSH files exist; omission cannot touch them.
                    self.assertIn("Guest checks not applicable", self.cli("verify", path, "guest", candidate))
                    self.assertIn(omit["justification"], (path / "evidence" / candidate / "guest.log").read_text())
                else:
                    self.assertEqual(calls[-1][0], "node@sha256:"
                                     "a9d1a8d55c021ed343f07bf360b214da01a663c00e1ea1ab925e64b296611a31")
                    self.assertEqual(calls[-1][2]["MODULE"], "/candidate/codeos2/dashboard.mjs")
                    events = []

                    @contextmanager
                    def awake():
                        events.append("resume")
                        yield 30
                        events.append("suspend")

                    with patch.object(Sandbox, "run", sandbox_run), patch(
                            "codeos2.objective.verify.forwarded", return_value=nullcontext([])):
                        self.assertIsNone(verify(objective, "guest", candidate, 60, awake=awake))
                    self.assertEqual(events, ["resume", "suspend"])
                    self.assertEqual(calls[-1][3][-1], "/baseline/tests/guest")
                    self.assertEqual(calls[-1][2]["PYTHONPATH"], "/candidate")
                denied = self.candidate(objective.base, "tests/test_baseline.py")
                self.assertIn("Change not allowed: M tests/test_baseline.py",
                              self.cli("verify", path, "offline", denied, success=False))
                executable = self.candidate(objective.base, allowed, "100755")
                self.assertIn("Change not allowed:", self.cli("verify", path, "offline", executable, success=False))
                self.cli("pin", path, success=False)
                extra = path / "checks/extra.txt"
                extra.touch()
                for step, args in (("verify", ("offline", candidate)), ("run", ()), ("boot", ())):
                    self.assertIn("Pinned objective inputs changed", self.cli(step, path, *args, success=False))
                extra.unlink()
                self.cli("close", path)
                closed = Objective(self.root, path).load(active=False).authorization
                self.assertEqual(closed, {**objective.authorization, "authorization": "closed"})
                self.assertEqual(objective.db.stat().st_mode & 0o777, 0o400)

    def test_verify_feedback_keeps_relay_key_out_of_helpers(self):
        path = self.prepare("hardening", "B", ["value.py"], (1, 60))
        # Use modes that differ from a plain content copy under the usual umask.
        check_modes = {"helpers/run": 0o751, "owner.mjs": 0o444}
        (path / "checks/helpers").mkdir()
        for name, mode in check_modes.items():
            check = path / "checks" / name
            check.touch()
            check.chmod(mode)
        self.cli("pin", path)
        self.cli("open", path)
        objective = Objective(self.root, path)
        candidate = self.candidate(self.git("rev-parse", "main"), "value.py")
        objective.key.parent.mkdir()
        objective.key.write_text("test key")
        objective.guest.mkdir()
        (objective.guest / "known_hosts").touch()

        real_popen, real_run = subprocess.Popen, subprocess.run
        containers, removed, helpers = [], [], set()

        def check_env(kwargs):
            # Missing env would inherit the runner's key.
            self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
            self.assertEqual(kwargs["env"]["OBJECTIVE_TEST_MARKER"], "preserved")
            self.assertEqual(os.environ["OPENAI_API_KEY"], "relay-fixture")

        def popen(args, **kwargs):
            check_env(kwargs)
            helpers.add(args[0])
            if args[0] == "socat":
                Path(args[1].split(":", 1)[1].split(",", 1)[0]).touch()
                return Mock(poll=Mock(return_value=0))
            return real_popen(args, **kwargs)

        def run(args, **kwargs):
            if args[0] != "docker":
                return real_run(args, **kwargs)
            check_env(kwargs)
            if args[1] == "run":
                self.assertFalse(any("OPENAI_API_KEY" in arg for arg in args))
                cid = f"fixture-{len(containers)}"
                Path(args[args.index("--cidfile") + 1]).write_text(cid)
                containers.append(args)
                for arg in args:
                    if arg.endswith(":/checks:ro"):
                        mounted = Path(arg.removesuffix(":/checks:ro"))
                        for name, mode in check_modes.items():
                            self.assertEqual(S_IMODE((mounted / name).stat().st_mode), mode)
                    if arg.endswith(":/ssh:ro"):
                        mounted = Path(arg.removesuffix(":/ssh:ro"))
                        self.assertEqual(S_IMODE((mounted / "key").stat().st_mode), 0o400)
            else:
                self.assertEqual(args[1:3], ["rm", "-f"])
                removed.append(args[-1])
            return subprocess.CompletedProcess(args, 0)

        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "relay-fixture", "OBJECTIVE_TEST_MARKER": "preserved"}),
            patch.object(subprocess, "Popen", side_effect=popen),
            patch.object(subprocess, "run", side_effect=run),
            patch("codeos2.objective.verify.os.getuid", return_value=1234),
            patch("codeos2.objective.verify.os.getgid", return_value=2345),
        ):
            self.assertIsNone(objective.verify_feedback("offline", candidate, 30))
            self.assertEqual(len(containers), 3)  # Candidate and baseline Python, owner Node.
            self.assertTrue(any(any(arg.endswith(":/checks:ro") for arg in cmd) for cmd in containers))
            self.assertIsNone(objective.verify_feedback("guest", candidate, 30))
            self.assertEqual(objective.runner_environment()["OPENAI_API_KEY"], "relay-fixture")
            self.assertEqual(os.environ["OPENAI_API_KEY"], "relay-fixture")

        self.assertEqual(helpers, {"git", "socat"})
        self.assertEqual([cmd[cmd.index("--user") + 1] for cmd in containers],
                         ["65534:65534"] * 3 + ["1234:2345"])
        self.assertEqual(removed, [f"fixture-{i}" for i in range(4)])

    def test_objective_ssh_helper_does_not_inherit_relay_key(self):
        objective = Objective(self.root, self.home / "owner")
        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "relay-fixture", "OBJECTIVE_TEST_MARKER": "preserved"}),
            patch("codeos2.objective.guest.remaining_time", return_value=30),
            patch("codeos2.objective.guest.subprocess.run") as run,
        ):
            ssh(objective, "true")
            self.assertNotIn("OPENAI_API_KEY", run.call_args.kwargs["env"])
            self.assertEqual(run.call_args.kwargs["env"]["OBJECTIVE_TEST_MARKER"], "preserved")
            self.assertEqual(os.environ["OPENAI_API_KEY"], "relay-fixture")

    def test_authorization_pins_the_installed_package(self):
        installed = self.home / "installed"
        installed.mkdir()
        package = (self.root / "codeos2").rename(installed / "codeos2")
        self.env["PYTHONPATH"] = str(installed)
        path = self.prepare("owner", "A", ["tests/"], (1, 60),
                            {"omit": True, "justification": "Test-only additions"})
        pins = (path / "pins.txt").read_text().splitlines()
        for file in package.rglob("*"):
            if file.is_file():
                blob = self.git("hash-object", "--no-filters", "--", str(file))
                self.assertIn(f"{blob} {file.relative_to(installed)}", pins)

        added = package / "objective/added.py"
        added.touch()
        self.assertIn("Pinned objective inputs changed", self.cli("open", path, success=False))
        self.assertFalse((path / "checkout").exists())
        added.unlink()
        self.cli("open", path)
        candidate = self.candidate(self.git("rev-parse", "main"), "tests/test_new.py")

        for name, change in (("runner.py", "modify"), ("accept.py", "modify"),
                             ("objective/__init__.py", "modify"), ("dashboard.mjs", "remove"),
                             ("objective/added.py", "add")):
            with self.subTest(file=name, change=change):
                file = package / name
                original = file.read_bytes() if file.exists() else None
                if change == "remove":
                    file.unlink()
                else:
                    file.write_bytes((original or b"") + b"\n# drift\n")
                try:
                    for step, args in (("verify", ("guest", candidate)), ("close", ())):
                        self.assertIn("Pinned objective inputs changed", self.cli(step, path, *args, success=False))
                    self.assertFalse((path / "evidence").exists())
                finally:
                    if original is None:
                        file.unlink()
                    else:
                        file.write_bytes(original)

        self.assertIn("Guest checks not applicable", self.cli("verify", path, "guest", candidate))
        self.cli("close", path)

    def test_scope_cannot_authorize_runtime_or_owner_paths(self):
        owner = "owner-inputs"
        runtime_path = ".codeos2/injected.py"
        owner_path = f"{owner}/checks/test_injected.py"
        path = self.prepare(owner, "A", [".codeos2/", f"{owner}/"], (1, 60))
        # Move the objective inside the repo but outside .codeos2; location is
        # not authority, yet its files must be off-limits to the candidate.
        path = path.rename(self.root / owner)
        self.cli("pin", path)
        self.cli("open", path)
        base = self.git("rev-parse", "main")
        for name in (runtime_path, owner_path):
            with self.subTest(name=name):
                candidate = self.candidate(base, name)
                self.assertIn(f"Change not allowed: A {name}",
                              self.cli("verify", path, "offline", candidate, success=False))
                self.assertEqual([p.name for p in (path / "evidence" / candidate).iterdir()], ["offline.log"])

    def test_invalid_omission_and_unsettled_previous(self):
        path = self.prepare("invalid", "A", ["spec"], (1, 60), {"omit": True, "justification": "No"})
        self.assertIn("cannot name a directory", self.cli("open", path, success=False))
        path = self.prepare("unsettled", "B", ["value.py"], (1, 60))
        with sqlite3.connect(self.root / ".codeos2/previous.sqlite3") as db:
            db.execute("INSERT INTO intervals VALUES (60, NULL)")
        self.assertIn("open interval or reservation", self.cli("open", path, success=False))
        self.assertFalse((path / "checkout").exists())

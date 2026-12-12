"""Maintainer-owned inputs and authorization for a framework objective."""
from contextlib import closing, contextmanager
from decimal import Decimal
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import NamedTemporaryFile

from .. import __file__ as package_file
from ..accept import call, require, sha
from ..budget import _active_seconds, ledger
from ..dashboard import record
from ..relay import MODELS

VM = "codeos2-pilot"
TRUSTED_PACKAGE = Path(package_file).parent.resolve()


def helper_environment(env=None):
    """Keep the relay credential out of child processes without changing the runner."""
    return {key: value for key, value in (os.environ if env is None else env).items()
            if key != "OPENAI_API_KEY"}


@contextmanager
def exclusive(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def directory(path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def journal(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


def authorization_event(db):
    for raw, in db.execute("SELECT body FROM events WHERE layer='direction' ORDER BY id DESC"):
        event = json.loads(raw)
        if "authorization" in event:
            return event
    return {}


def last_authorization(path):
    with journal(path) as db:
        return authorization_event(db)


def settled(db):
    tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table, field in (("intervals", "ended_at"), ("reservations", "actual")):
        require(table not in tables or not db.execute(
            f"SELECT 1 FROM {table} WHERE {field} IS NULL LIMIT 1").fetchone(),
            "Authorization has an open interval or reservation")
    return tables


def previous_totals(path):
    require(path.is_file(), "Previous authorization ledger is missing")
    with journal(path) as db:
        db.execute("BEGIN")
        tables = settled(db)
        require("events" in tables and authorization_event(db).get("authorization") == "closed",
                "Previous authorization is not closed")
        row = db.execute("SELECT started, spend FROM budget WHERE id=1").fetchone()
        require(row is not None, "Previous authorization budget is missing")
        started, spend = row
        return {"started": started, "spent_usd": spend / 1_000_000,
                "active_seconds": _active_seconds(db) if "intervals" in tables else None}


def regular(path):
    require(path.is_file() and not path.is_symlink(), f"Expected a regular file: {path}")
    return path


def package_files(directory):
    for path in sorted(directory.iterdir()):
        if not path.is_symlink() and path.is_dir():
            yield from package_files(path)
        else:
            yield regular(path)


class Objective:
    def __init__(self, root, path):
        self.root, self.path = Path(root).resolve(), Path(path).resolve()
        self.identity = hashlib.sha256(os.fsencode(self.path)).hexdigest()
        self.guest_repo = f"/home/pilot/{self.path.name}"
        self.checkout = self.path / "checkout"
        self.state = self.checkout / ".codeos2"
        self.db = self.state / "events.sqlite3"
        self.input = self.path / "contract.json"
        self.checks = self.path / "checks"
        self.pins = self.path / "pins.txt"
        self.guest = self.root / ".codeos2/guest"
        self.key = self.root / ".codeos2/ubuntu/pilot-key"

    def git(self, *args, checkout=False):
        return call("git", "-C", str(self.checkout if checkout else self.root), *args, env=helper_environment())

    def inputs(self):
        require(self.checks.is_dir() and not self.checks.is_symlink(), "Expected a checks directory")
        return [regular(self.input), *(regular(file) for file in sorted(self.checks.rglob("*"))
                                       if file.is_symlink() or not file.is_dir())]

    def pin_bytes(self):
        lines = []
        for root, paths in ((self.root, self.inputs()), (TRUSTED_PACKAGE.parent, package_files(TRUSTED_PACKAGE))):
            for path in paths:
                name = os.path.relpath(path, root)
                if "\n" in name or "\r" in name:
                    name = json.dumps(name)
                blob = self.git("hash-object", "--no-filters", "--", str(path))
                lines.append(os.fsencode(f"{blob} {name}\n"))
        return b"".join(lines)

    def pin(self):
        require(not self.db.exists() or last_authorization(self.db).get("authorization") == "closed",
                "Cannot repin an open authorization")
        data = self.pin_bytes()
        with NamedTemporaryFile(dir=self.path, delete=False) as temporary:
            target = Path(temporary.name)
            try:
                temporary.write(data)
                temporary.close()
                target.replace(self.pins)
            finally:
                target.unlink(missing_ok=True)

    def load(self, *, opened=True, active=True):
        pins = regular(self.pins).read_bytes()
        require(pins == self.pin_bytes(), "Pinned objective inputs changed")
        self.digest = hashlib.sha256(pins).hexdigest()
        if opened:
            self.authorization = last_authorization(self.db)
            require(self.authorization.get("pins") == self.digest, "Pins differ from the opened authorization")
            require(not active or self.authorization.get("authorization") == "open", "Authorization is not open")
            self.base = sha(self.authorization["baseline"])
            require(self.git("rev-parse", "HEAD", checkout=True) == self.base,
                    "Checkout HEAD is not the opened baseline")
        self.contract = json.loads(self.input.read_text())
        self.validate_contract()
        if opened:
            self.validate_omission()
        return self

    def validate_contract(self):
        c = self.contract
        text = lambda value: isinstance(value, str) and bool(value.strip())
        require(isinstance(c, dict) and c.get("mode") == "framework" and "verifier" not in c
                and all(text(c.get(key)) for key in ("intent", "interface", "objective"))
                and isinstance(c.get("checks"), list) and c["checks"] and all(map(text, c["checks"]))
                and type(c.get("rounds")) is int and c["rounds"] >= 0, "Invalid framework contract")
        scopes = c.get("scope")
        require(isinstance(scopes, list) and scopes and all(
            text(s) and not {"", ".", ".."}.intersection(s.removesuffix("/").split("/")) and "\0" not in s
            for s in scopes), "Invalid framework scope")
        self.omission = c.get("guest_checks") if "guest_checks" in c else None
        if "guest_checks" in c:
            require(isinstance(self.omission, dict) and self.omission.get("omit") is True
                    and text(self.omission.get("justification"))
                    and all(not s.endswith("/") or s == "tests/" for s in scopes),
                    "Guest check omission needs a justification and only explicit files or tests/")
        a = c.get("authorization")
        require(isinstance(a, dict) and type(a.get("limit_usd")) in (int, float)
                and type(a.get("limit_seconds")) is int and 1 <= a["limit_seconds"] <= 7200
                and text(a.get("model")) and a["model"] in MODELS and text(a.get("previous")),
                "Invalid objective authorization")
        usd = Decimal(str(a["limit_usd"]))
        require(usd.is_finite() and 0 < usd <= 25, "Invalid dollar allowance")
        micros = usd * 1_000_000
        require(micros == int(micros), "Dollar allowance must be a whole number of microdollars")
        self.cap, self.seconds = int(micros), a["limit_seconds"]
        self.model = a["model"]
        state = (self.root / ".codeos2").resolve()
        previous = Path(a["previous"])
        self.previous = (state / previous).resolve()
        require(not previous.is_absolute() and self.previous.is_relative_to(state),
                "Previous ledger must be relative to the repository's .codeos2 directory")

    def validate_omission(self):
        if self.omission:
            for entry in self.contract["scope"]:
                if entry != "tests/":
                    rows = self.git("--literal-pathspecs", "ls-tree", self.base, "--", entry)
                    require(not any(row.startswith("040000 tree ") for row in rows.splitlines()),
                            "Guest check omission cannot name a directory other than tests/")

    def open(self):
        self.load(opened=False)
        require(not self.db.exists(), "Objective already has a ledger")
        previous = previous_totals(self.previous)
        remote = self.git("ls-remote", "--exit-code", "origin", "refs/heads/main")
        self.base = sha(remote.split()[0])
        self.git("fetch", "--no-write-fetch-head", "origin", self.base)
        self.validate_omission()
        spec = json.loads(self.git("show", f"{self.base}:spec/project.json"))
        matches = [(upgrade["id"], objective["title"]) for upgrade in spec["upgrades"]
                   for objective in upgrade.get("objectives", []) if objective["id"] == self.contract["objective"]]
        require(len(matches) == 1, "Objective not registered at protected main")
        require(not self.checkout.exists() and not self.checkout.is_symlink(), "Checkout already exists")
        upgrade, title = matches[0]
        branch = f"codeos2/{self.path.name}-freehand"
        valid = subprocess.run(["git", "check-ref-format", f"refs/heads/{branch}"], check=False)
        if valid.returncode or self.git("branch", "--list", branch):
            branch = f"codeos2/objective-{self.identity}"
        self.git("worktree", "add", "-b", branch, str(self.checkout), self.base)
        self.state.mkdir(mode=0o700)
        (self.state / "live-approved-base").write_text(self.base + "\n")
        (self.state / "guest").symlink_to(self.guest, target_is_directory=True)
        with directory(self.checkout):
            ledger(initialize=True, durable=True)
            record("direction", source="Owner", authorization="open", upgrade=upgrade,
                   objective=self.contract["objective"], title=title,
                   limit_usd=self.contract["authorization"]["limit_usd"], limit_seconds=self.seconds,
                   baseline=self.base, pins=self.digest, previous=previous, model=self.model,
                   intent=self.contract["intent"], checks=", ".join(self.contract["checks"]),
                   **({"guest_checks": self.omission} if self.omission else {}))

    def close(self):
        with journal(self.db) as db:
            settled(db)
        checkpoint = self.state / "session.json"
        require(not checkpoint.exists() or not json.loads(checkpoint.read_text()).get("operation"),
                "Guest termination is unconfirmed. Resume to reconcile it")
        if self.authorization["authorization"] == "open":
            with directory(self.checkout):
                record("direction", **{**self.authorization, "authorization": "closed"})
        self.db.chmod(0o400)

    def runner_environment(self):
        _, output, request, *_ = MODELS[self.model]
        return {**os.environ, "CODEOS2_BUDGET_CAP": str(self.cap), "CODEOS2_ACTIVE_SECONDS": str(self.seconds),
                "CODEOS2_MODEL": self.model, "CODEOS2_OUTPUT_TOKEN_CAP": str(output),
                "CODEOS2_REQUEST_COST_CAP": str(request)}

    def verify_feedback(self, mode, candidate, timeout):
        from .verify import verify

        self.load()
        feedback = verify(self, mode, candidate, timeout)
        return feedback[-4000:] if feedback else None

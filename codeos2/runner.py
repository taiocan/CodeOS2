"""Run FreeHand in an isolated VM and submit candidates for verification."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import shlex
import signal
from select import poll
import subprocess
import time
from contextlib import ExitStack, closing
from threading import RLock, Thread, Timer
from uuid import uuid4

from .accept import call, git, inspect, require, validate_receipt
from .budget import CAP, SECONDS, ledger, reconcile_interval, snapshot
from .dashboard import connect, ensure_dashboard, record
from .relay import server as relay_server, time_left
from .watch import watch


def command(args, timeout=60, **kwargs):
    return subprocess.run(args, timeout=timeout, check=True, **kwargs)


def guest(vm, *args, **kwargs):
    return command(["ssh", "-o", "BatchMode=yes", "-o", "ForwardAgent=no", "--",
                    vm, shlex.join(args)], **kwargs)


def save_session(path, session):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as stream:
        json.dump(session, stream)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


# A systemd scope contains every process of one attempt, including detached tools.
# The lock orders a delayed start against the stopped marker for the same attempt.
LOCK = ".git/codeos2-execution.lock"
LAUNCH = """
test ! -e ".git/$0.stopped" &&
exec systemd-run --user --scope --quiet --collect --expand-environment=no \\
    --unit="$0" --property=TimeoutStopSec=2 "$@"
"""
TERMINATE = f"""
cd "$1" || exit
systemctl --user stop "$2.scope" 2>/dev/null
exec flock -w 6 {LOCK} sh -c '
    : > ".git/$0.stopped" &&
    test "$(systemctl --user show -p ActiveState --value "$0.scope")" = inactive
' "$2"
"""


def settle(args, path, session, *, vm_accounted=False):
    """Stop the recorded attempt in the guest, then close its interval."""
    operation = session.get("operation")
    if operation is None:
        return
    if "ended" not in operation:
        try:
            guest(args.vm, "sh", "-c", TERMINATE, "sh", args.guest_repo, operation["id"], timeout=20)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("Guest termination is unconfirmed. Resume to reconcile it") from error
        # Keep the observation so an interrupted update replays identically.
        ended = time.time()
        require(ended >= operation["started"], "Host clock is before attempt start. Resume after correcting it")
        operation["ended"] = ended
        save_session(path, session)
    if not (vm_accounted or operation.get("vm_accounted")):
        reconcile_interval(operation["id"] + ":terminal", operation["id"], operation["started"], operation["ended"])
    del session["operation"]
    save_session(path, session)


def freehand_turn(args, state, session, prompt, remaining, expiry, *, framework=False, vm_accounted=False):
    session_id = session.get("freehand_session")
    require(not session["attempt"] or session_id, "Recover the native FreeHand session identity before resuming")
    resume = ("--resume", session_id) if session_id else ()
    session["attempt"] += 1
    operation = session["operation"] = {"id": "codeos2-" + uuid4().hex, "started": time.time()}
    if vm_accounted:
        operation["vm_accounted"] = True
    save_session(state, session)
    if not vm_accounted:
        reconcile_interval(operation["id"] + ":open", operation["id"], operation["started"], None)
    record("intelligence", source="Host runner", status="FreeHand running",
           model_entry=getattr(args, "entry_point", "terminal"), resume=args.resume,
           repair_attempts=session["attempt"] - 1,
           deadline=expiry)
    # Stream classification only. Guest-provided contents do not enter the journal.
    try:
        seconds = str(remaining())
        invocation = shlex.join(["flock", "-n", LOCK, "sh", "-c", LAUNCH, operation["id"],
                                 "timeout", "--kill-after=5", seconds,
                                 "/home/pilot/.local/bin/freehand", "--effort", "medium", *resume, "-p", prompt, "--json"])
        with subprocess.Popen(
            ["timeout", "--kill-after=5", seconds, "ssh", "-o", "BatchMode=yes", "-o", "ForwardAgent=no",
             "--", args.vm, "cd " + shlex.quote(args.guest_repo) + " && exec " + invocation],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        ) as process:
            try:
                result = None
                for line in process.stdout:
                    remaining()
                    try:
                        event = json.loads(line)
                        kind = event.get("type")
                    except (ValueError, AttributeError):
                        continue
                    if kind == "session":
                        native_id = event.get("id")
                        require(isinstance(native_id, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", native_id),
                                "FreeHand supplied an invalid session identity")
                        require(not session_id or native_id == session_id, "FreeHand resumed a different session")
                        session["freehand_session"] = native_id
                        save_session(state, session)
                    if kind == "result":
                        result = event
                    if isinstance(kind, str) and re.fullmatch(r"[a-z_]{1,48}", kind):
                        record("intelligence", source="FreeHand", activity=kind)
                if process.wait() != 0:
                    remaining()
                    raise ValueError("FreeHand exited before submitting a candidate")
                if framework or result is not None:
                    require(result is not None and result.get("status") in ("done", "replied"),
                            "FreeHand did not finish the turn")
                if framework:
                    session["turn_finished"] = True
                    save_session(state, session)
            finally:
                stop_process(process)
    finally:
        # The SSH client's exit does not establish that guest work stopped.
        settle(args, state, session, vm_accounted=vm_accounted)


def run(args, prepare_model=None):
    activity = getattr(args, "_host_activity", None)
    managed = activity is not None

    project = Path(args.project)
    contract = json.loads((project / "contract.json").read_text())
    base = git("rev-parse", "HEAD")
    remote = git("ls-remote", "origin", "refs/heads/main").split()[0]
    require(git("status", "--porcelain") == "", "Start with a clean dedicated host checkout")
    state = Path(".codeos2/session.json")
    state.parent.mkdir(mode=0o700, exist_ok=True)
    identity = {"project": str(project), "base": base, "vm": args.vm, "guest_repo": args.guest_repo}
    require(state.exists() == args.resume,
            "Use --resume for an existing execution, or start with a fresh pilot state")
    if not args.resume:
        require(base == remote, "Start from current protected main")
        require(prepare_model is not None, "Start the model through the pilot runner")
        prepare_model()
        guest(args.vm, "sh", "-c",
              'test "$(git -C "$1" rev-parse HEAD)" = "$2" && test -z "$(git -C "$1" status --porcelain)"',
              "codeos2", args.guest_repo, base)
    started, _ = ledger(initialize=not args.resume)
    authorization = snapshot
    try:
        if not managed and not state.with_name("events.sqlite3").is_file():
            raise ValueError("No local ledger to snapshot")
        expiry = snapshot()["expiry"]
    except (OSError, ValueError):
        # Hosted recovery can finish under the legacy cutoff. Launching still requires SQLite.
        expiry = started + SECONDS

        def authorization():
            return {"active": 0, "expiry": expiry}
    # Without an expiry this value only ties the checkpoint to its ledger. It is not a cutoff.
    deadline = started + SECONDS if expiry is None else expiry
    if args.resume:
        session = json.loads(state.read_text())
        require(all(session[key] == value for key, value in identity.items()), "Pilot session identity changed")
        require(session["deadline"] == deadline, "Pilot ledger identity changed")
        require(session.get("allowance", [CAP, SECONDS]) == [CAP, SECONDS], "Pilot allowance changed")
        candidate = session.get("pending", {}).get("candidate")
        require(remote in {base, candidate}, "The protected baseline advanced to a different candidate")
        if candidate:
            record("trust", source="Host recovery", status="Resuming existing hosted verification",
                   candidate=candidate, run_id=session["pending"].get("run_id"))
    else:
        session = {**identity, "deadline": deadline, "attempt": 0, "allowance": [CAP, SECONDS]}
        save_session(state, session)
    record("direction", intent=contract["intent"], checks=", ".join(contract["checks"]), baseline=base)

    def remaining():
        seconds = time_left(authorization())
        if seconds < 1:
            raise TimeoutError("Pilot execution budget exhausted")
        return seconds

    if not session.get("pending"):
        settle(args, state, session, vm_accounted=managed)
    feedback = session.get("feedback", "")
    while True:
        pending = session.get("pending")
        if pending is None:
            remaining()
            require(prepare_model is not None, "Start the model through the pilot runner")
            if activity is not None:
                activity.resume()
            settle(args, state, session, vm_accounted=managed)
            prepare_model()
            prompt = (
                f"Work in the supplied repository. Project: {project}. "
                f"Approved intent: {contract['intent']} Interface: {contract['interface']} "
                "Change only this project's product directory. Commit changes for independent verification. "
                + feedback
            )
            freehand_turn(args, state, session, prompt, remaining, expiry, vm_accounted=managed)
            diff = guest(args.vm, "git", "-C", args.guest_repo, "diff", "--binary", base, "HEAD",
                         capture_output=True, timeout=min(20, remaining())).stdout
            candidate, tree = candidate_commit(project, base, diff)
            # A tree rejected on this baseline cannot be retried under a new commit identity.
            require(tree != session.get("last_tree"), "FreeHand returned the same rejected tree")
            try:
                inspect(str(project), base, candidate, "product")
            except ValueError as error:
                record("trust", status="Rejected before hosted verification", candidate=candidate,
                       source="Host admission", reason=str(error))
                raise
            record("trust", status="Implemented candidate", candidate=candidate, source="Host Git admission")
            require(expiry is not None, "Hosted verification needs an authorized cutoff")
            branch = f"refs/heads/candidates/{candidate}"
            git("push", "origin", f"{candidate}:{branch}")
            pending = {"candidate": candidate, "tree": tree}
            session["pending"] = pending
            save_session(state, session)
            command(["gh", "workflow", "run", "accept.yml", "--ref", "main",
                     "-f", f"project={project}", "-f", f"candidate={candidate}",
                     "-f", f"deadline={int(expiry)}"], timeout=min(60, remaining()))
        candidate, tree = pending["candidate"], pending["tree"]
        run_id = pending.get("run_id")
        if run_id is None:
            discovery_deadline = time.monotonic() + 60
            while time.monotonic() < discovery_deadline:
                endpoint = ("repos/{owner}/{repo}/actions/workflows/accept.yml/runs"
                            f"?branch=main&event=workflow_dispatch&head_sha={base}&per_page=30")
                runs = json.loads(call("gh", "api", endpoint))["workflow_runs"]
                matches = [str(run["id"]) for run in runs
                           if run["head_sha"] == base and run["display_title"] == f"Verify {candidate}"]
                require(len(matches) <= 1, "Multiple hosted runs match the candidate")
                run_id = matches[0] if matches else None
                if run_id:
                    break
                time.sleep(2)
            require(run_id, "Dispatch outcome is unclear. Resume after checking the hosted run")
            pending["run_id"] = run_id
            save_session(state, session)
        promoted = watch(run_id, deadline=expiry, baseline=base)
        # Reconstruct completed evidence even if observing it after the pilot deadline.
        # Only the protected workflow can promote, under its original cutoff.
        with TemporaryDirectory() as directory:
            command(["gh", "run", "download", run_id, "--pattern", "acceptance-*",
                     "--dir", directory], timeout=30)
            receipts = list(Path(directory).rglob("receipt.json"))
            require(len(receipts) == 1, "The run did not produce an unambiguous receipt")
            receipt = json.loads(receipts[0].read_text())
        approved_contract, _, _, expected = inspect(str(project), base, candidate, "product")
        if all(result == "pass" for result in receipt["results"].values()):
            validate_receipt(approved_contract, expected, receipt)
            evidence = call("gh", "run", "view", run_id, "--json", "url", "--jq", ".url")
            record("trust", status="Independently verified", candidate=candidate, source="GitHub Actions",
                   run_id=run_id, evidence=evidence)
            require(promoted, "Verification passed. Promotion needs operator attention")
            require(git("ls-remote", "origin", "refs/heads/main").split()[0] == candidate,
                    "The run completed without integrating the verified candidate")
            record("trust", status="Integrated", candidate=candidate, source="GitHub main", run_id=run_id)
            return
        require(not promoted, "Hosted result conflicts with the failed receipt")
        require({key: value for key, value in receipt.items() if key != "results"} ==
                {key: value for key, value in expected.items() if key != "results"},
                "Rejected receipt is for different acceptance inputs")
        results = receipt["results"]
        require(set(results) == {f"approved/{case}" for case in approved_contract["checks"]}
                and set(results.values()) <= {"pass", "fail"},
                "Rejected receipt is missing mandatory results")
        checks = [case for case, verdict in results.items() if verdict == "fail"]
        require(checks, "Verification infrastructure or promotion needs operator attention")
        feedback = "Independent verification rejected these checks: " + ", ".join(checks)
        session.pop("pending")
        session.update(last_tree=tree, feedback=feedback)
        save_session(state, session)
        record("trust", status="Rejected by hosted verification", candidate=candidate,
               source="GitHub Actions", run_id=run_id, failures=", ".join(checks))


def candidate_commit(project, base, diff):
    require(0 < len(diff) <= 2_000_000, "No usable candidate patch")
    with TemporaryDirectory() as directory:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index")}
        command(["git", "read-tree", base], env=env)
        command(["git", "apply", "--cached"], input=diff, env=env)
        tree = call("git", "write-tree", env=env)
    require(tree != git("rev-parse", f"{base}^{{tree}}"), "No committed change from baseline")
    candidate = git("commit-tree", tree, "-p", base, "-m", f"CodeOS2 candidate for {project}")
    return candidate, tree


def stop_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def background(stack, server):
    stack.callback(server.server_close)
    Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.shutdown)


def check_git_identity():
    for role in ("AUTHOR", "COMMITTER"):
        try:
            git("var", f"GIT_{role}_IDENT")
        except subprocess.CalledProcessError as error:
            message = f"Configure the host Git {role.lower()} identity before starting the pilot"
            record("intelligence", source="Host Git", status="Preflight blocked", blocker=message)
            raise ValueError(message) from error


class GuestUncertain(ValueError):
    pass


def proc_stat(path):
    # The parenthesized comm field can itself contain spaces and parentheses.
    return path.read_text().rsplit(") ", 1)[1].split()


def lock_holder(pidfile):
    def inode():
        stat = pidfile.stat()
        return os.major(stat.st_dev), os.minor(stat.st_dev), stat.st_ino

    expected = inode()
    owners = set()
    for line in Path("/proc/locks").read_text().splitlines():
        fields = line.split()
        if fields[1:4] == ["POSIX", "ADVISORY", "WRITE"]:
            major, minor, number = fields[5].split(":")
            if (int(major, 16), int(minor, 16), int(number)) == expected:
                owners.add(int(fields[4]))
    if len(owners) != 1 or inode() != expected:
        raise GuestUncertain("No unique POSIX lock holder for the QEMU pidfile")
    return owners.pop()


def threads_stopped(pid):
    tasks = Path(f"/proc/{pid}/task")
    threads = list(tasks.iterdir())
    return bool(threads) and all(proc_stat(thread / "stat")[0] in ("T", "Z", "X") for thread in threads) and (
        set(threads) == set(tasks.iterdir()))


class GuestActivity:
    """Account for QEMU activity independently of FreeHand attempt termination."""

    def __init__(self, pidfile, observed):
        self.pidfile = pidfile.resolve()
        self.observed = observed
        self.boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        self.guard = RLock()
        self.timer = self.identity = self.interval = None

    def identify(self):
        try:
            pid = lock_holder(self.pidfile)
            proc = Path(f"/proc/{pid}")
            argv = (proc / "cmdline").read_bytes().split(b"\0")
            name = os.path.basename(argv[0])
            if (not (name.startswith(b"qemu-system-") or name == b"qemu-kvm")
                    or os.fsencode(self.pidfile) not in argv[1:]):
                raise GuestUncertain("QEMU pidfile lock is held by another process")
            return f"qemu:{self.boot}:{pid}:{proc_stat(proc / 'stat')[19]}"
        except OSError as error:
            raise GuestUncertain("Cannot identify the QEMU pidfile lock holder") from error

    def gone(self):
        _, boot, pid, ticks = self.identity.split(":")
        if boot != self.boot:
            return True
        try:
            stat = proc_stat(Path(f"/proc/{pid}/stat"))
        except FileNotFoundError:
            return True
        return stat[19] != ticks or stat[0] in ("Z", "X")

    def open(self, started):
        observation = uuid4().hex
        state = reconcile_interval(observation, self.identity, started, None)
        self.interval = observation, self.identity, started
        return state

    def close(self):
        if self.interval is not None:
            observation, identity, started = self.interval
            reconcile_interval(observation + ":stop", identity, started, time.time())
            self.interval = None

    def discover(self):
        with self.guard, closing(connect()) as db:
            rows = db.execute("SELECT observation_id, operation_id, started_at FROM intervals "
                              "WHERE operation_id GLOB 'qemu:*' AND ended_at IS NULL").fetchall()
            require(len(rows) <= 1, "Multiple unreconciled QEMU intervals")
            if rows:
                self.interval = rows[0]
                self.identity = self.interval[1]
                if self.gone():
                    self.close()
                    self.identity = None
                    raise GuestUncertain("The previous QEMU process exited; retry with the prepared guest")
            identity = self.identify()
            if self.identity is not None and self.identity != identity:
                raise GuestUncertain("The original QEMU process is not the pidfile lock holder")
            self.identity = identity
            try:
                stopped = threads_stopped(int(identity.split(":")[2]))
            except FileNotFoundError:
                stopped = False  # Charge until exit or suspension is confirmed.
            if stopped:
                self.suspend()
            else:
                state = snapshot() if self.interval else self.open(self.observed)
                seconds = time_left(state)
                if seconds <= 0:
                    self.suspend()
                else:
                    self.arm(seconds)

    def arm(self, seconds):
        if self.timer is None:
            self.timer = Timer(max(0, seconds), self.cutoff, args=(self.interval,))
            self.timer.daemon = True
            self.timer.start()

    def cutoff(self, interval):
        with self.guard:
            if self.interval == interval:
                self.suspend()

    def signal(self, signum):
        """Return a pidfd for the signaled process, or None on confirmed exit."""
        if self.gone():
            return None
        pid = int(self.identity.split(":")[2])
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            return None
        try:
            if self.identify() != self.identity:
                raise GuestUncertain("QEMU pidfile identity changed")
            signal.pidfd_send_signal(fd, signum)
            return fd
        except BaseException as error:
            os.close(fd)
            if isinstance(error, ProcessLookupError) or self.gone():
                return None
            raise

    def resume(self):
        with self.guard:
            if self.identity is None:
                raise GuestUncertain("No confirmed QEMU process to resume")
            seconds = time_left(snapshot())
            if seconds <= 0:
                raise TimeoutError("Pilot execution budget exhausted")
            if self.interval is None:
                seconds = time_left(self.open(time.time()))
            if seconds <= 0:
                raise TimeoutError("Pilot execution budget exhausted")
            self.arm(seconds)
            fd = self.signal(signal.SIGCONT)
            if fd is None:
                self.close()
                raise GuestUncertain("QEMU process exited")
            os.close(fd)

    def suspend(self):
        with self.guard:
            if self.timer is not None:
                self.timer.cancel()
                self.timer = None
            if self.identity is None:
                return
            fd = self.signal(signal.SIGSTOP)
            if fd is not None:
                try:
                    pid = int(self.identity.split(":")[2])
                    exited = poll()
                    exited.register(fd)
                    until = time.monotonic() + 5
                    while not exited.poll(0):
                        try:
                            if threads_stopped(pid):
                                break
                        except FileNotFoundError:
                            pass
                        if time.monotonic() >= until:
                            raise GuestUncertain("QEMU suspension is unconfirmed")
                        time.sleep(0.01)
                finally:
                    os.close(fd)
            self.close()

    def settle_legacy_interval(self, operation):
        if operation and not operation.get("vm_accounted"):
            # Termination still needs guest confirmation; only accounting moves
            # to the VM. Never close unrelated intervals or reservations.
            self.suspend()
            with closing(connect()) as db:
                opened = db.execute("SELECT 1 FROM intervals WHERE operation_id=? AND started_at=? "
                                    "AND ended_at IS NULL", (operation["id"], operation["started"])).fetchone()
            if opened:
                ended = operation.get("ended", time.time())
                reconcile_interval(operation["id"] + ":terminal", operation["id"], operation["started"], ended)


def seed_guest(args):
    # Do not fix up a dirty guest or touch any of its pre-existing files.
    guest(args.vm, "python3", "-c", """
import os, sys
allowed = {'.bash_history', '.bash_logout', '.bashrc', '.profile', '.cache', '.config', '.local', '.ssh'}
if (set(os.listdir(os.environ['HOME'])) - allowed
        or any(p.stat(follow_symlinks=False).st_uid == os.getuid()
               for p in os.scandir(os.environ.get('TMPDIR') or '/tmp'))
        or os.path.lexists(sys.argv[1])):
    sys.exit('Framework objectives need a clean guest')
""", args.guest_repo)
    with TemporaryDirectory() as directory:
        bundle = Path(directory) / "baseline.bundle"
        git("bundle", "create", str(bundle), "HEAD")
        with bundle.open("rb") as stream:
            guest(args.vm, "sh", "-eu", "-c", """
umask 077
bundle=$(mktemp)
trap 'rm -f -- "$bundle"' EXIT
cat > "$bundle"
mkdir -p -- "$1"
git -C "$1" init -q
git -C "$1" fetch --no-tags "$bundle" HEAD
git -C "$1" checkout -q -b main FETCH_HEAD
git -C "$1" config user.name FreeHand
git -C "$1" config user.email freehand@localhost
""", "codeos2", args.guest_repo, stdin=stream)


def remaining_time():
    seconds = time_left(snapshot())
    if seconds < 1:
        raise TimeoutError("Pilot execution budget exhausted")
    return seconds


def framework_candidate(args, project, base, scopes, seen):
    try:
        diff = guest(args.vm, "sh", "-ec", """
cd "$1"
status=$(git status --porcelain --untracked-files=all)
if [ -n "$status" ]; then exit 0; fi
git diff --binary --no-ext-diff --no-textconv --no-renames "$2" HEAD --
""", "codeos2", args.guest_repo, base, capture_output=True, timeout=min(20, remaining_time())).stdout
        candidate, tree = candidate_commit(project, base, diff)
    except subprocess.CalledProcessError as error:
        raise ValueError("No usable candidate patch") from error
    require(tree not in seen, "FreeHand returned a previously rejected tree")
    raw = subprocess.check_output(["git", "diff", "--no-renames", "--name-only", "-z", base, candidate])
    changed = [os.fsdecode(name) for name in raw.split(b"\0") if name]
    require(changed and all(any(name.startswith(scope) if scope.endswith("/") else name == scope
                                for scope in scopes) for name in changed),
            "Candidate modifies paths outside authorized scope")
    return candidate, tree


def verify_local(verifier, mode, candidate, timeout):
    env = {key: value for key, value in os.environ.items() if key != "OPENAI_API_KEY"}
    try:
        command(["bash", str(verifier), mode, candidate], env=env, stdout=subprocess.PIPE,
                text=True, errors="replace", timeout=timeout)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        output = error.stdout or ""
        return (output.decode(errors="replace") if isinstance(output, bytes) else output)[:4000]
    return None


def objective_id(project, contract):
    return hashlib.sha256(json.dumps([project, contract], sort_keys=True).encode()).hexdigest()


def framework_preflight(args, contract, checkpoint):
    project = Path(args.project).resolve()
    base = git("rev-parse", "HEAD")
    protected = git("ls-remote", "--exit-code", "origin", "refs/heads/main").split()[0]
    git("merge-base", "--is-ancestor", protected, base)
    require(git("status", "--porcelain") == "", "Start with a clean dedicated host checkout")
    require(all(isinstance(contract.get(key), str) and contract[key].strip()
                for key in ("intent", "interface", "verifier"))
            and isinstance(contract.get("checks"), list) and contract["checks"]
            and all(isinstance(check, str) and check.strip() for check in contract["checks"]),
            "Invalid framework intent, interface, checks, or verifier")
    scopes, rounds = contract.get("scope"), contract.get("rounds")
    require(isinstance(scopes, list) and scopes and all(
        isinstance(scope, str) and scope and not scope.startswith("/")
        and not {".", "..", ""}.intersection(scope.rstrip("/").split("/")) for scope in scopes),
        "Invalid framework candidate scope")
    require(type(rounds) is int and rounds >= 0, "Framework rounds must be a nonnegative integer")
    script = Path(contract["verifier"])
    verifier = (project / script).resolve()
    require(not script.is_absolute() and verifier.is_relative_to(project) and verifier.is_file(),
            "Use a verifier script inside the framework objective directory")
    started, _ = ledger()
    require(snapshot()["expiry"] is None, "Framework objectives need a ledger without expiry")
    identity = {"mode": "framework", "project": str(project), "base": base, "vm": args.vm,
                "guest_repo": args.guest_repo, "allowance": [CAP, SECONDS], "started": started,
                "contract": contract, "verifier_digest": hashlib.sha256(verifier.read_bytes()).hexdigest()}
    if args.resume:
        require(checkpoint and all(checkpoint.get(key) == value for key, value in identity.items()),
                "Framework checkpoint, ledger, or allowance changed")
    return identity, verifier


def framework_finished(checkpoint):
    if checkpoint.get("outcome") == "failed":
        raise ValueError("Framework objective failed: feedback rounds exhausted")
    return checkpoint.get("outcome") == "verified"


def run_framework(args, path, contract, checkpoint, activity, prepare_model, close_admission, pause):
    identity, verifier = framework_preflight(args, contract, checkpoint)
    project, base = Path(identity["project"]), identity["base"]
    scopes, rounds = contract["scope"], contract["rounds"]
    if args.resume:
        session = checkpoint
        if framework_finished(session):
            return
    else:
        completed = {}
        if checkpoint:
            require(checkpoint.get("mode") == "framework" and checkpoint.get("outcome")
                    and not checkpoint.get("operation"), "Use --resume for the existing framework objective")
            completed = dict(checkpoint.get("completed", {}))
            completed[objective_id(checkpoint["project"], checkpoint["contract"])] = checkpoint["outcome"]
        require(objective_id(str(project), contract) not in completed, "Framework objective already finished")
        check_git_identity()
        activity.resume()
        seed_guest(args)
        session = {**identity, "attempt": 0, "round": 0, "seen": [], "completed": completed}
        save_session(path, session)
    record("direction", intent=contract["intent"], checks=", ".join(contract["checks"]), baseline=base)
    prompt = (f"Work in the supplied repository. Approved intent: {contract['intent']} "
              f"Interface: {contract['interface']} Change only these paths: {json.dumps(scopes)}. "
              "Commit your changes for independent verification.")
    while True:
        pending = session.get("verification")
        if not pending:
            activity.resume()
            settle(args, path, session, vm_accounted=True)
            if not session.get("turn_finished"):
                prepare_model()
                feedback = session.get("feedback")
                freehand_turn(args, path, session, prompt + (f"\nVerifier feedback: {feedback}" if feedback else ""),
                              remaining_time, None, framework=True, vm_accounted=True)
                close_admission()
            try:
                candidate, tree = framework_candidate(args, project, base, scopes, session["seen"])
            except ValueError as error:
                feedback = str(error)
            else:
                pending = session["verification"] = {"candidate": candidate}
                session["seen"].append(tree)
                session.pop("turn_finished", None)
                save_session(path, session)
        pause()
        if pending:
            candidate = pending["candidate"]
            feedback = verify_local(verifier, "offline", candidate, SECONDS)
            if feedback is None:
                activity.resume()
                try:
                    feedback = verify_local(verifier, "guest", candidate, remaining_time())
                finally:
                    activity.suspend()
            if feedback is None:
                git("update-ref", f"refs/heads/candidates/{candidate}", candidate)
                record("trust", source="Host verifier", status="Locally verified", candidate=candidate)
                session.update(outcome="verified", candidate=candidate)
                session.pop("verification")
                save_session(path, session)
                return
        session.pop("verification", None)
        session.pop("turn_finished", None)
        session["feedback"] = feedback or "The verifier rejected the candidate without standard output."
        if session["round"] >= rounds:
            session["outcome"] = "failed"
            save_session(path, session)
            framework_finished(session)
        session["round"] += 1
        save_session(path, session)


def start(args):
    with ExitStack() as stack:
        state = Path(".codeos2")
        state.mkdir(mode=0o700, exist_ok=True)
        state.chmod(0o700)
        lock = stack.enter_context((state / "runner.lock").open("a"))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("A pilot runner is already active") from error
        observed = time.time()
        contract_path = Path(args.project) / "contract.json"
        path = state / "session.json"
        preflight_error = None
        contract, checkpoint = {}, None
        try:
            contract = json.loads(contract_path.read_text()) if contract_path.is_file() else {}
            require(isinstance(contract, dict), "Invalid objective contract")
            checkpoint = json.loads(path.read_text()) if path.is_file() else None
            require(checkpoint is None or isinstance(checkpoint, dict), "Invalid checkpoint")
        except (OSError, ValueError) as error:
            preflight_error = error
            contract, checkpoint = {}, None
        framework = contract.get("mode") == "framework"
        pending = args.resume and checkpoint and not framework and checkpoint.get("pending")
        ledger(initialize=not args.resume, durable=framework)
        if framework:
            require(snapshot()["expiry"] is None, "Framework objectives need a ledger without expiry")
            if args.resume and checkpoint and checkpoint.get("outcome"):
                require((state / "live-approved-base").is_file() and
                        (state / "live-approved-base").read_text().strip() == git("rev-parse", "HEAD"),
                        "Live pilot preflight approval is missing or for a different baseline")
                framework_preflight(args, contract, checkpoint)
                if framework_finished(checkpoint):
                    return
        activity = GuestActivity(state / "guest/qemu.pid", observed)
        model = ExitStack()
        relay = None

        def close_admission():
            if relay is not None:
                relay.stop_admission()

        def pause():
            nonlocal relay
            try:
                close_admission()
            finally:
                try:
                    activity.suspend()
                finally:
                    model.close()  # Includes draining admitted provider requests.
                    relay = None

        stack.callback(pause)
        try:
            activity.discover()
            if args.resume and checkpoint:
                activity.settle_legacy_interval(checkpoint.get("operation"))
            if pending or (framework and checkpoint and checkpoint.get("verification")):
                activity.suspend()
        except GuestUncertain:
            # Only hosted recovery is allowed to proceed without a known guest.
            activity.identity = None
            if not pending:
                raise
        if preflight_error is not None:
            raise preflight_error

        print(f"Dashboard: {ensure_dashboard()}", flush=True)
        # The owner approves the exact host baseline after checking guest isolation
        # and, for products, the hosted acceptance boundary.
        require((state / "live-approved-base").is_file(), "Live pilot preflight approval is missing")
        require((state / "live-approved-base").read_text().strip() == git("rev-parse", "HEAD"),
                "Live pilot preflight is for a different baseline")
        if args.resume and checkpoint:
            require(checkpoint.get("allowance", [CAP, SECONDS]) == [CAP, SECONDS], "Pilot allowance changed")
            require(framework == (checkpoint.get("mode") == "framework"), "Pilot checkpoint mode changed")

        def prepare_model():
            nonlocal relay
            if relay is not None:
                return
            activity.resume()
            check_git_identity()
            socket_path = (state / "relay.sock").resolve()
            socket_path.unlink(missing_ok=True)
            relay = relay_server(socket_path)
            model.callback(socket_path.unlink, missing_ok=True)
            background(model, relay)
            tunnel = subprocess.Popen(["ssh", "-NT", "-o", "BatchMode=yes", "-o", "ForwardAgent=no",
                                       "-o", "ExitOnForwardFailure=yes",
                                       "-R", f"127.0.0.1:8766:{socket_path}", "--", args.vm])
            model.callback(stop_process, tunnel)
            guest(args.vm, "sh", "-c", "! sudo -n true 2>/dev/null && /home/pilot/.local/bin/freehand --version | grep -Fx 'freehand 0.1.3'")
            configuration = json.dumps({"provider": "openai-responses", "auth": "none",
                                        "api_base": "http://127.0.0.1:8766/v1", "model": relay.model,
                                        "compaction": {"enabled": True, "threshold_tokens": 40000,
                                                       "keep_recent_tokens": 10000}})
            guest(args.vm, "python3", "-c",
                  "import sys; from pathlib import Path; p = Path.home() / '.freehand' / 'config.json'; "
                  "p.parent.mkdir(mode=0o700, exist_ok=True); p.write_text(sys.argv[1])",
                  configuration)
            guest(args.vm, "python3", "-c",
                  "import socket; socket.create_connection(('127.0.0.1', 8766), timeout=5).close()")
            require(tunnel.poll() is None, "Model tunnel could not start")

        if framework:
            run_framework(args, path, contract, checkpoint, activity, prepare_model, close_admission, pause)
        else:
            if not pending:
                activity.resume()
            args._host_activity = activity
            stack.callback(vars(args).pop, "_host_activity", None)
            run(args, prepare_model)


def interrupted(signum, frame):
    # Let the ExitStack suspend the VM and drain the relay on ordinary shutdown.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupted)
    parser = argparse.ArgumentParser()
    parser.add_argument("project")
    parser.add_argument("vm", help="SSH host alias for the isolated pilot guest")
    parser.add_argument("--entry-point", choices=("terminal", "vscode"), default="terminal")
    parser.add_argument("--resume", action="store_true", help="Resume an existing pilot execution")
    parser.add_argument("guest_repo", help="Absolute path of the prepared guest checkout")
    args = parser.parse_args()
    try:
        start(args)
    except (OSError, ValueError, TimeoutError, subprocess.SubprocessError) as error:
        record("intelligence", status="NOT DONE", blocker=type(error).__name__)
        raise SystemExit(str(error))

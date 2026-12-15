"""Export exact Git objects and run framework checks without host credentials."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory, mkdtemp
import time

from .. import verification
from ..accept import FRAMEWORK_RUNTIME, maintenance_scope, require, sha, within_scope
from ..runner import stop_process
from . import directory, helper_environment

NODE_RUNTIME = "node@sha256:a9d1a8d55c021ed343f07bf360b214da01a663c00e1ea1ab925e64b296611a31"


def tree(objective, commit, *paths, timeout=30):
    raw = subprocess.check_output(["git", "-C", str(objective.checkout), "--no-replace-objects", "ls-tree", "-rz", commit,
                                   "--", *paths], timeout=timeout, env=helper_environment())
    for line in raw.split(b"\0"):
        if line:
            header, name = line.split(b"\t", 1)
            mode, _, oid = header.decode().split()
            yield os.fsdecode(name), mode, oid


def export(objective, commit, target, *paths, remaining):
    target.mkdir()
    size = 0
    entries = {}
    command = ["git", "-C", str(objective.checkout), "--no-replace-objects", "cat-file"]
    for name, mode, oid in tree(objective, commit, *paths, timeout=min(30, remaining())):
        require(mode in ("100644", "100755"), f"Only ordinary files may be exported: {name}")
        path = target / name
        require(path.resolve().is_relative_to(target.resolve()), "Invalid tree path")
        size += int(subprocess.check_output([*command, "-s", oid], timeout=min(30, remaining()),
                                            env=helper_environment()))
        require(size <= 32_000_000, "Tree exceeds verification size limit")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as output:
            subprocess.run([*command, "blob", oid], stdout=output, timeout=min(30, remaining()),
                           check=True, env=helper_environment())
        path.chmod(int(mode[-3:], 8))
        entries[name] = (mode, oid)
    return entries


def admission(objective, candidate):
    if objective.verification_candidate:
        require(candidate == objective.verification_candidate, "Candidate differs from the verification authorization")
        if not objective.omission:
            return
    base = objective.base
    if not objective.verification_candidate:
        require(objective.git("rev-list", "--parents", "-n1", candidate) == f"{candidate} {base}",
                "Candidate must be a direct child of the opened baseline")
    old = {name: (mode, oid) for name, mode, oid in tree(objective, base)}
    new = {name: (mode, oid) for name, mode, oid in tree(objective, candidate)}
    denied = []
    for name in sorted(old.keys() | new.keys()):
        if old.get(name) == new.get(name):
            continue
        action = "A" if name not in old else "D" if name not in new else "M"
        path = objective.root / name
        if (path.is_relative_to(objective.root / ".codeos2") or path.is_relative_to(objective.path)
                or not any(name.startswith(s) if s.endswith("/") else name == s
                           for s in objective.contract["scope"])
                or (action != "A" and name.startswith("tests/"))
                or (action == "A" and new[name][0] != "100644")
                or (action == "M" and old[name][0] != new[name][0])):
            denied.append(f"Change not allowed: {action} {name}")
    require(not denied, "\n".join(denied))
    require(old != new, "No candidate changes")


class CheckFailure(ValueError):
    """A check ran and reported nonconformance."""


class Sandbox:
    def __init__(self, root, timeout):
        self.root, self.deadline = root, time.monotonic() + timeout

    def remaining(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("Verification deadline exhausted")
        return left

    def run(self, runtime, mounts, workdir, env, command, log, *, user=None):
        cid = self.root / "cid"
        cid.unlink(missing_ok=True)
        require(os.getuid() != 0, "Run verification as a non-root maintainer")
        arguments = ["docker", "run", "--rm", "--cidfile", str(cid), "--network=none", "--cap-drop=ALL",
                     "--security-opt=no-new-privileges", "--read-only", "--memory=256m", "--pids-limit=128",
                     "--cpus=1", "--user", user if user is not None else f"{os.getuid()}:{os.getgid()}",
                     "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m,mode=1777", "-w", workdir,
                     "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1"]
        for path, target in mounts:
            arguments += ["-v", f"{path}:{target}:ro"]
        for key, value in helper_environment(env).items():
            arguments += ["-e", f"{key}={value}"]
        try:
            with log.open("wb") as output:
                result = subprocess.run([*arguments, runtime, *command], timeout=self.remaining(), stdout=output,
                                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=helper_environment())
            require(0 <= result.returncode < 125,
                    f"Verification container could not complete (exit {result.returncode}; see {log.name})")
            return result.returncode == 0
        finally:
            if cid.is_file():
                subprocess.run(["docker", "rm", "-f", cid.read_text().strip()], capture_output=True, timeout=10,
                               env=helper_environment())


PYTHON = ["python", "-B", "-m", "unittest", "discover", "-v", "-s"]


def maintenance_project(old, new):
    # Compare exported file paths, not rename pairs or the declared scope.
    changed = {name for name in old.keys() | new.keys() if old.get(name) != new.get(name)}
    # A baseline contract identifies a project; nested projects make ownership uncertain.
    projects = {p.parent for p in map(Path, old)
                if p.name == "contract.json" and p.parent.is_relative_to("projects")}
    for project in projects:
        if within_scope(changed, maintenance_scope(project.as_posix())):
            if any(other != project and (other.is_relative_to(project) or project.is_relative_to(other))
                   for other in projects):
                return None
            return project


def offline(objective, candidate, box, evidence, *, require_checks=False):
    box.remaining()
    baseline, proposed, checks = [box.root / name for name in ("baseline", "candidate", "checks")]
    old = export(objective, objective.base, baseline, remaining=box.remaining)
    new = export(objective, candidate, proposed, remaining=box.remaining)
    checks.mkdir()
    for file in objective.inputs()[1:]:
        target = checks / file.relative_to(objective.checks)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(file, target)
    has_checks = any(path.is_file() for pattern in ("test_*.py", "*.mjs") for path in checks.rglob(pattern))
    project = maintenance_project(old, new) if has_checks else None
    note = evidence / "framework-not-applicable.log"
    note.unlink(missing_ok=True)
    if project is not None:
        # Keep earlier suite logs, outside the root logs that the current attempt records.
        stale = [log for label in ("candidate", "baseline") for log in evidence.glob(f"{label}-*.log")]
        if stale:
            earlier = Path(mkdtemp(prefix=f"{evidence.name}-earlier-", dir=evidence.parent))
            for log in stale:
                log.rename(earlier / log.name)
        note.write_text("Candidate and baseline Python and Node framework suites are not applicable: "
                        f"all changed paths are within the protected maintenance boundary of {project.as_posix()!r}.\n")
    mounts = [(baseline, "/baseline"), (proposed, "/candidate")]
    failures = []
    suites = 0

    def suite(label, runtime, workdir, env, command):
        nonlocal suites
        suites += 1
        log = evidence / f"{label}.log"
        suite_mounts = mounts + ([(checks, "/checks")] if label.startswith("objective-") else [])
        if not box.run(runtime, suite_mounts, workdir, env, command, log, user="65534:65534"):
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 2800))
                failures.append(f"{label} failed (see {log.name})" if label.startswith("objective-")
                                else f"{label} failed:\n{stream.read().decode(errors='replace')}")

    for label, local, remote, workdir in (
        ("candidate", proposed / "tests", "/candidate/tests", "/candidate"),
        ("baseline", baseline / "tests", "/baseline/tests", "/candidate"),
        ("objective", checks, "/checks", "/checks"),
    ):
        if project is not None and label != "objective":
            continue
        env = {"PYTHONPATH": "/candidate:/baseline/tests"}
        python_dirs = {p.parent for p in local.rglob("test_*.py")
                       if label == "objective" or "guest" not in p.relative_to(local).parts}
        for n, path in enumerate(sorted(python_dirs)):
            suite(f"{label}-python-{n}", FRAMEWORK_RUNTIME, workdir, env,
                  [*PYTHON, str(Path(remote) / path.relative_to(local))])
        node_tests = sorted(local.rglob("*.mjs") if label == "objective" else local.glob("*.mjs"))
        if node_tests:
            suite(f"{label}-node", NODE_RUNTIME, workdir, {"MODULE": "/candidate/codeos2/dashboard.mjs"},
                  ["node", "--test", *(str(Path(remote) / p.relative_to(local)) for p in node_tests)])
    require(not require_checks or suites, "No offline checks found")
    if failures:
        raise CheckFailure("\n".join(failures))


PROXY = """import os, socket, threading
s = socket.socket(socket.AF_UNIX)
s.connect('/ssh/forward.sock')
def send():
    while data := os.read(0, 65536):
        s.sendall(data)
    s.shutdown(socket.SHUT_WR)
threading.Thread(target=send, daemon=True).start()
while data := s.recv(65536):
    while data:
        data = data[os.write(1, data):]
"""


@contextmanager
def forwarded(objective, root):
    ssh = root / "ssh"
    ssh.mkdir(mode=0o700)
    shutil.copyfile(objective.key, ssh / "key").chmod(0o400)
    shutil.copyfile(objective.guest / "known_hosts", ssh / "known_hosts")
    (ssh / "proxy.py").write_text(PROXY)
    (ssh / "config").write_text("""Host codeos2-pilot
    HostName 127.0.0.1
    User pilot
    Port 2226
    HostKeyAlias [127.0.0.1]:2226
    IdentityFile /ssh/key
    IdentitiesOnly yes
    BatchMode yes
    ForwardAgent no
    StrictHostKeyChecking yes
    UserKnownHostsFile /ssh/known_hosts
    GlobalKnownHostsFile /dev/null
    ProxyCommand /usr/local/bin/python -B /ssh/proxy.py
""")
    sock = ssh / "forward.sock"
    # Mount only this directory, not the host SSH config, agent, or network.
    process = subprocess.Popen(["socat", f"UNIX-LISTEN:{sock},fork,mode=0600", "TCP4:127.0.0.1:2226"],
                               env=helper_environment())
    try:
        for _ in range(100):
            if sock.exists():
                break
            require(process.poll() is None, "SSH socket forwarder exited")
            time.sleep(0.02)
        require(sock.exists(), "SSH socket forwarder did not start")
        yield [(ssh, "/ssh"), (ssh / "config", "/etc/ssh/ssh_config.d/codeos2.conf")]
    finally:
        stop_process(process)


def guest_checks(objective, candidate, box, evidence, *, baseline_first=False):
    box.remaining()
    baseline, proposed = box.root / "baseline", box.root / "candidate"
    export(objective, objective.base, baseline, "tests/guest", remaining=box.remaining)
    require(any((baseline / "tests/guest").glob("test_*.py")), "Opening baseline has no guest tests")
    uid, gid = os.getuid(), os.getgid()
    passwd = box.root / "passwd"
    passwd.write_text(f"pilot:x:{uid}:{gid}:Guest verifier:/tmp:/bin/sh\n")
    with forwarded(objective, box.root) as ssh_mounts:
        mounts = [(baseline, "/baseline"), (passwd, "/etc/passwd"), *ssh_mounts]
        command = [*PYTHON, "/baseline/tests/guest"]
        user = f"{uid}:{gid}"
        env = {"PYTHONPATH": "/candidate"}
        if baseline_first:
            reference = box.root / "reference"
            export(objective, objective.base, reference, "codeos2", remaining=box.remaining)
            log = evidence / "guest-baseline-python.log"
            require(box.run(FRAMEWORK_RUNTIME, [*mounts, (reference, "/candidate")], "/baseline", env,
                            command, log, user=user), "Baseline guest checks failed (see " + log.name + ")")
        export(objective, candidate, proposed, "codeos2", remaining=box.remaining)
        mounts.append((proposed, "/candidate"))
        log = evidence / "guest-python.log"
        if not box.run(FRAMEWORK_RUNTIME, mounts, "/baseline", env, command, log, user=user):
            raise CheckFailure(f"Guest checks failed (see {log.name})")
        if baseline_first:
            # Run added guest acceptance tests only on the candidate. Modified or
            # deleted tests cannot replace the protected suite above.
            extra = [Path(name) for name, _, _ in tree(objective, candidate, "tests/guest",
                                                       timeout=min(30, box.remaining()))
                     if Path(name).match("test_*.py") and not (baseline / name).exists()]
            if extra:
                additions = box.root / "additions"
                export(objective, candidate, additions, "tests/guest", remaining=box.remaining)
                mounts.append((additions, "/additions"))
                for index, path in enumerate(sorted(extra)):
                    log = evidence / f"guest-added-python-{index}.log"
                    command = [*PYTHON, f"/additions/{path.parent}", "-p", path.name]
                    if not box.run(FRAMEWORK_RUNTIME, mounts, "/baseline", env, command, log, user=user):
                        raise CheckFailure(f"Guest checks failed (see {log.name})")


def run_guest(objective, candidate, timeout, awake, evidence, *, baseline_first=False):
    with TemporaryDirectory(prefix="co2-", dir="/tmp") as tmp:
        box = Sandbox(Path(tmp), timeout)
        if awake:
            with awake() as remaining:
                box.deadline = min(box.deadline, time.monotonic() + remaining)
                guest_checks(objective, candidate, box, evidence, baseline_first=baseline_first)
        else:
            guest_checks(objective, candidate, box, evidence, baseline_first=baseline_first)


def verify_all(objective, candidate, timeout, awake, evidence):
    deadline = time.monotonic() + timeout
    failures = []
    invalid = []
    notes = []

    def check(run):
        try:
            run()
        except CheckFailure as error:
            failures.append(str(error))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            invalid.append(str(error))

    def run_offline():
        with TemporaryDirectory(prefix="co2-", dir="/tmp") as tmp:
            offline(objective, candidate, Sandbox(Path(tmp), deadline - time.monotonic()), evidence, require_checks=True)

    check(run_offline)
    if objective.omission:
        notes.append("Guest checks not applicable: " + objective.omission["justification"])
    elif time.monotonic() < deadline:
        check(lambda: run_guest(objective, candidate, deadline - time.monotonic(), awake, evidence,
                                baseline_first=True))
    else:
        invalid.append("Verification deadline exhausted before guest checks")

    outcome = "inconclusive" if invalid else "fail" if failures else "pass"
    result = "\n".join([f"Verification result: {outcome}", *invalid, *failures, *notes])
    (evidence / "all.log").write_text(result + "\n")
    with directory(objective.checkout):
        verification.record_result(candidate, outcome, baseline=objective.base, checks=objective.digest,
                                   environment=objective.verification_environment(guest=not objective.omission),
                                   evidence_directory=evidence, corrects=objective.contract.get("corrects"))
    return result if outcome != "pass" else None


def verify(objective, mode, candidate, timeout, awake=None):
    require(sha(candidate) == candidate, "Use the full candidate commit SHA")
    if mode == "all":
        admission(objective, candidate)
    evidence = objective.path / "evidence" / candidate
    evidence.mkdir(parents=True, exist_ok=True, mode=0o700)
    if mode == "all":
        # Keep each recorded attempt intact, including after retries or legacy checks.
        attempt = Path(mkdtemp(prefix="all-", dir=evidence))
        with objective.verification_time() as remaining:
            return verify_all(objective, candidate, min(timeout, remaining), awake, attempt)
    if objective.verification_candidate:
        with objective.verification_time() as remaining:
            return verify_mode(objective, mode, candidate, min(timeout, remaining), awake, evidence)
    return verify_mode(objective, mode, candidate, timeout, awake, evidence)


def verify_mode(objective, mode, candidate, timeout, awake, evidence):
    try:
        require(timeout > 0, "Verification deadline exhausted")
        admission(objective, candidate)
        if mode == "guest" and objective.omission:
            result = "Guest checks not applicable\n" + objective.omission["justification"]
        elif mode == "offline":
            with TemporaryDirectory(prefix="co2-", dir="/tmp") as tmp:
                offline(objective, candidate, Sandbox(Path(tmp), timeout), evidence)
            result = "Offline checks passed"
        else:
            run_guest(objective, candidate, timeout, awake, evidence)
            result = "Guest checks passed"
    except (OSError, ValueError, TimeoutError, subprocess.SubprocessError) as error:
        result = str(error)
        (evidence / f"{mode}.log").write_text(result + "\n")
        return result or f"{mode} checks failed"
    (evidence / f"{mode}.log").write_text(result + "\n")
    return None

"""Export exact Git objects and run framework checks without host credentials."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time

from ..accept import FRAMEWORK_RUNTIME, require, sha
from ..runner import stop_process
from . import helper_environment

NODE_RUNTIME = "node@sha256:a9d1a8d55c021ed343f07bf360b214da01a663c00e1ea1ab925e64b296611a31"


def tree(objective, commit, *paths):
    raw = subprocess.check_output(["git", "-C", str(objective.checkout), "ls-tree", "-rz", commit,
                                   "--", *paths], timeout=30, env=helper_environment())
    for line in raw.split(b"\0"):
        if line:
            header, name = line.split(b"\t", 1)
            mode, _, oid = header.decode().split()
            yield os.fsdecode(name), mode, oid


def export(objective, commit, target, *paths):
    target.mkdir()
    size = 0
    for name, mode, oid in tree(objective, commit, *paths):
        require(mode in ("100644", "100755"), f"Only ordinary files may be exported: {name}")
        path = target / name
        require(path.resolve().is_relative_to(target.resolve()), "Invalid tree path")
        size += int(objective.git("cat-file", "-s", oid))
        require(size <= 32_000_000, "Tree exceeds verification size limit")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as output:
            subprocess.run(["git", "-C", str(objective.root), "cat-file", "blob", oid],
                           stdout=output, timeout=30, check=True, env=helper_environment())
        path.chmod(int(mode[-3:], 8))


def admission(objective, candidate):
    base = objective.base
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


class Sandbox:
    def __init__(self, root, timeout):
        self.root, self.deadline = root, time.monotonic() + timeout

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
                left = self.deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("Verification deadline exhausted")
                result = subprocess.run([*arguments, runtime, *command], timeout=left, stdout=output,
                                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=helper_environment())
            return result.returncode == 0
        finally:
            if cid.is_file():
                subprocess.run(["docker", "rm", "-f", cid.read_text().strip()], capture_output=True, timeout=10,
                               env=helper_environment())


PYTHON = ["python", "-B", "-m", "unittest", "discover", "-v", "-s"]


def offline(objective, candidate, box, evidence):
    baseline, proposed, checks = [box.root / name for name in ("baseline", "candidate", "checks")]
    export(objective, objective.base, baseline)
    export(objective, candidate, proposed)
    checks.mkdir()
    for file in objective.inputs()[1:]:
        target = checks / file.relative_to(objective.checks)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(file, target)
    mounts = [(baseline, "/baseline"), (proposed, "/candidate")]
    failures = []

    def suite(label, runtime, workdir, env, command):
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
    if failures:
        raise ValueError("\n".join(failures))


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


def guest_checks(objective, candidate, box, evidence):
    baseline, proposed = box.root / "baseline", box.root / "candidate"
    export(objective, objective.base, baseline, "tests/guest")
    export(objective, candidate, proposed, "codeos2")
    require(any((baseline / "tests/guest").glob("test_*.py")), "Opening baseline has no guest tests")
    with forwarded(objective, box.root) as mounts:
        log = evidence / "guest-python.log"
        require(box.run(FRAMEWORK_RUNTIME, [(baseline, "/baseline"), (proposed, "/candidate"), *mounts], "/baseline",
                        {"PYTHONPATH": "/candidate"}, [*PYTHON, "/baseline/tests/guest"], log),
                "Guest checks failed (see guest-python.log)")


def verify(objective, mode, candidate, timeout, awake=None):
    require(sha(candidate) == candidate, "Use the full candidate commit SHA")
    evidence = objective.path / "evidence" / candidate
    evidence.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        admission(objective, candidate)
        if mode == "guest" and objective.omission:
            result = "Guest checks not applicable\n" + objective.omission["justification"]
        else:
            with TemporaryDirectory(prefix="co2-", dir="/tmp") as tmp:
                box = Sandbox(Path(tmp), timeout)
                if mode == "offline":
                    offline(objective, candidate, box, evidence)
                elif awake:
                    with awake() as remaining:
                        box.deadline = min(box.deadline, time.monotonic() + remaining)
                        guest_checks(objective, candidate, box, evidence)
                else:
                    guest_checks(objective, candidate, box, evidence)
            result = f"{mode.capitalize()} checks passed"
    except (OSError, ValueError, TimeoutError, subprocess.SubprocessError) as error:
        result = str(error)
        (evidence / f"{mode}.log").write_text(result + "\n")
        return result or f"{mode} checks failed"
    (evidence / f"{mode}.log").write_text(result + "\n")
    return None

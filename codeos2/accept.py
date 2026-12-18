"""Admission, independent verification, and promotion from a protected checkout."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid


FRAMEWORK_RUNTIME = "python@sha256:24350ce1cdf71fde4eb3d42047cb2e822b461d9ec32308138e0fec7d450c4135"

def call(*args, **kwargs):
    return subprocess.check_output(args, text=True, timeout=120, **kwargs).strip()


def git(*args):
    return call("git", *args)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(value):
    require(re.fullmatch(r"[a-f0-9]{40}", value), "Expected a full commit SHA")
    return value


def mandatory(contract, mode):
    if mode == "product":
        return contract["checks"] + contract.get("staged", [])
    return contract["checks"]


def maintenance_scope(prefix):
    return (f"{prefix}/acceptance/", f"{prefix}/contract.json", f"{prefix}/intent.md")


def new_project(base, candidate, changed):
    # Registration: every change lies in one project directory that does not exist at the baseline,
    # and the candidate gives it a contract. It never extends to existing projects or framework paths.
    names = {name.split("/")[1] for name in changed if name.startswith("projects/") and name.count("/") >= 2}
    if len(names) != 1:
        return ()
    prefix = f"projects/{names.pop()}"
    exists = subprocess.run(["git", "cat-file", "-e", f"{base}:{prefix}"], capture_output=True).returncode == 0
    contract = subprocess.run(["git", "cat-file", "-e", f"{candidate}:{prefix}/contract.json"],
                              capture_output=True).returncode == 0
    return () if exists or not contract else (f"{prefix}/",)


def within_scope(changed, scopes):
    return bool(changed) and all(any(name.startswith(scope) if scope.endswith("/") else name == scope
                                    for scope in scopes) for name in changed)


def inspect(project, base, candidate, mode):
    sha(base)
    sha(candidate)
    require(git("rev-parse", "HEAD") == base, "Checkout is not the approved baseline")
    require(git("rev-list", "--parents", "-n1", candidate) == f"{candidate} {base}",
            "Candidate must have the approved baseline as its sole parent")
    path = Path(project).resolve()
    root = Path.cwd()
    require(path.is_relative_to(root / "projects"), "Project must be under projects/")
    prefix = path.relative_to(root).as_posix()
    contract = json.loads(git("show", f"{base}:{prefix}/contract.json"))
    raw = subprocess.check_output(["git", "diff", "--no-renames", "--name-only", "-z", base, candidate])
    changed = [os.fsdecode(name) for name in raw.split(b"\0") if name]
    if mode == "framework":
        require(prefix == "projects/reservations", "Framework verification requires the reservations reference oracle")
        scopes = ("codeos2/", "tests/", "spec/", "scripts/", ".vscode/tasks.json",
                  ".github/workflows/accept.yml", "README.md", "charter.md", "DONE.md")
        scopes = new_project(base, candidate, changed) or scopes
    elif mode == "maintenance":
        scopes = maintenance_scope(prefix)
    else:
        require(mode == "product", "Unknown acceptance mode")
        scopes = (f"{prefix}/product/",)
    require(within_scope(changed, scopes), "Candidate modifies paths outside authorized scope")
    if mode in {"maintenance", "framework"}:
        require(contract["maintainer_signers"].strip(), "No approved maintainer signer is configured")
        with tempfile.TemporaryDirectory() as directory:
            keys = Path(directory) / "allowed_signers"
            keys.write_text(contract["maintainer_signers"] + "\n")
            git("-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={keys}", "verify-commit", candidate)
    require(contract["checks"], "At least one mandatory check is required")
    staged = contract.get("staged", [])
    require(isinstance(staged, list) and all(isinstance(case, str) and case for case in staged),
            "Staged checks must be a list of non-empty strings")
    product = f"{prefix}/product"
    authority = f"{prefix}/acceptance"
    receipt = {"candidate": candidate, "baseline": base, "project": prefix, "mode": mode,
               "authority": git("rev-parse", f"{base}:{authority}"),
               "contract": git("rev-parse", f"{base}:{prefix}/contract.json"),
               "runtime": contract["runtime"], "results": {}}
    if mode == "framework":
        receipt["framework_runtime"] = FRAMEWORK_RUNTIME
        receipt["framework_checks"] = git("rev-parse", f"{base}:tests")
        receipt["verifier"] = git("rev-parse", f"{base}:codeos2/accept.py")
    if mode == "maintenance":
        proposed = json.loads(git("show", f"{candidate}:{prefix}/contract.json"))
        require(proposed["checks"], "At least one proposed check is required")
        proposed_staged = proposed.get("staged", [])
        require(isinstance(proposed_staged, list)
                and all(isinstance(case, str) and case for case in proposed_staged),
                "Staged checks must be a list of non-empty strings")
        require(all(case in proposed["checks"] or case in proposed_staged for case in staged),
                "A staged check cannot be dropped")
        require(proposed["entry"] == contract["entry"] and proposed["runtime"] == contract["runtime"],
                "Runtime changes need separate framework maintenance")
        receipt["proposed_checks"] = proposed["checks"]
    return contract, product, authority, receipt


def export_tree(commit, tree, destination):
    destination.mkdir()
    raw = subprocess.check_output(["git", "ls-tree", "-r", "-z", f"{commit}:{tree}"])
    total = 0
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        header, name = entry.split(b"\t", 1)
        mode, _, oid = header.split()
        require(mode in (b"100644", b"100755"), "Only ordinary files are accepted")
        target = destination / os.fsdecode(name)
        require(target.resolve().is_relative_to(destination), "Invalid tree path")
        size = int(git("cat-file", "-s", oid.decode()))
        total += size
        require(total <= 2_000_000, "Tree exceeds verification size limit")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(subprocess.check_output(["git", "cat-file", "blob", oid]))


def verify_framework(root, receipt):
    # Candidate code runs only in the credential-free, networkless container.
    # Tests and invocation come from the approved baseline.
    runtime = receipt["framework_runtime"]
    call("docker", "pull", runtime)
    export_tree(receipt["candidate"], "codeos2", root / "framework")
    export_tree(receipt["baseline"], "tests", root / "framework-tests")
    result = subprocess.run(
        ("docker", "run", "--rm", "--network=none", "--cap-drop=ALL",
         "--security-opt=no-new-privileges", "--read-only", "--memory=128m",
         "--pids-limit=64", "--cpus=1", "--user=65534:65534",
         "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m",
         "-v", f"{root / 'framework'}:/candidate/codeos2:ro",
         "-v", f"{root / 'framework-tests'}:/checks:ro",
         "-e", "PYTHONPATH=/candidate",
         # Staged checks are obligations of the next framework candidate. Its own commit activates them.
         runtime, "sh", "-c", "python -B -m unittest discover -s /checks -v && "
         "if [ -d /checks/staged ]; then python -B -m unittest discover -s /checks/staged -v; fi"),
        timeout=180, check=False,
    )
    receipt["results"]["framework/baseline-tests"] = "pass" if result.returncode == 0 else "fail"


def verify(contract, product, authority, receipt):
    runtime = contract["runtime"]
    require("@sha256:" in runtime, "Pin the verification image by digest")
    call("docker", "pull", runtime)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        root.chmod(0o755)
        if receipt["mode"] == "framework":
            verify_framework(root, receipt)
        export_tree(receipt["candidate"], product, root / "product")
        suites = [root / "approved"]
        export_tree(receipt["baseline"], authority, suites[0])
        if receipt["mode"] == "maintenance":
            suites.append(root / "proposed")
            export_tree(receipt["candidate"], authority, suites[-1])
        for suite in suites:
            cases = (receipt["proposed_checks"] if suite.name == "proposed"
                     else mandatory(contract, receipt["mode"]))
            for case in cases:
                key = f"{suite.name}/{case}"
                try:
                    exercise(runtime, root / "product", suite, case, contract["entry"])
                    receipt["results"][key] = "pass"
                except subprocess.CalledProcessError:
                    receipt["results"][key] = "fail"
    return receipt


def exercise(runtime, product, suite, case, entry):
    name = "codeos2-" + uuid.uuid4().hex
    common = ("--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only",
              "--memory=128m", "--pids-limit=64", "--cpus=1", "--user=65534:65534")
    call("docker", "volume", "create", name)
    with tempfile.TemporaryDirectory() as observations:
        Path(observations).chmod(0o777)
        run_case(runtime, product, suite, case, entry, name, common, observations)


def run_case(runtime, product, suite, case, entry, name, common, observations):
    try:
        # Docker initializes a fresh named volume from this writable image directory separately.
        call("docker", "run", "--rm", "--network=none", "--cap-drop=ALL", "--cap-add=CHOWN",
             "-v", f"{name}:/data", runtime, "chown", "65534:65534", "/data")
        for phase in ("before", "after"):
            call("docker", "run", "-d", "--name", name, "--network=none", "--log-driver=none", *common,
                 "-v", f"{product}:/product:ro", "-v", f"{name}:/data",
                 runtime, "python", "-B", f"/product/{entry}")
            try:
                subprocess.run(("docker", "run", "--rm", f"--network=container:{name}", *common,
                                "-v", f"{suite}:/suite:ro", "-v", f"{observations}:/observations", runtime, "python", "-B",
                                "/suite/check.py", case, phase), check=True, timeout=40)
            finally:
                call("docker", "rm", "-f", name)
    finally:
        call("docker", "volume", "rm", name)


def validate_receipt(contract, expected, actual):
    suites = {"approved": mandatory(contract, expected["mode"])}
    if expected["mode"] == "maintenance":
        suites["proposed"] = expected["proposed_checks"]
    results = {f"{suite}/{case}": "pass" for suite, cases in suites.items() for case in cases}
    if expected["mode"] == "framework":
        results["framework/baseline-tests"] = "pass"
    expected = {**expected, "results": results}
    require(actual == expected, "Receipt does not establish all mandatory results for this candidate")
    return expected


def promote(contract, expected, receipt_path, deadline=None):
    require(expected["mode"] != "product" or deadline is not None, "Product promotion requires a deadline")
    validate_receipt(contract, expected, json.loads(receipt_path.read_text()))
    remote = git("ls-remote", "origin", "refs/heads/main").split()[0]
    if remote == expected["candidate"]:
        return
    require(remote == expected["baseline"], "The baseline advanced. Verify again against the new baseline")
    if deadline is not None:
        require(time.time() + 60 <= deadline, "Too late to promote within the authorized deadline")
    subprocess.run(["git", "push", "origin", f'{expected["candidate"]}:refs/heads/main'], check=True, timeout=30)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("verify", "promote"))
    parser.add_argument("project")
    parser.add_argument("baseline")
    parser.add_argument("candidate")
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--mode", choices=("product", "maintenance", "framework"), default="product")
    parser.add_argument("--deadline", type=int)
    args = parser.parse_args()
    contract, product, authority, receipt = inspect(args.project, args.baseline, args.candidate, args.mode)
    if args.action == "promote":
        promote(contract, receipt, args.receipt, args.deadline)
    else:
        expected = receipt.copy()
        try:
            verify(contract, product, authority, receipt)
        finally:
            args.receipt.write_text(json.dumps(receipt, indent=2))
        validate_receipt(contract, expected, receipt)


if __name__ == "__main__":
    main()

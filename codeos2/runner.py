"""Run a FreeHand session in a prepared VM and submit its commits for acceptance."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import shlex
import subprocess
import time

from .accept import call, git, inspect, require
from .budget import SECONDS
from .dashboard import record
from .watch import watch


def command(args, timeout=60, **kwargs):
    return subprocess.run(args, timeout=timeout, check=True, **kwargs)


def guest(vm, *args, **kwargs):
    return command(["ssh", "-o", "BatchMode=yes", "-o", "ForwardAgent=no", "--",
                    vm, shlex.join(args)], **kwargs)


def run(args):
    project = Path(args.project)
    contract = json.loads((project / "contract.json").read_text())
    base = git("rev-parse", "HEAD")
    require(base == git("ls-remote", "origin", "refs/heads/main").split()[0],
            "Start from current protected main")
    require(git("status", "--porcelain") == "", "Start with a clean dedicated host checkout")
    state = Path(".codeos2/session.json")
    state.parent.mkdir(mode=0o700, exist_ok=True)
    identity = {"project": str(project), "base": base, "vm": args.vm}
    if state.exists():
        session = json.loads(state.read_text())
        require(all(session[key] == value for key, value in identity.items()), "Pilot session identity changed")
    else:
        session = {**identity, "deadline": time.time() + SECONDS, "attempt": 0}
        state.write_text(json.dumps(session))
    record("direction", intent=contract["intent"], checks=", ".join(contract["checks"]), baseline=base)

    def remaining():
        seconds = session["deadline"] - time.time()
        if seconds < 1:
            raise TimeoutError("Pilot execution budget exhausted")
        return seconds

    feedback = session.get("feedback", "")
    while True:
        prompt = (
            f"Work in the supplied repository. Project: {project}. "
            f"Approved intent: {contract['intent']} Interface: {contract['interface']} "
            "Change only this project's product directory. Commit changes for independent verification. "
            + feedback
        )
        resume = ("-c",) if session["attempt"] else ()
        session["attempt"] += 1
        state.write_text(json.dumps(session))
        record("intelligence", status="FreeHand running", repair_attempts=session["attempt"] - 1,
               deadline=session["deadline"])
        # Stream classification only. Guest-provided contents do not enter the journal.
        invocation = shlex.join(["freehand", *resume, "-p", prompt, "--json"])
        with subprocess.Popen(
            ["timeout", str(remaining()), "ssh", "-o", "BatchMode=yes", "-o", "ForwardAgent=no",
             "--", args.vm, "cd " + shlex.quote(args.guest_repo) + " && exec " + invocation],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        ) as process:
            for line in process.stdout:
                try:
                    kind = json.loads(line).get("type")
                except (ValueError, AttributeError):
                    continue
                if isinstance(kind, str) and re.fullmatch(r"[a-z_]{1,48}", kind):
                    record("intelligence", source="FreeHand", activity=kind)
            require(process.wait() == 0, "FreeHand exited before submitting a candidate")
        diff = guest(args.vm, "git", "-C", args.guest_repo, "diff", "--binary", base, "HEAD",
                     capture_output=True, timeout=min(20, remaining())).stdout
        require(0 < len(diff) <= 2_000_000, "No usable candidate patch")
        try:
            command(["git", "apply", "--cached"], input=diff)
            tree = git("write-tree")
        finally:
            git("reset", "--mixed", base)
        candidate = git("commit-tree", tree, "-p", base, "-m", f"CodeOS2 candidate for {project}")
        # A tree rejected on this baseline cannot be retried under a new commit identity.
        require(tree != session.get("last_tree"), "FreeHand returned the same rejected tree")
        inspect(str(project), base, candidate, "product")
        branch = f"refs/heads/candidates/{candidate}"
        git("push", "origin", f"{candidate}:{branch}")
        command(["gh", "workflow", "run", "accept.yml", "--ref", "main",
                 "-f", f"project={project}", "-f", f"candidate={candidate}",
                 "-f", f"deadline={int(session['deadline'])}"])
        while True:
            runs = json.loads(call("gh", "run", "list", "--workflow", "accept.yml", "--branch", "main",
                                   "--json", "databaseId,displayTitle", "--limit", "30"))
            run_id = next((str(run["databaseId"]) for run in runs if run["displayTitle"] == f"Verify {candidate}"), None)
            if run_id:
                break
            time.sleep(min(2, remaining()))
        if watch(run_id, deadline=session["deadline"]):
            require(git("ls-remote", "origin", "refs/heads/main").split()[0] == candidate,
                    "The run completed without integrating the verified candidate")
            record("trust", status="DONE", candidate=candidate, source="GitHub main")
            return
        with TemporaryDirectory() as directory:
            command(["gh", "run", "download", run_id, "--pattern", "acceptance-*",
                     "--dir", directory], timeout=min(30, remaining()))
            receipts = list(Path(directory).rglob("receipt.json"))
            require(len(receipts) == 1, "The run did not produce an unambiguous receipt")
            receipt = json.loads(receipts[0].read_text())
        checks = [case for case, verdict in receipt["results"].items() if verdict == "fail"]
        require(checks, "Verification infrastructure or promotion needs operator attention")
        feedback = "Independent verification rejected these checks: " + ", ".join(checks)
        session.update(last_tree=tree, feedback=feedback)
        state.write_text(json.dumps(session))
        record("trust", status="NOT DONE", candidate=candidate, failures=", ".join(checks))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("project")
    parser.add_argument("vm", help="SSH host alias for the isolated pilot guest")
    parser.add_argument("guest_repo", help="Absolute path of the prepared guest checkout")
    args = parser.parse_args()
    try:
        run(args)
    except (OSError, ValueError, TimeoutError, subprocess.SubprocessError) as error:
        record("intelligence", status="NOT DONE", blocker=type(error).__name__)
        raise SystemExit(str(error))

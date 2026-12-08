"""Run a FreeHand session in a prepared VM and submit its commits for acceptance."""
import argparse
import fcntl
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import shlex
import subprocess
import time
from contextlib import ExitStack
from threading import Thread

from .accept import call, git, inspect, require, validate_receipt
from .budget import SECONDS, ledger
from .dashboard import ensure_dashboard, record
from .relay import server as relay_server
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


def run(args, prepare_model=None):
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
    if args.resume:
        session = json.loads(state.read_text())
        require(all(session[key] == value for key, value in identity.items()), "Pilot session identity changed")
        require(session["deadline"] == started + SECONDS, "Pilot ledger identity changed")
        candidate = session.get("pending", {}).get("candidate")
        require(remote in {base, candidate}, "The protected baseline advanced to a different candidate")
        if candidate:
            record("trust", source="Host recovery", status="Resuming existing hosted verification",
                   candidate=candidate, run_id=session["pending"].get("run_id"))
    else:
        session = {**identity, "deadline": started + SECONDS, "attempt": 0}
        save_session(state, session)
    record("direction", intent=contract["intent"], checks=", ".join(contract["checks"]), baseline=base)

    def remaining():
        seconds = session["deadline"] - time.time()
        if seconds < 1:
            raise TimeoutError("Pilot execution budget exhausted")
        return seconds

    feedback = session.get("feedback", "")
    while True:
        pending = session.get("pending")
        if pending is None:
            remaining()
            require(prepare_model is not None, "Start the model through the pilot runner")
            prepare_model()
            prompt = (
                f"Work in the supplied repository. Project: {project}. "
                f"Approved intent: {contract['intent']} Interface: {contract['interface']} "
                "Change only this project's product directory. Commit changes for independent verification. "
                + feedback
            )
            session_id = session.get("freehand_session")
            require(not session["attempt"] or session_id, "Recover the native FreeHand session identity before resuming")
            resume = ("--resume", session_id) if session_id else ()
            session["attempt"] += 1
            save_session(state, session)
            record("intelligence", source="Host runner", status="FreeHand running",
                   model_entry=getattr(args, "entry_point", "terminal"), resume=args.resume,
                   repair_attempts=session["attempt"] - 1,
                   deadline=session["deadline"])
            # Stream classification only. Guest-provided contents do not enter the journal.
            invocation = shlex.join(["flock", "-n", ".git/codeos2-execution.lock",
                                     "timeout", "--kill-after=5", str(remaining()),
                                     "/home/pilot/.local/bin/freehand", *resume, "-p", prompt, "--json"])
            with subprocess.Popen(
                ["timeout", str(remaining()), "ssh", "-o", "BatchMode=yes", "-o", "ForwardAgent=no",
                 "--", args.vm, "cd " + shlex.quote(args.guest_repo) + " && exec " + invocation],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            ) as process:
                for line in process.stdout:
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
            try:
                inspect(str(project), base, candidate, "product")
            except ValueError as error:
                record("trust", status="Rejected before hosted verification", candidate=candidate,
                       source="Host admission", reason=str(error))
                raise
            record("trust", status="Implemented candidate", candidate=candidate, source="Host Git admission")
            branch = f"refs/heads/candidates/{candidate}"
            git("push", "origin", f"{candidate}:{branch}")
            pending = {"candidate": candidate, "tree": tree}
            session["pending"] = pending
            save_session(state, session)
            command(["gh", "workflow", "run", "accept.yml", "--ref", "main",
                     "-f", f"project={project}", "-f", f"candidate={candidate}",
                     "-f", f"deadline={int(session['deadline'])}"], timeout=min(60, remaining()))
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
                time.sleep(min(2, remaining()))
            require(run_id, "Dispatch outcome is unclear. Resume after checking the hosted run")
            pending["run_id"] = run_id
            save_session(state, session)
        promoted = watch(run_id, deadline=session["deadline"], baseline=base)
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
        print(f"Dashboard: {ensure_dashboard()}", flush=True)

        # The owner creates this host-only prerequisite record after independently
        # demonstrating guest isolation and the hosted acceptance boundary.
        require((state / "live-approved-base").is_file(), "Live pilot preflight approval is missing")
        require((state / "live-approved-base").read_text().strip() == git("rev-parse", "HEAD"),
                "Live pilot preflight is for a different baseline")
        model_ready = False

        def prepare_model():
            nonlocal model_ready
            if model_ready:
                return
            check_git_identity()
            socket_path = (state / "relay.sock").resolve()
            socket_path.unlink(missing_ok=True)
            relay = relay_server(socket_path)
            stack.callback(socket_path.unlink, missing_ok=True)
            background(stack, relay)
            tunnel = subprocess.Popen(["ssh", "-NT", "-o", "BatchMode=yes", "-o", "ForwardAgent=no",
                                   "-o", "ExitOnForwardFailure=yes",
                                   "-R", f"127.0.0.1:8766:{socket_path}", "--", args.vm])
            stack.callback(stop_process, tunnel)
            guest(args.vm, "sh", "-c", "! sudo -n true 2>/dev/null && /home/pilot/.local/bin/freehand --version | grep -Fx 'freehand 0.1.3'")
            configuration = json.dumps({"provider": "openai-responses", "auth": "none",
                                        "api_base": "http://127.0.0.1:8766/v1", "model": relay.model})
            guest(args.vm, "python3", "-c",
                  "import sys; from pathlib import Path; p = Path.home() / '.freehand' / 'config.json'; "
                  "p.parent.mkdir(mode=0o700, exist_ok=True); p.write_text(sys.argv[1])",
                  configuration)
            guest(args.vm, "python3", "-c",
                  "import socket; socket.create_connection(('127.0.0.1', 8766), timeout=5).close()")
            require(tunnel.poll() is None, "Model tunnel could not start")
            model_ready = True

        run(args, prepare_model)


if __name__ == "__main__":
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

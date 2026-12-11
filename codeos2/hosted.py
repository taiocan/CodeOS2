"""Dispatch and reconcile a single hosted acceptance operation."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time

from . import budget, relay
from .accept import git, inspect, mandatory, require, validate_receipt
from .dashboard import record
from .watch import watch


def gh(*args, timeout=15):
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True,
                          timeout=timeout).stdout.strip()


def reconcile(operation):
    key = f'hosted:{operation["identity"]}'
    ended = operation.get("ended")
    phase = "open" if ended is None else "close"
    budget.reconcile_interval(f"{key}:{phase}", key, operation["intent"], ended)


def dispatch(project, candidate, baseline, persist):
    now = time.time()
    authorization = budget.snapshot()
    cutoff = int(now + relay.time_left(authorization))
    if cutoff <= now:
        raise TimeoutError("Pilot execution budget exhausted")
    workflow = git("rev-parse", f"{baseline}:.github/workflows/accept.yml")
    identity = hashlib.sha256(json.dumps([
        candidate, baseline, workflow,
        [authorization["started"], authorization["expiry"], [budget.CAP, budget.SECONDS], cutoff],
    ]).encode()).hexdigest()
    operation = {"identity": identity, "project": project, "candidate": candidate,
                 "baseline": baseline, "cutoff": cutoff, "intent": now}
    persist(operation)
    reconcile(operation)
    git("push", "origin", f"{candidate}:refs/heads/candidates/{candidate}")
    try:
        gh("workflow", "run", "accept.yml", "--ref", "main", "-f", f"project={project}",
           "-f", f"candidate={candidate}", "-f", f"deadline={cutoff}", "-f", f"dispatch={identity}",
           timeout=60)
    except (OSError, subprocess.SubprocessError):
        # A failed client call does not establish that GitHub did not dispatch.
        pass
    return operation


def discover(operation):
    prefix = f'Verify {operation["candidate"]}'
    title = f'{prefix} {operation["identity"]}'
    endpoint = ("repos/{owner}/{repo}/actions/workflows/accept.yml/runs"
                f'?branch=main&event=workflow_dispatch&head_sha={operation["baseline"]}&per_page=100')
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        runs = json.loads(gh("api", endpoint))["workflow_runs"]
        matches = [run for run in runs if run["display_title"].startswith(prefix)]
        if matches:
            require(len(matches) == 1 and matches[0]["display_title"] == title,
                    "Ambiguous hosted runs for the candidate")
            return str(matches[0]["id"])
        time.sleep(2)
    raise ValueError("Dispatch outcome is unclear. Resume after checking the hosted run")


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def resume(operation, persist):
    require(operation.get("identity"), "Legacy hosted operation has no dispatch identity")
    reconcile(operation)
    run_id = operation.get("run_id")
    if run_id is None:
        run_id = operation["run_id"] = discover(operation)
        persist(operation)
    candidate, baseline, cutoff = operation["candidate"], operation["baseline"], operation["cutoff"]
    if "ended" not in operation:
        try:
            watch(run_id, deadline=cutoff, baseline=baseline)
        except TimeoutError:
            try:
                gh("run", "cancel", run_id)
            except (OSError, subprocess.SubprocessError):
                pass  # The run may already have completed.
            watch(run_id, deadline=time.time() + 120, baseline=baseline)
        result = json.loads(gh("run", "view", run_id, "--json", "status,conclusion,updatedAt"))
        if result["status"] != "completed":
            raise TimeoutError("Hosted run completion is unconfirmed")
        operation.update(ended=max(operation["intent"], timestamp(result["updatedAt"])),
                         conclusion=result["conclusion"])
        persist(operation)
        reconcile(operation)

    with TemporaryDirectory() as directory:
        try:
            gh("run", "download", run_id, "--pattern", "acceptance-*", "--dir", directory, timeout=30)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("Could not download the hosted receipt") from error
        receipts = list(Path(directory).rglob("receipt.json"))
        require(len(receipts) == 1, "The run did not produce an unambiguous receipt")
        receipt = json.loads(receipts[0].read_text())

    contract, _, _, expected = inspect(operation["project"], baseline, candidate, "product")
    results = receipt["results"]
    if all(result == "pass" for result in results.values()):
        validate_receipt(contract, expected, receipt)
        require(operation["conclusion"] == "success", "Verification passed. Promotion needs operator attention")
        require(git("ls-remote", "origin", "refs/heads/main").split()[:1] == [candidate],
                "The run completed without integrating the verified candidate")
        activity = json.loads(gh("api", "repos/{owner}/{repo}/activity"
                                 "?ref=refs/heads/main&activity_type=push&per_page=100"))
        promoted = min((timestamp(entry["timestamp"]) for entry in activity
                        if entry.get("after") == candidate and entry.get("timestamp")), default=None)
        require(promoted is not None, "Could not establish when the candidate was promoted")
        if promoted > cutoff:
            record("trust", status="Authorization incident", source="GitHub main", candidate=candidate, run_id=run_id)
            raise ValueError("The candidate was promoted after the authorized cutoff")
        evidence = gh("run", "view", run_id, "--json", "url", "--jq", ".url")
        record("trust", status="Independently verified", candidate=candidate, source="GitHub Actions",
               run_id=run_id, evidence=evidence)
        record("trust", status="Integrated", candidate=candidate, source="GitHub main", run_id=run_id)
        return None

    require(operation["conclusion"] != "success", "Hosted result conflicts with the failed receipt")
    require({key: value for key, value in receipt.items() if key != "results"} ==
            {key: value for key, value in expected.items() if key != "results"},
            "Rejected receipt is for different acceptance inputs")
    require(set(results) == {f"approved/{case}" for case in mandatory(contract, "product")}
            and set(results.values()) <= {"pass", "fail"}, "Rejected receipt is missing mandatory results")
    failures = ", ".join(case for case, verdict in results.items() if verdict == "fail")
    require(failures, "Verification infrastructure or promotion needs operator attention")
    record("trust", status="Rejected by hosted verification", source="GitHub Actions", candidate=candidate,
           run_id=run_id, failures=failures, verdict="fail")
    return "Independent verification rejected these checks: " + failures

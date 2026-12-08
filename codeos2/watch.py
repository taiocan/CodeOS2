"""Mirror a specific GitHub Actions run into the local dashboard."""
import argparse
import json
import subprocess
import time

from .dashboard import record


def watch(run, deadline=None, baseline=None):
    previous = None
    while True:
        reply = subprocess.run(
            ["gh", "run", "view", run, "--json", "status,conclusion,jobs,headSha,url"],
            capture_output=True, timeout=15, check=True, text=True,
        )
        result = json.loads(reply.stdout)
        if baseline is not None and result["headSha"] != baseline:
            raise ValueError("Hosted run is for a different baseline")
        jobs = ", ".join(f'{job["name"]} {job["conclusion"] or job["status"]}' for job in result["jobs"])
        current = (result["status"], result["conclusion"], jobs)
        if current != previous:
            record("trust", source="GitHub Actions", status=current[0], conclusion=current[1],
                   jobs=jobs, run=result["url"])
            previous = current
        if result["status"] == "completed":
            return result["conclusion"] == "success"
        if deadline is not None and time.time() >= deadline:
            raise TimeoutError("Pilot execution budget exhausted while observing GitHub")
        time.sleep(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run")
    args = parser.parse_args()
    raise SystemExit(0 if watch(args.run) else 1)

"""Maintainer entry point for a pinned, host-held objective."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

from ..accept import call, require, sha
from ..runner import interrupted, start
from . import Objective, TRUSTED_PACKAGE, VM, directory, exclusive, helper_environment
from .guest import awake, boot, clear
from .verify import verify


@contextmanager
def guest_lock(objective):
    require((objective.guest / "restricted").is_file(), "Set up the restricted guest first")
    with exclusive(objective.guest / "setup.lock"):
        yield


def worker(root, path, step, *arguments):
    objective = Objective(root, path).load()

    @contextmanager
    def verification_guest():
        with guest_lock(objective), awake(objective) as remaining:
            yield remaining

    if step == "verify":
        mode, candidate = arguments
        feedback = verify(objective, mode, candidate, objective.seconds, awake=verification_guest)
        if feedback:
            print(feedback[:4000] if mode == "all" else feedback[-4000:])
        elif mode == "all":
            print("Verification result: pass")
            if objective.omission:
                print("Guest checks not applicable: " + objective.omission["justification"])
        else:
            print((objective.path / "evidence" / candidate / f"{mode}.log").read_text().rstrip())
        return int(feedback is not None)
    if step == "run":
        require(not objective.verification_candidate, "Cannot run under a verification authorization")
    with guest_lock(objective):
        if step == "run":
            with directory(objective.checkout):
                start(SimpleNamespace(project=objective.path, vm=VM, _objective=objective,
                                      entry_point="terminal", resume=arguments == ("--resume",),
                                      guest_repo=objective.guest_repo))
        else:
            {"boot": boot, "clear": clear}[step](objective)
    return 0


def main():
    parser = argparse.ArgumentParser()
    steps = parser.add_subparsers(dest="step", required=True)
    for step in ("pin", "open", "boot", "clear", "run", "verify", "close"):
        command = steps.add_parser(step)
        command.add_argument("directory", type=Path, metavar="DIRECTORY")
        if step == "run":
            command.add_argument("--resume", action="store_true")
        if step == "verify":
            command.add_argument("mode", choices=("offline", "guest", "all"))
            command.add_argument("candidate", metavar="CANDIDATE")
    args = parser.parse_args()
    root = Path.cwd()
    require(Path(call("git", "rev-parse", "--show-toplevel", env=helper_environment())).resolve() == root,
            "Invoke the objective mechanism from the repository root")
    objective = Objective(root, args.directory)
    with exclusive(objective.path) as lock:
        if args.step in ("pin", "open"):
            getattr(objective, args.step)()
            return 0
        objective.load(active=args.step != "close")
        if args.step == "close":
            objective.close()
            return 0
        if args.step == "run":
            require(not objective.verification_candidate, "Cannot run under a verification authorization")
        arguments = ([args.mode, sha(args.candidate)] if args.step == "verify" else
                     ["--resume"] if args.step == "run" and args.resume else [])
        # Use the maintainer's mechanism, not code from the baseline or candidate.
        # The child reads its budget settings before importing the runner.
        trusted = TRUSTED_PACKAGE.parent
        env = objective.runner_environment()
        if args.step != "run":
            env = helper_environment(env)
        code = ("import sys; sys.path.insert(0, sys.argv.pop(1)); "
                "from codeos2.objective.__main__ import entry, worker; "
                "sys.exit(entry(worker, *sys.argv[1:]))")
        with subprocess.Popen([sys.executable, "-I", "-B", "-c", code, str(trusted), str(root),
                               str(objective.path), args.step, *arguments], env=env, pass_fds=(lock,)) as child:
            try:
                return child.wait()
            except (KeyboardInterrupt, SystemExit):
                if child.poll() is None:
                    child.terminate()
                    child.wait()
                raise


def entry(function, *args):
    signal.signal(signal.SIGTERM, interrupted)
    try:
        return function(*args)
    except (OSError, ValueError, TimeoutError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stdout if "verify" in args or sys.argv[1:2] == ["verify"] else sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(entry(main))

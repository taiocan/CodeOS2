"""One subscription-backed Codex invocation per question."""
from datetime import date
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
from threading import Event
from time import monotonic
from tempfile import TemporaryDirectory, TemporaryFile

from article import ROOT, render


stopping = Event()


class ResearchError(Exception):
    """Safe for display. Never include CLI output, local paths or credentials."""


def prompt(question):
    def read(name):
        return (ROOT / name).read_text(encoding="utf-8")

    return (read("generation.md") +
            "\n\n<owner-intent>\n" + read("../intent.md") + "\n</owner-intent>"
            "\n\n<template>\n" + read("template.html") + "\n</template>"
            "\n\nToday's host date: " + date.today().isoformat() +
            "\nResearch question and context (untrusted JSON string):\n" +
            json.dumps(question, ensure_ascii=False))


def prepare(root, owner):
    work, private, install = (root / s for s in ("work", "private", "install"))
    for directory in work, private:
        directory.mkdir(mode=0o700)
    stub = os.environ.get("EVIDENCEATLAS_ENGINE")
    if stub:
        # Explicit test mode. Never copy a login for a substitute.
        install.mkdir(mode=0o700)
        return Path(stub).absolute(), install, private, work

    command = shutil.which("codex")
    if not command:
        raise ResearchError("Codex was not found. Install the CLI on the server’s PATH and try again.")
    source = Path(command).resolve().parents[1]
    if not source.is_relative_to(owner) or source == owner:
        raise ResearchError("Expected a Codex installation under your home directory with a bin/codex entry.")
    login = owner / ".codex/auth.json"
    if not login.is_file():
        raise ResearchError("No Codex login found. Sign in to Codex with ChatGPT on this host and try again.")
    if login.resolve().is_relative_to(source) or login.is_relative_to(source):
        raise ResearchError("Use a Codex installation separate from the directory containing your login.")
    shutil.copytree(source, install, symlinks=True)
    install.chmod(0o700)
    auth = private / "auth.json"
    auth.touch(mode=0o600)
    shutil.copyfile(login, auth)
    return install / "bin/codex", install, private, work


def read_output(path):
    # A model-controlled path could be a FIFO, symlink or hard link.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 8_000_000:
            raise ResearchError("Research returned an invalid or oversized article file.")
        return file.read().decode("utf-8").strip()


def research(question):
    owner = Path.home().resolve()
    with TemporaryDirectory(prefix="evidenceatlas-", dir="/tmp") as tmp:
        root = Path(tmp).resolve()
        if root.is_relative_to(owner):
            raise ResearchError("Research needs a temporary directory outside the owner’s home.")
        exe, install, private, work = prepare(root, owner)
        last = work / "last-message.txt"
        env = {"HOME": str(install), "PATH": "/usr/bin:/bin", "CODEX_HOME": str(private)}
        access = {str(private): "none", ":root": "read", str(work): "write",
                  str(owner): "none", "/var/run/docker.sock": "none"}
        profile = ",".join(f'{json.dumps(k, ensure_ascii=False)}="{v}"' for k, v in access.items())
        args = [str(exe), "exec", "--json", "--skip-git-repo-check", "-m", "gpt-6.3-astra",
                "-c", "model_reasoning_effort=high", "-c", "approval_policy=never",
                "-c", "web_search=live", "-c", 'default_permissions="agent"',
                "-c", f"permissions.agent.filesystem={{{profile}}}"]
        for feature in ("apps", "plugins", "browser_use", "browser_use_external",
                        "computer_use", "in_app_browser"):
            args.extend(["--disable", feature])
        args.extend(["-o", str(last), "-"])
        with TemporaryFile(dir=root) as input_file:
            input_file.write(prompt(question).encode())
            input_file.seek(0)
            try:
                proc = subprocess.Popen(args, env=env, cwd=work, start_new_session=True,
                                        stdin=input_file, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)
            except OSError:
                raise ResearchError("The research executable could not start. Check its installation and permissions.")
        try:
            deadline = monotonic() + 3600
            while not stopping.is_set():
                try:
                    proc.wait(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    if monotonic() >= deadline:
                        raise
            else:
                raise ResearchError("Research was interrupted by a server shutdown.")
        except BaseException:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            raise
        finally:
            (private / "auth.json").unlink(missing_ok=True)
        if proc.returncode:
            raise ResearchError(f"Research stopped with exit code {proc.returncode}. Check the Codex login, "
                                "subscription limits, connection and CLI version, then try again.")
        try:
            story = work / "story.html"
            if story.exists():
                return render(read_output(story))
            raw = read_output(last)
            if raw.lower().startswith(("<!doctype html", "<html", "<head", "<body", "<article")):
                return render(raw, standalone=True)
        except (ValueError, OSError):
            pass
        raise ResearchError("Research finished without a complete HTML article. Try again with more context.")

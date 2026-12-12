"""Charged guest transitions for a framework authorization."""
from contextlib import contextmanager
import hashlib
import os
import shlex
import subprocess
from tempfile import NamedTemporaryFile
import time

from ..accept import require
from ..runner import remaining_time
from ..vm import GuestActivity, GuestUncertain, launch
from . import directory, helper_environment


def ssh(objective, *args, **kwargs):
    return subprocess.run(["ssh", "-F", "/dev/null", "-p", "2226", "-i", str(objective.key),
                           "-oIdentitiesOnly=yes", "-oBatchMode=yes", "-oForwardAgent=no",
                           "-oStrictHostKeyChecking=yes", "-oGlobalKnownHostsFile=/dev/null",
                           "-oUserKnownHostsFile=" + str(objective.guest / "known_hosts"),
                           "-oConnectTimeout=3", "pilot@127.0.0.1", shlex.join(args)],
                          check=True, timeout=min(remaining_time(), kwargs.pop("timeout", 120)),
                          env=helper_environment(kwargs.pop("env", None)), **kwargs)


@contextmanager
def awake(objective):
    with directory(objective.checkout):
        activity = GuestActivity(objective.guest / "qemu.pid", time.time())
        try:
            activity.discover()
            activity.resume()
            yield remaining_time()
        finally:
            activity.suspend()


def boot(objective):
    state = objective.guest
    require((state / "restricted").is_file(), "Set up the restricted guest first")
    with directory(objective.checkout):
        activity = GuestActivity(state / "qemu.pid", time.time())
        try:
            try:
                activity.discover()
            except GuestUncertain:
                # Discover reconciles a previous process from another boot.
                require(activity.identity is None, "Previous guest activity is not settled")
                require(not (state / "qemu.pid").exists(),
                        "Check that the guest is gone and remove the stale QEMU pidfile before booting")
                activity.start_guest(lambda: launch(state, restricted=True, timeout=min(30, remaining_time())))
            activity.resume()
            while True:
                try:
                    ssh(objective, "sh", "-ec", "test -f /var/lib/codeos2-provisioned && "
                        "! sudo -n true 2>/dev/null && ~/.local/bin/freehand --version | grep -Fx 'freehand 0.1.3'",
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                    return
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                    remaining_time()
                    time.sleep(0.25)
        finally:
            activity.suspend()


# Select only top-level non-baseline home entries and pilot-owned temp entries.
# GNU tar neither follows symlinks nor treats any selected name as an option.
ARCHIVE = r'''
import hashlib, os, shutil, subprocess, sys, tempfile
from pathlib import Path
home = Path.home()
keep = {'.bash_history', '.bash_logout', '.bashrc', '.profile', '.cache', '.config', '.local', '.ssh'}
paths = {p for p in home.iterdir() if p.name not in keep}
for directory in {'/tmp', '/var/tmp', os.environ.get('TMPDIR') or '/tmp'}:
    directory = Path(directory).resolve()
    if directory == home or home in directory.parents:
        # Preserve baseline home directories even if TMPDIR points inside one.
        continue
    paths.update(p for p in directory.iterdir() if p.lstat().st_uid == os.getuid())
paths = sorted(p for p in paths if not paths.intersection(p.parents))
with tempfile.TemporaryFile(dir='/tmp') as stream:
    subprocess.run(['tar', '--sort=name', '-cf', '-', '-C', '/', '--null', '-T', '-'],
                   input=b''.join(os.fsencode(p.relative_to('/')) + b'\0' for p in paths),
                   stdout=stream, check=True)
    stream.seek(0)
    digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    if len(sys.argv) == 1:
        print(digest, file=sys.stderr, flush=True)
        stream.seek(0)
        shutil.copyfileobj(stream, sys.stdout.buffer)
    elif digest != sys.argv[1]:
        sys.exit('Guest material changed after it was archived; nothing removed')
    else:
        for p in paths:
            if p.is_symlink() or not p.is_dir():
                p.unlink()
            else:
                shutil.rmtree(p)
'''


def clear(objective):
    archive = objective.path / "guest-before.tar"
    require(not archive.exists() and not archive.is_symlink(), "Guest archive already exists")
    with NamedTemporaryFile(dir=objective.path) as temporary:
        with awake(objective):
            guest = ssh(objective, "python3", "-B", "-c", ARCHIVE, stdout=temporary,
                        stderr=subprocess.PIPE)
        # Confirm the stream against the guest's digest while the VM is suspended.
        temporary.seek(0)
        digest = hashlib.file_digest(temporary, "sha256").hexdigest()
        require(guest.stderr.decode(errors="replace").splitlines()[-1:] == [digest],
                "Guest archive checksum mismatch; nothing removed")
        os.fsync(temporary.fileno())
        os.link(temporary.name, archive)
        fd = os.open(objective.path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        with awake(objective):
            ssh(objective, "python3", "-B", "-c", ARCHIVE, digest)

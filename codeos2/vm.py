"""Supervise QEMU and account for guest activity."""
from contextlib import closing
import os
from pathlib import Path
from select import poll
import signal
from threading import RLock, Timer
import time
from uuid import uuid4

from .accept import require
from .budget import reconcile_interval, snapshot
from .dashboard import connect
from .relay import time_left


class GuestUncertain(ValueError):
    pass


def proc_stat(path):
    # The parenthesized comm field can itself contain spaces and parentheses.
    return path.read_text().rsplit(") ", 1)[1].split()


def lock_holder(pidfile):
    def inode():
        stat = pidfile.stat()
        return os.major(stat.st_dev), os.minor(stat.st_dev), stat.st_ino

    expected = inode()
    owners = set()
    for line in Path("/proc/locks").read_text().splitlines():
        fields = line.split()
        if fields[1:4] == ["POSIX", "ADVISORY", "WRITE"]:
            major, minor, number = fields[5].split(":")
            if (int(major, 16), int(minor, 16), int(number)) == expected:
                owners.add(int(fields[4]))
    if len(owners) != 1 or inode() != expected:
        raise GuestUncertain("No unique POSIX lock holder for the QEMU pidfile")
    return owners.pop()


def threads_stopped(pid):
    tasks = Path(f"/proc/{pid}/task")
    threads = list(tasks.iterdir())
    return bool(threads) and all(proc_stat(thread / "stat")[0] in ("T", "Z", "X") for thread in threads) and (
        set(threads) == set(tasks.iterdir()))


class GuestActivity:
    """Account for QEMU activity independently of FreeHand attempt termination."""

    def __init__(self, pidfile, observed):
        self.pidfile = pidfile.resolve()
        self.observed = observed
        self.boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        self.guard = RLock()
        self.timer = self.identity = self.interval = self.startup = None

    def identify(self):
        try:
            pid = lock_holder(self.pidfile)
            proc = Path(f"/proc/{pid}")
            argv = (proc / "cmdline").read_bytes().split(b"\0")
            name = os.path.basename(argv[0])
            if (not (name.startswith(b"qemu-system-") or name == b"qemu-kvm")
                    or os.fsencode(self.pidfile) not in argv[1:]):
                raise GuestUncertain("QEMU pidfile lock is held by another process")
            return f"qemu:{self.boot}:{pid}:{proc_stat(proc / 'stat')[19]}"
        except OSError as error:
            raise GuestUncertain("Cannot identify the QEMU pidfile lock holder") from error

    def gone(self):
        _, boot, pid, ticks = self.identity.split(":")
        if boot != self.boot:
            return True
        try:
            stat = proc_stat(Path(f"/proc/{pid}/stat"))
        except FileNotFoundError:
            return True
        return stat[19] != ticks or stat[0] in ("Z", "X")

    def open(self, started):
        observation = uuid4().hex
        state = reconcile_interval(observation, self.identity, started, None)
        self.interval = observation, self.identity, started
        return state

    def close(self):
        if self.interval is not None:
            observation, identity, started = self.interval
            reconcile_interval(observation + ":stop", identity, started, time.time())
            self.interval = None

    def discover(self):
        with self.guard, closing(connect()) as db:
            require(not db.execute("SELECT 1 FROM intervals WHERE operation_id GLOB 'codeos2-*' "
                                   "AND ended_at IS NULL LIMIT 1").fetchone(),
                    "Unreconciled legacy attempt interval")
            startups = db.execute("SELECT observation_id, operation_id, started_at FROM intervals "
                                  "WHERE operation_id GLOB 'qemu-start:*' AND ended_at IS NULL").fetchall()
            recover = [row for row in startups if row[0] != self.startup]
            for observation, operation, started in recover:
                if operation != f"qemu-start:{self.boot}":
                    reconcile_interval(observation + ":stop", operation, started, time.time())
            rows = db.execute("SELECT observation_id, operation_id, started_at FROM intervals "
                              "WHERE operation_id GLOB 'qemu:*' AND ended_at IS NULL").fetchall()
            require(len(rows) <= 1, "Multiple unreconciled QEMU intervals")
            if rows:
                self.interval = rows[0]
                self.identity = self.interval[1]
                if self.gone():
                    self.close()
                    self.identity = None
                    raise GuestUncertain("The previous QEMU process exited; retry with the prepared guest")
            identity = self.identify()
            if self.identity is not None and self.identity != identity:
                raise GuestUncertain("The original QEMU process is not the pidfile lock holder")
            self.identity = identity
            for observation, operation, started in recover:
                if operation == f"qemu-start:{self.boot}":
                    # Confirm suspension before settling an interrupted startup.
                    self.suspend()
                    reconcile_interval(observation + ":stop", operation, started, time.time())
            try:
                stopped = threads_stopped(int(identity.split(":")[2]))
            except FileNotFoundError:
                stopped = False  # Charge until exit or suspension is confirmed.
            if stopped:
                self.suspend()
            else:
                state = snapshot() if self.interval else self.open(self.observed)
                seconds = time_left(state)
                if seconds <= 0:
                    self.suspend()
                else:
                    self.arm(seconds)

    def start_guest(self, launch_guest):
        """Charge the startup window before QEMU has a pidfile identity."""
        started = time.time()
        observation = uuid4().hex
        operation = f"qemu-start:{self.boot}"
        self.startup = observation
        reconcile_interval(observation, operation, started, None)
        try:
            try:
                launch_guest()
            finally:
                if self.pidfile.exists():
                    self.observed = started
                    self.discover()
        finally:
            self.startup = None
            # A known QEMU process is now tracked by its own interval, or stopped.
            if self.identity is not None or not self.pidfile.exists():
                reconcile_interval(observation + ":stop", operation, started, time.time())

    def arm(self, seconds):
        if self.timer is None:
            self.timer = Timer(max(0, seconds), self.cutoff, args=(self.interval,))
            self.timer.daemon = True
            self.timer.start()

    def cutoff(self, interval):
        with self.guard:
            if self.interval == interval:
                self.suspend()

    def signal(self, signum):
        """Return a pidfd for the signaled process, or None on confirmed exit."""
        if self.gone():
            return None
        pid = int(self.identity.split(":")[2])
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            return None
        try:
            if self.identify() != self.identity:
                raise GuestUncertain("QEMU pidfile identity changed")
            signal.pidfd_send_signal(fd, signum)
            return fd
        except BaseException as error:
            os.close(fd)
            if isinstance(error, ProcessLookupError) or self.gone():
                return None
            raise

    def resume(self):
        with self.guard:
            if self.identity is None:
                raise GuestUncertain("No confirmed QEMU process to resume")
            seconds = time_left(snapshot())
            if seconds <= 0:
                raise TimeoutError("Pilot execution budget exhausted")
            if self.interval is None:
                seconds = time_left(self.open(time.time()))
            if seconds <= 0:
                raise TimeoutError("Pilot execution budget exhausted")
            self.arm(seconds)
            fd = self.signal(signal.SIGCONT)
            if fd is None:
                self.close()
                raise GuestUncertain("QEMU process exited")
            os.close(fd)

    def suspend(self):
        with self.guard:
            if self.timer is not None:
                self.timer.cancel()
                self.timer = None
            if self.identity is None:
                return
            fd = self.signal(signal.SIGSTOP)
            if fd is not None:
                try:
                    pid = int(self.identity.split(":")[2])
                    exited = poll()
                    exited.register(fd)
                    until = time.monotonic() + 5
                    while not exited.poll(0):
                        try:
                            if threads_stopped(pid):
                                break
                        except FileNotFoundError:
                            pass
                        if time.monotonic() >= until:
                            raise GuestUncertain("QEMU suspension is unconfirmed")
                        time.sleep(0.01)
                finally:
                    os.close(fd)
            self.close()


def launch(state, *, restricted, timeout=30):
    """Use the same QEMU hardware and SSH endpoint for setup and restart."""
    import subprocess

    state = Path(state).resolve()
    subprocess.run([
        "qemu-system-x86_64", "-enable-kvm", "-m", "4096", "-smp", "2",
        "-display", "none", "-daemonize", "-pidfile", str(state / "qemu.pid"),
        "-drive", f"file={state / 'disk.qcow2'},if=virtio",
        "-drive", f"file={state / 'seed.iso'},format=raw,media=cdrom,readonly=on",
        "-nic", "user,model=virtio-net-pci,restrict=" + ("on" if restricted else "off")
        + ",hostfwd=tcp:127.0.0.1:2226-:22",
        "-serial", f"file:{state / 'console.log'}",
    ], check=True, timeout=timeout)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("state")
    parser.add_argument("restrict", choices=("on", "off"))
    args = parser.parse_args()
    launch(args.state, restricted=args.restrict == "on")

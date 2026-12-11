"""The host stops the guest when authorization ends, whatever the session is doing."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

from codeos2 import budget

_spec = importlib.util.spec_from_file_location("vm_fixture", Path(__file__).with_name("test_b1_vm_accounting.py"))
fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fixture)


class HostLimitTests(unittest.TestCase):
    setUp = fixture.VmAccountingTests.setUp
    process = fixture.VmAccountingTests.process
    wait = fixture.VmAccountingTests.wait
    suspend = fixture.VmAccountingTests.suspend
    start = fixture.VmAccountingTests.start
    charging = fixture.VmAccountingTests.charging

    def beats(self):
        return len(Path(f"{self.pidfile}.beats").read_text().splitlines())

    def spend_active(self, seconds):
        now = time.time()
        budget.reconcile_interval("earlier", "earlier", now - seconds - 10, now - 10)

    def attempt(self, body):
        try:
            self.start(body)
        except (OSError, ValueError, TimeoutError):
            pass

    def test_guest_is_suspended_at_the_limit_while_the_session_still_runs(self):
        for limit in ("active", "expiry"):
            with self.subTest(limit=limit):
                self.doCleanups()
                self.setUp()
                begin = time.time()
                budget.ledger(initialize=True, durable=True, expiry=begin + 2 if limit == "expiry" else None)
                if limit == "active":
                    self.spend_active(budget.SECONDS - 2)
                self.suspend()
                seen = []

                def stuck(*args):
                    try:
                        time.sleep(0.5)
                        seen.append(fixture.state(self.vm.pid))
                        time.sleep(2.7)
                    finally:  # The host may also interrupt the session itself.
                        seen.append(fixture.state(self.vm.pid))
                        seen.append(self.charging())

                self.attempt(stuck)
                self.assertNotEqual(seen[0], "T")
                self.assertEqual(seen[1:], ["T", False])
                self.assertEqual(fixture.state(self.vm.pid), "T")
                if limit == "active":
                    self.assertLess(budget.snapshot()["active"], budget.SECONDS + 0.5)

    def test_exhausted_authorization_never_resumes_the_guest(self):
        budget.ledger(initialize=True, durable=True)
        self.spend_active(budget.SECONDS)
        self.suspend()
        before, active = self.beats(), budget.snapshot()["active"]
        self.attempt(lambda *args: time.sleep(0.2))
        self.assertLessEqual(self.beats() - before, 1)
        self.assertEqual(budget.snapshot()["active"], active)
        self.assertEqual(fixture.state(self.vm.pid), "T")


class AllowanceTests(unittest.TestCase):
    def limits(self, **settings):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("CODEOS2_")}
        return subprocess.run([sys.executable, "-B", "-c", "from codeos2 import budget, relay, runner; "
                               "print(budget.CAP, budget.SECONDS, relay.CAP, relay.SECONDS, runner.SECONDS)"],
                              env={**environment, **settings}, capture_output=True, text=True)

    def test_host_can_lower_but_not_raise_the_allowance(self):
        self.assertEqual(self.limits().stdout.split(), ["25000000", "7200", "25000000", "7200", "7200"])
        self.assertEqual(self.limits(CODEOS2_BUDGET_CAP="8000000", CODEOS2_ACTIVE_SECONDS="2700").stdout.split(),
                         ["8000000", "2700", "8000000", "2700", "2700"])
        for name, value in (("CODEOS2_BUDGET_CAP", "25000001"), ("CODEOS2_ACTIVE_SECONDS", "7201"),
                            ("CODEOS2_BUDGET_CAP", "0"), ("CODEOS2_ACTIVE_SECONDS", "-1"),
                            ("CODEOS2_BUDGET_CAP", "x")):
            with self.subTest(name=name, value=value):
                self.assertNotEqual(self.limits(**{name: value}).returncode, 0)

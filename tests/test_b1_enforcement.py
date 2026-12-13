"""Independent B1 production relay regressions."""
import http.client
import json
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import URLError

from codeos2 import budget, relay
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal


class ResourceEnforcementTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.database = self.root / "events.sqlite3"
        self.enterContext(patch(f"{JOURNAL}.DATABASE", self.database))

    def relay_attempt(self, exhausted):
        path = self.root / "relay.sock"

        class UnixHTTP(http.client.HTTPConnection):
            def connect(self):
                self.sock = socket.socket(socket.AF_UNIX)
                self.sock.connect(str(path))

        budget.ledger(initialize=True, durable=True)
        if exhausted == "time":
            now = budget.snapshot()["started"]
            budget.reconcile_interval("fixture", "fixture", now - budget.SECONDS, now)
        if exhausted == "spend":
            budget.reserve(budget.CAP - relay.REQUEST_CAP + 1)
        opening = budget.snapshot()["spend"]
        settings = {"CODEOS2_MODEL": relay.MODEL, "OPENAI_API_KEY": "fixture",
                    "CODEOS2_OUTPUT_TOKEN_CAP": str(relay.OUTPUT_CAP),
                    "CODEOS2_REQUEST_COST_CAP": str(relay.REQUEST_CAP)}
        with patch.dict(os.environ, settings), patch.object(relay, "build_opener") as upstream:
            def provider(*args, **kwargs):
                self.assertEqual(budget.snapshot()["spend"], opening + relay.REQUEST_CAP)
                raise URLError("Provider usage unavailable")
            upstream.return_value.open.side_effect = provider
            with relay.server(path) as server:
                thread = Thread(target=server.serve_forever)
                thread.start()
                try:
                    client = UnixHTTP("localhost", timeout=5)
                    try:
                        client.request("POST", "/v1/responses", json.dumps({
                            "model": relay.MODEL, "stream": True, "input": "fixture",
                        }))
                        response = client.getresponse()
                        response.read()
                        failures = (response.status, upstream.called, budget.snapshot()["spend"])
                        if exhausted:
                            self.assertEqual(failures, (429, False, opening))
                        else:
                            self.assertEqual(failures, (502, True, opening + relay.REQUEST_CAP))
                    finally:
                        client.close()
                finally:
                    server.shutdown()
                    thread.join()

    def test_exhausted_active_allowance_blocks_provider(self):
        self.relay_attempt("time")

    def test_insufficient_model_budget_blocks_provider(self):
        self.relay_attempt("spend")

    def test_provider_failure_retains_the_committed_reservation(self):
        self.relay_attempt(None)

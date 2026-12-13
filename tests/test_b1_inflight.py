"""Independent production relay probe with a blocked upstream request."""
import http.client
import json
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch
from urllib.error import URLError

from codeos2 import budget, relay
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal


class InFlightTests(unittest.TestCase):
    def test_inflight_reservation_excludes_competitor_and_survives_disconnect(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "relay.sock"

            class UnixHTTP(http.client.HTTPConnection):
                def connect(self):
                    self.sock = socket.socket(socket.AF_UNIX)
                    self.sock.settimeout(4)
                    self.sock.connect(str(path))

            settings = {"CODEOS2_MODEL": relay.MODEL, "OPENAI_API_KEY": "fixture",
                        "CODEOS2_OUTPUT_TOKEN_CAP": str(relay.OUTPUT_CAP),
                        "CODEOS2_REQUEST_COST_CAP": str(relay.REQUEST_CAP)}
            with patch(f"{JOURNAL}.DATABASE", root / "events.sqlite3"), patch.dict(os.environ, settings):
                budget.ledger(initialize=True, durable=True)
                opening = budget.CAP - relay.REQUEST_CAP
                budget.reserve(opening)
                entered, release, completed = Event(), Event(), Event()

                def provider(*args, **kwargs):
                    entered.set()
                    release.wait(5)
                    completed.set()
                    raise URLError("Interrupted upstream; usage unknown")

                with patch.object(relay, "build_opener") as upstream, relay.server(path) as server:
                    upstream.return_value.open.side_effect = provider
                    thread = Thread(target=server.serve_forever)
                    thread.start()
                    first = UnixHTTP("localhost", timeout=4)
                    second = UnixHTTP("localhost", timeout=4)
                    request = json.dumps({"model": relay.MODEL, "stream": True, "input": "fixture"})
                    try:
                        first.request("POST", "/v1/responses", request)
                        self.assertTrue(entered.wait(4))
                        self.assertEqual(budget.snapshot()["spend"], budget.CAP)
                        second.request("POST", "/v1/responses", request)
                        response = second.getresponse()
                        self.assertEqual(response.status, 429)
                        response.read()
                        first.close()
                        release.set()
                        self.assertTrue(completed.wait(4))
                        self.assertEqual(upstream.return_value.open.call_count, 1)
                        self.assertEqual(budget.snapshot()["spend"], budget.CAP)
                    finally:
                        release.set()
                        first.close()
                        second.close()
                        server.shutdown()
                        thread.join(4)

"""Production relay expiry during a provider stream."""
import http.client
import json
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch

from codeos2 import budget, relay
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal


class LiveExpiryTest(unittest.TestCase):
    def test_expired_request_stops_forwarding_and_keeps_reservation(self):
        class ProviderStream:
            headers = {"Content-Type": "text/event-stream"}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def readline(self, limit):
                if not self.sent:
                    time.sleep(max(0, expiry - time.time()) + 0.1)
                    self.sent = True
                    return b'data: {"type":"fixture.after_expiry"}\n\n'
                return b""

            sent = False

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
                expiry = time.time() + 1
                budget.ledger(initialize=True, durable=True, expiry=expiry)
                with patch.object(relay, "build_opener") as upstream, relay.server(path) as server:
                    upstream.return_value.open.return_value = ProviderStream()
                    thread = Thread(target=server.serve_forever)
                    thread.start()
                    client = UnixHTTP("localhost", timeout=4)
                    try:
                        client.request("POST", "/v1/responses", json.dumps({
                            "model": relay.MODEL, "stream": True, "input": "fixture",
                        }))
                        response = client.getresponse()
                        body = response.read()
                        self.assertEqual(upstream.return_value.open.call_count, 1)
                        self.assertEqual(budget.snapshot()["spend"], relay.REQUEST_CAP)
                        self.assertNotIn(b"after_expiry", body)
                    finally:
                        client.close()
                        server.shutdown()
                        thread.join(4)

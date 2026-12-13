"""Relay behavior for the approved models, through the real relay and ledger."""
import http.client
import io
import json
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from codeos2 import budget, relay
try:
    from journal_location import JOURNAL, journal
except ImportError:  # Run from the repository root rather than by discovery in tests/.
    from tests.journal_location import JOURNAL, journal

SOL = {"CODEOS2_MODEL": "gpt-6.2-sol", "CODEOS2_OUTPUT_TOKEN_CAP": "32768", "CODEOS2_REQUEST_COST_CAP": "1108448"}
MINI = {"CODEOS2_MODEL": "gpt-5.4-mini-2026-03-17", "CODEOS2_OUTPUT_TOKEN_CAP": "8192",
        "CODEOS2_REQUEST_COST_CAP": "380000"}


class RelayModelTests(unittest.TestCase):
    def setUp(self):
        self.reset()

    def reset(self):
        self.doCleanups()
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch(f"{JOURNAL}.DATABASE", self.root / "events.sqlite3"))
        budget.ledger(initialize=True, durable=True)

    def completed(self, model, inputs=1000, cached=0, outputs=100, **changes):
        return {"type": "response.completed", "response": {
            "status": "completed", "model": model, "service_tier": "default", "usage": {
                "input_tokens": inputs, "output_tokens": outputs,
                "input_tokens_details": {"cached_tokens": cached}}, **changes}}

    def post(self, settings, body=None, event=None, size=None, leave=False):
        """Return the status, the timeouts given to the provider call and the resulting debit."""
        calls, entered, release = [], Event(), Event()
        lines = [b'data: {"type":"first"}\n', b"\n"]
        lines.append(b"data: " + json.dumps(event or self.completed(settings["CODEOS2_MODEL"])).encode() + b"\n")

        class Response(io.BytesIO):
            headers = {"Content-Type": "text/event-stream"}

            def readline(self, *args):
                if calls and leave and self.tell():
                    entered.set()
                    release.wait(5)
                return super().readline(*args)

        def provider(request, timeout):
            calls.append(timeout)
            return Response(b"".join(lines))

        body = {"model": settings["CODEOS2_MODEL"], "stream": True, "input": "x", **(body or {})}
        if size:
            body["input"] = ""
            body["input"] = "x" * (size - len(json.dumps(body)))
            self.assertEqual(len(json.dumps(body)), size)
        path = self.root / "relay.sock"
        path.unlink(missing_ok=True)
        client = http.client.HTTPConnection("localhost")
        with (patch.dict(os.environ, {**settings, "OPENAI_API_KEY": "fixture"}),
              patch.object(relay, "build_opener", return_value=SimpleNamespace(open=provider)),
              relay.server(path) as server):
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                client.sock = socket.socket(socket.AF_UNIX)
                client.sock.settimeout(8)
                client.sock.connect(str(path))
                try:
                    client.request("POST", "/v1/responses", json.dumps(body))
                except (BrokenPipeError, ConnectionResetError):
                    pass  # The relay may refuse by size before reading the body.
                if leave:
                    self.assertTrue(entered.wait(4))
                    client.sock.close()
                    release.set()
                    status = None
                else:
                    response = client.getresponse()
                    status = response.status
                    response.read()
                reserved = int(settings["CODEOS2_REQUEST_COST_CAP"])
                limit = time.monotonic() + 1.5
                while calls and budget.snapshot()["spend"] == reserved and time.monotonic() < limit:
                    time.sleep(0.02)
                return status, calls, budget.snapshot()["spend"]
            finally:
                release.set()
                client.close()
                server.shutdown()
                thread.join(4)

    def test_usage_is_charged_at_each_models_conservative_price(self):
        # Sol input is charged as a cache write. Both prices include the 10% regional margin.
        for settings, usage, expected in (
            (SOL, (200_000, 150_000, 10_000), 264_000),
            (SOL, (272_000, 0, 32_768), 1_108_448),
            (MINI, (1000, 500, 100), 949),
        ):
            with self.subTest(model=settings["CODEOS2_MODEL"], usage=usage):
                self.reset()
                event = self.completed(settings["CODEOS2_MODEL"], *usage)
                self.assertEqual(self.post(settings, event=event)[::2], (200, expected))

    def test_unprovable_usage_keeps_the_whole_reservation(self):
        model = SOL["CODEOS2_MODEL"]
        for name, event in {
            "long-context input": self.completed(model, inputs=272_001),
            "output above the cap": self.completed(model, outputs=32_769),
            "other model": self.completed("gpt-6.2-astra"),
            "approved but different model": self.completed(MINI["CODEOS2_MODEL"]),
            "other tier": self.completed(model, service_tier="priority"),
            "incomplete": self.completed(model, status="incomplete"),
        }.items():
            with self.subTest(case=name):
                self.reset()
                self.assertEqual(self.post(SOL, event=event)[2], 1_108_448)

    def test_only_approved_model_bounds_start(self):
        def start(**changes):
            path = self.root / "bounds.sock"
            path.unlink(missing_ok=True)
            with patch.dict(os.environ, {**SOL, "OPENAI_API_KEY": "fixture", **changes}):
                relay.server(path).server_close()

        start()
        start(**MINI)
        for changes in ({"CODEOS2_REQUEST_COST_CAP": "1108447"}, {"CODEOS2_OUTPUT_TOKEN_CAP": "32769"},
                        {"CODEOS2_OUTPUT_TOKEN_CAP": "0"}, {"CODEOS2_MODEL": "gpt-6.2-astra"},
                        {"CODEOS2_MODEL": MINI["CODEOS2_MODEL"]}, {"OPENAI_API_KEY": ""}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                start(**changes)

    def test_oversized_requests_get_413_before_any_reservation(self):
        for settings, limit in ((SOL, 256_000), (MINI, 1_000_000)):
            with self.subTest(model=settings["CODEOS2_MODEL"]):
                self.reset()
                self.assertEqual(self.post(settings, size=limit + 1), (413, [], 0))
                status, calls, _ = self.post(settings, size=limit)
                self.assertEqual((status, len(calls)), (200, 1))

    def test_sol_requests_hold_only_text_priced_by_their_size(self):
        image = {"role": "user", "content": [{"type": "input_image", "image_url": "data:image/png;base64,AA=="}]}
        search = {"type": "additional_tools", "role": "developer", "tools": [{"type": "web_search"}]}
        for name, body in {"inline image": {"input": [image]}, "hosted tool": {"input": [search]},
                           "other model": {"model": MINI["CODEOS2_MODEL"]},
                           "long cache retention": {"prompt_cache_retention": "12h"}}.items():
            with self.subTest(case=name):
                self.reset()
                self.assertEqual(self.post(SOL, body), (400, [], 0))
        history = [{"type": "reasoning", "summary": [], "encrypted_content": "opaque"},
                   {"type": "function_call", "call_id": "c", "name": "bash", "arguments": "{}"},
                   {"type": "function_call_output", "call_id": "c", "output": "https://example.invalid"}]
        self.assertEqual(self.post(SOL, {"input": history, "reasoning": {"effort": "medium"}})[0], 200)

    def test_provider_silence_is_bounded_by_model_and_authorization(self):
        for settings, idle in ((SOL, 180), (MINI, 60)):
            with self.subTest(model=settings["CODEOS2_MODEL"]):
                self.reset()
                self.assertEqual(self.post(settings)[1], [idle])
                now = time.time()
                budget.reconcile_interval("earlier", "earlier", now - budget.SECONDS + 20, now)
                (timeout,) = self.post(settings)[1]
                self.assertLessEqual(timeout, 20)

    def test_guest_disconnect_does_not_hide_final_usage(self):
        self.assertEqual(self.post(SOL, leave=True)[2], 3_850)  # (1000 * 2.50 + 100 * 10) * 1.1

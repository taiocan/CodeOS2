"""Regressions from the fresh review of cdd91f4 (findings 1, 2 and 4) and the engine assessment."""
import http.client
import importlib.util
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
from threading import Thread
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch
from urllib.error import URLError

from codeos2 import budget, relay, runner

# Reuse the pinned relay and ledger fixture without collecting its tests again.
_spec = importlib.util.spec_from_file_location(
    "pinned_authorization", Path(__file__).with_name("test_b1_authorization.py"))
pinned = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pinned)


class StopHere(Exception):
    """Stops a resume after reconciliation and before another launch."""


class RelayCutoffTests(pinned.Fixture):
    stream = pinned.RelayStreamTests.stream

    def test_cutoff_bounds_a_partially_received_line(self):
        dripping = [item for _ in range(24) for item in (b"x", 0.4)]
        for name, rest in (("silent", [12]), ("dripping", dripping)):
            with self.subTest(rest=name):
                self.reset()
                cutoff = time.time() + 2
                pinned.open_ledger(durable=True, expiry=cutoff)
                _, body, ended = self.stream(["headers", pinned.FIRST, 1.5, b"data: ", *rest, b"\n\n"])
                self.assertLess(ended, cutoff + 1, "Partial data must not extend the cutoff")
                self.assertEqual(body, pinned.FIRST)
                self.assertEqual(budget.snapshot()["spend"], relay.REQUEST_CAP)

    def test_expiry_between_reservation_and_dispatch_blocks_the_provider(self):
        cutoff = time.time() + 1
        pinned.open_ledger(durable=True, expiry=cutoff)
        real_record = relay.record

        def slow_journal(*args, **kwargs):
            real_record(*args, **kwargs)
            time.sleep(max(0, cutoff - time.time()) + 0.1)

        with patch.object(relay, "record", side_effect=slow_journal):
            status, _, _ = self.stream(["headers", pinned.FIRST, pinned.COMPLETED])
        self.assertEqual(self.upstream_calls, 0)
        self.assertNotEqual(status, 200)
        self.assertEqual(budget.snapshot()["spend"], relay.REQUEST_CAP)


class RelayContentTests(pinned.Fixture):
    """The guest has no external network. The provider must not become one."""

    def post(self, content, **options):
        path = self.root / "relay.sock"
        settings = {"CODEOS2_MODEL": relay.MODEL, "OPENAI_API_KEY": "fixture",
                    "CODEOS2_OUTPUT_TOKEN_CAP": str(relay.OUTPUT_CAP),
                    "CODEOS2_REQUEST_COST_CAP": str(relay.REQUEST_CAP)}
        client = http.client.HTTPConnection("localhost")
        with (patch.dict(os.environ, settings), patch.object(relay, "build_opener") as upstream,
              relay.server(path) as server):
            upstream.return_value.open.side_effect = URLError("fixture")
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                client.sock = socket.socket(socket.AF_UNIX)
                client.sock.settimeout(5)
                client.sock.connect(str(path))
                client.request("POST", "/v1/responses", json.dumps({
                    "model": relay.MODEL, "stream": True, "input": content, **options}))
                response = client.getresponse()
                response.read()
                return response.status, upstream.return_value.open.called
            finally:
                client.close()
                server.shutdown()
                thread.join(4)

    def test_input_cannot_request_provider_side_access(self):
        def message(part):
            return [{"type": "message", "role": "user", "content": [part]}]

        def tools(*items):
            return [{"type": "additional_tools", "role": "developer", "tools": list(items)}]

        for name, content in {
            "hosted tool": tools({"type": "web_search"}),
            "remote server": tools({"type": "mcp", "server_url": "https://example.invalid"}),
            "nested tool": tools({"type": "namespace", "name": "n", "tools": [{"type": "web_search"}]}),
            "file URL": message({"type": "input_file", "file_url": "https://example.invalid/a"}),
            "image URL": message({"type": "input_image", "image_url": "https://example.invalid/a.png"}),
            "stored file": message({"type": "input_file", "file_id": "file-1"}),
            "unlisted part": message({"type": "unlisted", "text": "x"}),
            "unlisted field": message({"type": "input_text", "text": "x", "file_url": "https://example.invalid/a"}),
            "unlisted item": [{"type": "unlisted", "id": "x"}],
            "item reference": [{"type": "item_reference", "id": "x"}],
            "hosted call": [{"type": "web_search_call", "id": "x", "status": "completed"}],
            "URL in a tool result": [{"type": "function_call_output", "call_id": "c", "output": [
                {"type": "input_image", "image_url": "https://example.invalid/a.png"}]}],
        }.items():
            with self.subTest(content=name):
                self.reset()
                pinned.open_ledger(durable=True)
                self.assertEqual(self.post(content), (400, False))
                self.assertEqual(budget.snapshot()["spend"], 0)

    def test_request_options_cannot_name_provider_side_access(self):
        for name, options in {
            "tool choice": {"tool_choice": {"type": "web_search"}},
            "included sources": {"include": ["web_search_call.action.sources"]},
            "tool extras": {"tools": [{"type": "function", "name": "n", "parameters": {},
                                       "server_url": "https://example.invalid"}]},
        }.items():
            with self.subTest(options=name):
                self.reset()
                pinned.open_ledger(durable=True)
                self.assertEqual(self.post("x", **options), (400, False))
                self.assertEqual(budget.snapshot()["spend"], 0)

    def test_ordinary_agent_history_is_forwarded(self):
        pinned.open_ledger(durable=True)
        history = [
            {"role": "user", "content": [{"type": "input_text", "text": "see https://example.invalid"}]},
            {"type": "reasoning", "summary": [], "encrypted_content": "opaque"},
            {"type": "function_call", "call_id": "c", "name": "bash",
             "arguments": json.dumps({"command": "echo", "tools": [{"type": "web_search"}]})},
            {"type": "function_call_output", "call_id": "c", "output": '{"tools": [{"type": "web_search"}]}'},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]},
            {"role": "user", "content": [{"type": "input_image", "image_url": "data:image/png;base64,AA=="}]},
        ]
        self.assertEqual(self.post(history), (502, True))



from contextlib import suppress
from http.client import HTTPConnection, HTTPResponse, parse_headers
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from codeos2 import relay, runner


HEADERS = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
COMPLETED = b"data: " + json.dumps({
    "type": "response.completed", "response": {
        "status": "completed", "model": relay.MODEL, "service_tier": "default",
        "usage": {"input_tokens": 1, "output_tokens": 1},
    },
}).encode() + b"\n"


class RelayBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.expiry = time.time() + 5
        self.reserve = self.enterContext(patch.object(relay, "reserve", return_value=(time.time(), 380000)))
        self.reconcile = self.enterContext(patch.object(relay, "reconcile", return_value=(0, 6)))
        self.enterContext(patch.object(relay, "snapshot", side_effect=lambda: {"expiry": self.expiry, "active": 0}))
        self.enterContext(patch.object(relay, "record"))
        self.enterContext(patch.object(relay.Relay, "log_message"))

    def request(self, **body):
        config = SimpleNamespace(model=relay.MODEL, output_cap=8192, request_cap=380000, provider_key="host-key")
        payload = json.dumps({"model": relay.MODEL, "stream": True, **body}).encode()
        client, guest = socket.socketpair()
        with client, guest:
            client.settimeout(2)
            client.sendall(b"POST /v1/responses HTTP/1.0\r\nContent-Length: %d\r\n\r\n" % len(payload) + payload)

            def serve():
                with guest:
                    relay.Relay(guest, None, config)

            thread = Thread(target=serve, daemon=True)
            thread.start()
            try:
                with HTTPResponse(client) as response:
                    response.begin()
                    return response.status, response.read()
            finally:
                thread.join(timeout=0.5)
                self.assertFalse(thread.is_alive(), "Relay kept waiting after the response closed")

    def provider(self, initial, drip=False):
        upstream, peer = socket.socketpair()
        self.addCleanup(upstream.close)
        self.addCleanup(peer.close)
        peer.sendall(initial)
        if drip:
            def send():
                with suppress(OSError):
                    for _ in range(60):
                        time.sleep(0.03)
                        peer.sendall(b"x")
            Thread(target=send, daemon=True).start()
        else:
            peer.shutdown(socket.SHUT_WR)

        class Connection(HTTPConnection):
            def connect(self):
                self.sock = upstream
                upstream.settimeout(self.timeout)

        self.enterContext(patch.object(relay, "HTTPSConnection", Connection))
        return peer

    def test_cutoff_with_partial_line_and_completion_before_cutoff(self):
        self.provider(HEADERS + COMPLETED + b"data: partial", drip=True)
        self.expiry = time.time() + 0.3
        started = time.monotonic()
        self.assertEqual(self.request(), (200, COMPLETED))
        self.assertLess(time.monotonic() - started, 1.1)
        self.reserve.assert_called_once()
        self.reconcile.assert_not_called()

    def test_cutoff_waiting_for_headers(self):
        self.provider(b"HTTP/1.1 200 OK\r\nX-Partial: ", drip=True)
        self.expiry = time.time() + 0.3
        started = time.monotonic()
        with self.assertRaisesRegex(OSError, "closed connection"):
            self.request()
        self.assertLess(time.monotonic() - started, 1.1)
        self.reconcile.assert_not_called()

    def test_expiry_after_reservation_prevents_dispatch(self):
        def reserve(*args, **kwargs):
            self.expiry = time.time() - 1
            return (self.expiry - 1, 380000)

        self.reserve.side_effect = reserve
        with patch.object(relay, "build_opener") as opener:
            self.assertEqual(self.request()[0], 429)
            opener.assert_not_called()
        self.reserve.assert_called_once()
        self.reconcile.assert_not_called()

    def test_expiry_during_provider_setup_prevents_dispatch(self):
        with patch.object(relay, "build_opener") as build:
            opener = build.return_value

            def prepare(*handlers):
                self.expiry = time.time() - 1
                return opener

            build.side_effect = prepare
            self.assertEqual(self.request()[0], 429)
            opener.open.assert_not_called()
        self.reserve.assert_called_once()
        self.reconcile.assert_not_called()

    def test_plain_history_streams_and_reconciles(self):
        peer = self.provider(HEADERS + COMPLETED)
        data = 'https://example.test/ {"tools": [{"type": "web_search"}]}'
        schema = {"type": "object", "properties": {"tools": {"description": data}}}
        self.assertEqual(self.request(
            input=[
                {"role": "user", "content": data},
                {"type": "message", "role": "assistant", "content": [
                    {"type": "output_text", "text": data, "annotations": []},
                ]},
                {"role": "user", "content": [
                    {"type": "input_text", "text": data},
                    {"type": "input_image", "image_url": "data:image/png;base64,AAAA", "detail": "auto"},
                ]},
                {"type": "reasoning", "summary": [{"type": "summary_text", "text": data}],
                 "encrypted_content": "opaque"},
                {"type": "function_call", "name": "local", "call_id": "call_1", "arguments": data},
                {"type": "function_call_output", "call_id": "call_1", "output": data},
            ],
            tools=[{"type": "function", "name": "local", "description": data, "strict": True,
                    "parameters": schema}],
            tool_choice={"type": "function", "name": "local"}, include=["reasoning.encrypted_content"],
            text={"format": {"type": "json_schema", "name": "local", "schema": schema}},
            store=True, max_output_tokens=99,
        ), (200, COMPLETED))
        self.reserve.assert_called_once()
        self.reconcile.assert_called_once_with(380000, 6, request_id=self.reserve.call_args.kwargs["request_id"])
        with peer.makefile("rb") as wire:
            self.assertEqual(wire.readline(), b"POST /v1/responses HTTP/1.1\r\n")
            headers = parse_headers(wire)
            body = json.loads(wire.read(int(headers["Content-Length"])))
        self.assertEqual(headers["Authorization"], "Bearer host-key")
        self.assertIs(body["store"], False)
        self.assertEqual(body["max_output_tokens"], 8192)

    def test_unsafe_control_fields_are_rejected_before_admission(self):
        for body in (
            {"tools": [{"type": "web_search"}]},
            {"tools": [{"type": "function", "name": "local", "server_url": "https://example.test"}]},
            {"tool_choice": "web_search"},
            {"tool_choice": {"type": "mcp", "name": "local"}},
            {"include": ["web_search_call.action.sources"]},
            {"input": [{"type": "item_reference", "id": "stored"}]},
            {"input": [{"type": "web_search_call", "id": "stored"}]},
            {"input": [{"type": "reasoning", "summary": [{"type": "summary_text", "text": "ok", "extra": 0}]}]},
            {"input": [{"type": "function_call_output", "call_id": "id", "output": [{"type": "input_text"}]}]},
            {"input": [{"role": "user", "content": "ok", "extra": 0}]},
            *({"input": [{"role": "user", "content": [part]}]} for part in (
                {"type": "input_image", "image_url": "https://example.test"},
                {"type": "input_image", "image_url": "data:image/png;base64,AAAA", "file_id": "file"},
                {"type": "input_file", "file_id": "file"},
                {"type": "input_text", "text": "ok", "extra": 0},
            )),
            {"reasoning": {"tools": []}},
            {"text": {"format": {"type": "text", "extra": 0}}},
            {"previous_response_id": "stored"},
        ):
            with self.subTest(body=body), patch.object(relay, "build_opener") as opener:
                self.assertEqual(self.request(**body)[0], 400)
                opener.assert_not_called()
        self.reserve.assert_not_called()


class SettleClockTests(unittest.TestCase):
    def test_backward_clock_does_not_poison_resume(self):
        args = SimpleNamespace(vm="vm", guest_repo="repo")
        session = {"operation": {"id": "attempt", "started": 10}}
        with TemporaryDirectory() as directory, patch.object(runner, "guest") as guest, \
                patch.object(runner, "reconcile_interval") as reconcile, \
                patch.object(runner.time, "time", side_effect=[9, 11]):
            path = Path(directory) / "session.json"
            runner.save_session(path, session)
            with self.assertRaisesRegex(ValueError, "Host clock"):
                runner.settle(args, path, session)
            self.assertNotIn("ended", session["operation"])
            self.assertEqual(json.loads(path.read_text()), session)
            reconcile.assert_not_called()
            runner.settle(args, path, json.loads(path.read_text()))
            self.assertEqual(guest.call_count, 2)
            reconcile.assert_called_once_with("attempt:terminal", "attempt", 10, 11)
            self.assertEqual(json.loads(path.read_text()), {})

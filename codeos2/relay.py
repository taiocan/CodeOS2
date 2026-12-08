"""Single-provider relay. The VM reaches it through a dedicated SSH reverse tunnel."""
import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import socket
from socketserver import ThreadingMixIn
import time
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .budget import CAP, SECONDS, reserve
from .dashboard import record


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class RelayServer(ThreadingMixIn, HTTPServer):
    address_family = socket.AF_UNIX
    daemon_threads = True

    def server_bind(self):
        self.socket.bind(self.server_address)
        self.server_name = "localhost"
        self.server_port = 0


class Relay(BaseHTTPRequestHandler):
    def address_string(self):
        return "guest"

    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def do_POST(self):
        if self.path != "/v1/responses":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1_000_000:
                raise ValueError
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict) or set(body) - {
                "model", "input", "instructions", "tools", "tool_choice", "parallel_tool_calls",
                "stream", "store", "reasoning", "max_output_tokens", "include", "text",
                "prompt_cache_key",
            }:
                raise ValueError
            if body.get("model") != self.server.model or any(
                tool.get("type") != "function" for tool in body.get("tools", [])
            ):
                raise ValueError
            body.update(store=False, max_output_tokens=self.server.output_cap)
        except (ValueError, TypeError, AttributeError):
            self.send_error(400, "Request outside approved model configuration")
            return
        try:
            started, charged = reserve(self.server.request_cap)
        except (TimeoutError, ValueError) as error:
            record("intelligence", status="NOT DONE", blocker=str(error))
            self.send_error(429, str(error))
            return
        record("intelligence", source="budget relay", status="active model request",
               elapsed_seconds=round(time.time() - started), deadline=started + SECONDS,
               charged_usd=charged / 1_000_000, remaining_usd=(CAP - charged) / 1_000_000)
        outbound = Request("https://api.openai.com/v1/responses", json.dumps(body).encode(), {
            "Authorization": "Bearer " + self.server.provider_key, "Content-Type": "application/json",
        })
        try:
            response = build_opener(NoRedirect()).open(outbound, timeout=min(60, max(1, started + SECONDS - time.time())))
        except URLError:
            self.send_error(502, "Provider request failed")
            return
        with response:
            self.send_response(200)
            self.send_header("Content-Type", response.headers.get("Content-Type", "application/json"))
            self.end_headers()
            try:
                while time.time() < started + SECONDS:
                    line = response.readline(2_000_000)
                    if not line:
                        return
                    self.wfile.write(line)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                return


def server(socket_path):
    model = os.environ["CODEOS2_MODEL"]
    output_cap = int(os.environ["CODEOS2_OUTPUT_TOKEN_CAP"])
    request_cap = int(os.environ["CODEOS2_REQUEST_COST_CAP"])
    provider_key = os.environ["OPENAI_API_KEY"]
    if not model or not provider_key or not 0 < request_cap <= CAP or output_cap < 1:
        raise ValueError("Invalid approved model or budget bounds")
    relay = RelayServer(str(socket_path), Relay)
    relay.model, relay.output_cap, relay.request_cap = model, output_cap, request_cap
    relay.provider_key = provider_key
    return relay

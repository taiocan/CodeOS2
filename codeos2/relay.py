"""Single-provider relay. The VM reaches it through a dedicated SSH reverse tunnel."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import socket
from socketserver import ThreadingMixIn
import time
from uuid import uuid4
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .budget import CAP, SECONDS, reconcile, reserve
from .dashboard import record


MODEL = "gpt-5.4-mini-2026-03-17"
INPUT_CAP = 400_000
OUTPUT_CAP = 8192
REQUEST_CAP = 380_000


def cost(input_tokens, cached_tokens, output_tokens):
    # Standard rates in thousandths of a dollar per million tokens, plus a 10% regional margin.
    priced = (input_tokens - cached_tokens) * 750 + cached_tokens * 75 + output_tokens * 4500
    return (priced * 11 + 9999) // 10000


def completion_charge(response, output_cap):
    if not isinstance(response, dict) or (
        response.get("status"), response.get("model"), response.get("service_tier")
    ) != ("completed", MODEL, "default"):
        return None
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return None
    inputs, outputs = usage.get("input_tokens"), usage.get("output_tokens")
    details = usage.get("input_tokens_details")
    cached = details.get("cached_tokens", 0) if isinstance(details, dict) else 0
    if not all(type(count) is int for count in (inputs, outputs, cached)):
        return None
    if not 0 <= cached <= inputs <= INPUT_CAP or not 0 <= outputs <= output_cap:
        return None
    return cost(inputs, cached, outputs)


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
            if body.get("model") != self.server.model or body.get("stream") is not True or any(
                tool.get("type") != "function" for tool in body.get("tools", [])
            ):
                raise ValueError
            body.update(store=False, max_output_tokens=self.server.output_cap,
                        service_tier="default", stream=True)
        except (ValueError, TypeError, AttributeError):
            self.send_error(400, "Request outside approved model configuration")
            return
        try:
            started, charged = reserve(self.server.request_cap)
        except (TimeoutError, ValueError) as error:
            record("intelligence", status="NOT DONE", blocker=str(error))
            self.send_error(429, str(error))
            return
        request_id = uuid4().hex
        record("intelligence", source="budget relay", status="active model request",
               request_id=request_id, reservation_usd=self.server.request_cap / 1_000_000,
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
            completed = None
            try:
                while time.time() < started + SECONDS:
                    line = response.readline(2_000_000)
                    if not line:
                        if completed is not None and time.time() < started + SECONDS:
                            _, spent = reconcile(self.server.request_cap, completed)
                            record("intelligence", source="budget relay", status="Model usage reconciled",
                                   request_id=request_id, actual_usd=completed / 1_000_000,
                                   charged_usd=spent / 1_000_000, remaining_usd=(CAP - spent) / 1_000_000)
                        return
                    self.wfile.write(line)
                    if line.startswith(b"data:"):
                        try:
                            event = json.loads(line[5:])
                        except ValueError:
                            continue
                        if isinstance(event, dict) and event.get("type") == "response.completed":
                            completed = completion_charge(event.get("response"), self.server.output_cap)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                return


def server(socket_path):
    model = os.environ["CODEOS2_MODEL"]
    output_cap = int(os.environ["CODEOS2_OUTPUT_TOKEN_CAP"])
    request_cap = int(os.environ["CODEOS2_REQUEST_COST_CAP"])
    provider_key = os.environ.get("OPENAI_API_KEY")
    if (model != MODEL or not provider_key or not 1 <= output_cap <= OUTPUT_CAP
            or not cost(INPUT_CAP, 0, output_cap) <= request_cap <= REQUEST_CAP):
        raise ValueError("Invalid approved model or budget bounds")
    relay = RelayServer(str(socket_path), Relay)
    relay.model, relay.output_cap, relay.request_cap = model, output_cap, request_cap
    relay.provider_key = provider_key
    return relay

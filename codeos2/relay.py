"""Single-provider relay. The VM reaches it through a dedicated SSH reverse tunnel."""
from contextlib import contextmanager, nullcontext, suppress
from http.client import HTTPException, HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import socket
from socketserver import ThreadingMixIn
from threading import Lock, Timer
import time
from uuid import uuid4
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from .budget import CAP, SECONDS, reconcile, reserve, snapshot
from .dashboard import record


MODEL = "gpt-5.4-mini-2026-03-17"
INPUT_CAP = 400_000
OUTPUT_CAP = 8192
REQUEST_CAP = 380_000
SOL = "gpt-6.2-sol"
# Input, output, reservation, body bytes, idle seconds, and token rates.
MODELS = {
    MODEL: (INPUT_CAP, OUTPUT_CAP, REQUEST_CAP, 1_000_000, 60, (750, 75, 4500)),
    SOL: (272_000, 32768, 1_108_448, 256_000, 180, (2500, 100, 10000)),
}


def cost(input_tokens, cached_tokens, output_tokens, model=MODEL):
    # Standard rates in thousandths of a dollar per million tokens, plus a 10% regional margin.
    write, read, output = MODELS[model][-1]
    priced = (input_tokens - cached_tokens) * write + cached_tokens * read + output_tokens * output
    return (priced * 11 + 9999) // 10000


def completion_charge(response, output_cap, model=MODEL):
    if not isinstance(response, dict) or (
        response.get("status"), response.get("model"), response.get("service_tier")
    ) != ("completed", model, "default"):
        return None
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return None
    inputs, outputs = usage.get("input_tokens"), usage.get("output_tokens")
    details = usage.get("input_tokens_details")
    cached = details.get("cached_tokens", 0) if isinstance(details, dict) else 0
    if not all(type(count) is int for count in (inputs, outputs, cached)):
        return None
    if not 0 <= cached <= inputs <= MODELS[model][0] or not 0 <= outputs <= min(output_cap, MODELS[model][1]):
        return None
    return cost(inputs, cached, outputs, model)


def time_left(state):
    """Seconds before the active allowance or the optional absolute expiry runs out."""
    active = SECONDS - state["active"]
    return active if state["expiry"] is None else min(active, state["expiry"] - time.time())


# Check structure only at API control positions. Strings and JSON schemas are data.
def fields(value, required=(), **allowed):
    return (isinstance(value, dict) and all(key in value for key in required)
            and all(key in allowed and (isinstance(item, allowed[key])
                    if isinstance(allowed[key], (type, tuple)) else allowed[key](item))
                    for key, item in value.items()))


def one_of(*values):
    return lambda value: value in values


def array(check):
    return lambda value: isinstance(value, list) and all(check(item) for item in value)


def text_part(kind):
    return lambda part: fields(part, ("type", "text"), type=one_of(kind), text=str)


def inline_image(url):
    return isinstance(url, str) and url.startswith("data:") and "," in url


def token_logprob(token, **extra):
    return fields(token, ("token", "logprob"), token=str, logprob=lambda value: type(value) in (int, float),
                  bytes=array(lambda value: type(value) is int and 0 <= value <= 255), **extra)


def message_part(part, images=True):
    return (text_part("input_text")(part)
            or fields(part, ("type", "text"), type=one_of("output_text"), text=str,
                      annotations=one_of([]), logprobs=array(
                          lambda token: token_logprob(token, top_logprobs=array(token_logprob))))
            or (images and fields(part, ("type", "image_url"), type=one_of("input_image"),
                                  image_url=inline_image, detail=one_of("auto", "low", "high", "original"))))


def input_item(item, images=True):
    if not isinstance(item, dict):
        return False
    kind = item.get("type", "message")
    status = one_of("in_progress", "completed", "incomplete")
    if kind == "message":
        return fields(item, ("role", "content"), type=one_of("message"), id=str, status=status,
                      role=one_of("user", "assistant", "system", "developer"),
                      phase=one_of("commentary", "final_answer"),
                      content=lambda value: isinstance(value, str) or array(lambda part: message_part(part, images))(value))
    if kind == "reasoning":
        return (any(key in item for key in ("summary", "content", "encrypted_content"))
                and fields(item, type=one_of(kind), id=str, status=status,
                           summary=array(text_part("summary_text")),
                           content=array(text_part("reasoning_text")), encrypted_content=str))
    if kind == "function_call":
        return fields(item, ("call_id", "name", "arguments"), type=one_of(kind), id=str,
                      status=status, call_id=str, name=str, arguments=str)
    if kind == "function_call_output":
        return fields(item, ("call_id", "output"), type=one_of(kind), id=str,
                      status=status, call_id=str, output=str)
    return False


def approved_request(body, model):
    def function(tool):
        return fields(tool, ("type", "name"), type=one_of("function"), name=str,
                      description=str, parameters=(dict, type(None)), strict=(bool, type(None)))

    def tool_choice(choice):
        return choice in ("auto", "none", "required") or fields(
            choice, ("type", "name"), type=one_of("function"), name=str)

    def text_format(value):
        if isinstance(value, dict) and value.get("type") == "json_schema":
            return fields(value, ("type", "name", "schema"), type=one_of("json_schema"),
                          name=str, schema=dict, description=str, strict=(bool, type(None)))
        return fields(value, ("type",), type=one_of("text", "json_object"))

    return fields(
        body, ("model", "stream"), model=one_of(model), stream=lambda value: value is True,
        input=lambda value: isinstance(value, str) or array(lambda item: input_item(item, model != SOL))(value), instructions=str,
        tools=array(function), tool_choice=tool_choice, parallel_tool_calls=bool,
        store=bool, max_output_tokens=lambda value: type(value) is int, prompt_cache_key=str,
        include=array(one_of("reasoning.encrypted_content", "message.output_text.logprobs")),
        reasoning=lambda value: fields(value, effort=one_of("none", "minimal", "low", "medium", "high", "xhigh"),
                                       summary=one_of("auto", "concise", "detailed")),
        text=lambda value: fields(value, format=text_format, verbosity=one_of("low", "medium", "high")),
    )


class ProviderDeadline:
    """Interrupt buffered HTTP reads, whose socket timeout alone only bounds idle time."""

    def __init__(self, guest):
        self.guest = guest
        self.connection = None

    @contextmanager
    def limit(self, remaining):
        self.end = time.monotonic() + remaining
        timer = Timer(remaining, self.abort)
        timer.daemon = True
        timer.start()
        try:
            yield
        finally:
            timer.cancel()
            timer.join()

    def expired(self):
        return time.monotonic() >= self.end

    def track(self, connection):
        self.connection = connection
        if self.expired():
            raise TimeoutError("Provider deadline reached")

    def abort(self):
        # End the guest response even if DNS or TLS setup hasn't returned yet.
        with suppress(OSError):
            self.guest.shutdown(socket.SHUT_WR)
        if self.connection is not None:
            with suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)


class DeadlineHTTPSHandler(HTTPSHandler):
    def __init__(self, deadline):
        super().__init__()
        self.deadline = deadline

    def https_open(self, request):
        deadline = self.deadline

        class Connection(HTTPSConnection):
            def connect(self):
                super().connect()
                deadline.track(self.sock)

        return self.do_open(Connection, request)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class RelayServer(ThreadingMixIn, HTTPServer):
    address_family = socket.AF_UNIX

    def __init__(self, *args):
        self.admission = Lock()
        self.accepting = True
        self.guests = set()
        super().__init__(*args)

    def stop_admission(self):
        with self.admission:
            self.accepting = False

    def process_request_thread(self, request, client_address):
        with self.admission:
            if not self.accepting:
                self.shutdown_request(request)
                return
            self.guests.add(request)
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.admission:
                self.guests.discard(request)

    def server_close(self):
        # Disconnect downstream readers, not the upstream requests. The mixin joins
        # its request threads after the provider has reached EOF or its cutoff.
        with self.admission:
            self.accepting = False
            for guest in self.guests:
                with suppress(OSError):
                    guest.shutdown(socket.SHUT_RDWR)
        super().server_close()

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
            if length > MODELS[self.server.model][3]:
                self.send_error(413, "Request body exceeds model byte limit")
                return
            if length <= 0:
                raise ValueError
            data = self.rfile.read(length)
            if len(data) != length:
                raise ValueError
            body = json.loads(data)
            if not approved_request(body, self.server.model):
                raise ValueError
            body.update(store=False, max_output_tokens=self.server.output_cap,
                        service_tier="default", stream=True)
            payload = json.dumps(body, allow_nan=False).encode()
        except (ValueError, RecursionError):
            self.send_error(400, "Request outside approved model configuration")
            return
        request_id = uuid4().hex
        try:
            with getattr(self.server, "admission", nullcontext()):
                if not getattr(self.server, "accepting", True):
                    self.send_error(503, "Model access closed")
                    return
                started, charged = reserve(self.server.request_cap, request_id=request_id)
        except (TimeoutError, ValueError) as error:
            record("intelligence", status="NOT DONE", blocker=str(error))
            self.send_error(429, str(error))
            return
        record("intelligence", source="budget relay", status="active model request",
               request_id=request_id, reservation_usd=self.server.request_cap / 1_000_000,
               elapsed_seconds=round(time.time() - started), deadline=snapshot()["expiry"],
               charged_usd=charged / 1_000_000, remaining_usd=(CAP - charged) / 1_000_000)
        outbound = Request("https://api.openai.com/v1/responses", payload, {
            "Authorization": "Bearer " + self.server.provider_key, "Content-Type": "application/json",
        })
        remaining = time_left(snapshot())
        if remaining <= 0:
            self.send_error(429, "Pilot execution budget exhausted")
            return
        deadline = ProviderDeadline(self.request)
        opener = build_opener(NoRedirect(), DeadlineHTTPSHandler(deadline))
        remaining = time_left(snapshot())
        if remaining <= 0:
            self.send_error(429, "Pilot execution budget exhausted")
            return
        with deadline.limit(remaining):
            if deadline.expired():
                return
            try:
                # The socket timeout still caps idle time; the watchdog caps total time.
                response = opener.open(outbound, timeout=min(MODELS[self.server.model][4], remaining))
            except (OSError, HTTPException):
                if not deadline.expired():
                    with suppress(OSError):
                        self.send_error(502, "Provider request failed")
                return
            try:
                with response:
                    if time_left(snapshot()) <= 0 or deadline.expired():
                        return
                    downstream = True
                    try:
                        self.send_response(200)
                        self.send_header("Content-Type", response.headers.get("Content-Type", "application/json"))
                        self.end_headers()
                    except OSError:
                        downstream = False
                    self.stream(response, deadline, request_id, downstream)
            except (OSError, HTTPException):
                return

    def stream(self, response, deadline, request_id, downstream=True):
        completed = None
        while time_left(snapshot()) > 0 and not deadline.expired():
            line = response.readline(2_000_000)
            if time_left(snapshot()) <= 0 or deadline.expired():
                return
            if not line:
                if completed is not None:
                    _, spent = reconcile(self.server.request_cap, completed, request_id=request_id)
                    record("intelligence", source="budget relay", status="Model usage reconciled",
                           request_id=request_id, actual_usd=completed / 1_000_000,
                           charged_usd=spent / 1_000_000, remaining_usd=(CAP - spent) / 1_000_000)
                return
            if downstream:
                try:
                    self.wfile.write(line)
                except OSError:
                    downstream = False
            if line.startswith(b"data:"):
                try:
                    event = json.loads(line[5:])
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("type") == "response.completed":
                    completed = completion_charge(event.get("response"), self.server.output_cap, self.server.model)


def server(socket_path):
    model = os.environ["CODEOS2_MODEL"]
    output_cap = int(os.environ["CODEOS2_OUTPUT_TOKEN_CAP"])
    request_cap = int(os.environ["CODEOS2_REQUEST_COST_CAP"])
    provider_key = os.environ.get("OPENAI_API_KEY")
    if model not in MODELS:
        raise ValueError("Invalid approved model")
    inputs, outputs, maximum, *_ = MODELS[model]
    if (not provider_key or not 1 <= output_cap <= outputs
            or not cost(inputs, 0, output_cap, model) <= request_cap <= maximum):
        raise ValueError("Invalid approved model or budget bounds")
    relay = RelayServer(str(socket_path), Relay)
    relay.model, relay.output_cap, relay.request_cap = model, output_cap, request_cap
    relay.provider_key = provider_key
    return relay

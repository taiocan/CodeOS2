"""A local read-only dashboard with a durable cursor."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

PORT = int(os.environ.get("CODEOS2_PORT", "8767"))
DATABASE = Path(".codeos2/events.sqlite3")


def connect():
    DATABASE.parent.mkdir(mode=0o700, exist_ok=True)
    db = sqlite3.connect(DATABASE)
    db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, ts REAL, layer TEXT, body TEXT)")
    return db


def record(layer, **payload):
    with closing(connect()) as db, db:
        db.execute("INSERT INTO events VALUES (NULL, ?, ?, ?)", (time.time(), layer, json.dumps(payload)))


def identity():
    return hashlib.sha256(os.fsencode(DATABASE.resolve())).hexdigest().encode("ascii")


def ensure_dashboard():
    """Start the read-only dashboard in its own session, or reuse this journal's server."""
    url = f"http://127.0.0.1:{PORT}"

    def ready():
        try:
            with urlopen(f"{url}/health", timeout=1) as response:
                if response.read(65) != identity():
                    raise ValueError(f"{url} serves a different CodeOS2 journal")
                return True
        except URLError as error:
            if isinstance(error.reason, ConnectionRefusedError):
                return False
            raise ValueError(f"Unable to identify the dashboard on {url}") from error

    if ready():
        return url
    with DATABASE.with_name("dashboard.log").open("a") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "codeos2.dashboard"], stdin=subprocess.DEVNULL,
            stdout=log, stderr=log, start_new_session=True, env={"CODEOS2_PORT": str(PORT)},
        )
    for _ in range(30):
        if ready():
            return url
        if process.poll() is not None:
            break
        time.sleep(0.1)
    raise ValueError(f"Dashboard could not start on {url}; see .codeos2/dashboard.log")


class Dashboard(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") not in {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}:
            self.send_error(403)
            return
        url = urlsplit(self.path)
        if url.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(identity())
            return
        if url.path == "/":
            body = Path(__file__).with_name("dashboard.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return
        documents = {
            "/specification": (Path("spec/project.json"), "application/json"),
            "/visual-specification": (Path("spec/visual.json"), "application/json"),
            "/dashboard.mjs": (Path(__file__).with_name("dashboard.mjs"), "text/javascript"),
            "/documents/charter.md": (Path("charter.md"), "text/plain"),
            "/documents/DONE.md": (Path("DONE.md"), "text/plain"),
        }
        if url.path in documents:
            path, media_type = documents[url.path]
            body = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", f"{media_type}; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path != "/events":
            self.send_error(404)
            return
        try:
            cursor = int(self.headers.get("Last-Event-ID") or parse_qs(url.query).get("after", ["0"])[0])
        except ValueError:
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            with closing(connect()) as db:
                while True:
                    rows = db.execute("SELECT id, ts, layer, body FROM events WHERE id > ? ORDER BY id LIMIT 100",
                                      (cursor,)).fetchall()
                    for cursor, ts, layer, body in rows:
                        event = json.dumps(dict(ts=ts, layer=layer, **json.loads(body)))
                        self.wfile.write(f"id: {cursor}\ndata: {event}\n\n".encode())
                    if not rows:
                        self.wfile.write(b": heartbeat\n\n")
                        time.sleep(0.5)
        except (BrokenPipeError, ConnectionResetError):
            return


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), Dashboard).serve_forever()

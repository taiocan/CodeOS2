"""A local read-only dashboard with a durable cursor."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import time
from urllib.parse import parse_qs, urlsplit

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


class Dashboard(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") not in {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}:
            self.send_error(403)
            return
        url = urlsplit(self.path)
        if url.path == "/":
            body = Path(__file__).with_name("dashboard.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path == "/specification":
            body = Path("spec/project.json").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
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

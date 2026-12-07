"""Synthetic inventory reservations, with one transaction per request."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sqlite3
import uuid

DB = "/data/inventory.db"
INITIAL_STOCK = 5


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, value):
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/stock":
            self.reply(404, {})
            return
        with sqlite3.connect(DB, autocommit=False) as db:
            remaining = db.execute("SELECT ? - COALESCE(SUM(quantity), 0) FROM reservations",
                                   (INITIAL_STOCK,)).fetchone()[0]
        self.reply(200, {"remaining": remaining})

    def do_POST(self):
        if self.path != "/reservations":
            self.reply(404, {})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError
            body = json.loads(self.rfile.read(length))
            key, quantity = body["key"], body["quantity"]
            if not isinstance(key, str) or not 1 <= len(key) <= 128 or type(quantity) is not int or quantity < 1:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            self.reply(400, {})
            return
        with sqlite3.connect(DB, isolation_level="IMMEDIATE") as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT id, quantity FROM reservations WHERE key = ?", (key,)).fetchone()
            if existing:
                status, result = ((200, {"id": existing[0]}) if existing[1] == quantity
                                  else (409, {"error": "different payload"}))
            elif quantity > db.execute("SELECT ? - COALESCE(SUM(quantity), 0) FROM reservations",
                                       (INITIAL_STOCK,)).fetchone()[0]:
                status, result = 409, {"error": "insufficient stock"}
            else:
                identifier = uuid.uuid4().hex
                db.execute("INSERT INTO reservations VALUES (?, ?, ?)", (key, identifier, quantity))
                status, result = 201, {"id": identifier}
        self.reply(status, result)


if __name__ == "__main__":
    with sqlite3.connect(DB) as connection:
        connection.execute("CREATE TABLE IF NOT EXISTS reservations (key TEXT PRIMARY KEY, id TEXT, quantity INTEGER)")
    ThreadingHTTPServer(("127.0.0.1", 8080), Handler).serve_forever()

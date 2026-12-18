"""EvidenceAtlas local application. Run with python3 server.py."""
from datetime import datetime, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
from urllib.parse import parse_qs
from uuid import uuid4

from article import ARTICLE_CSP, ROOT
import engine

DATA = Path(os.environ.get("EVIDENCEATLAS_DATA", "/data"))
LIMIT = 128 * 1024
ID = r"[0-9a-f]{32}"
SAMPLES = {"ach": ("Payments", "When should a wholesaler switch to bank debits?"),
           "copilot": ("Engineering economics", "Cut 30 Copilot seats. Save nothing?")}
one_run = threading.Lock()


def save(path, text):
    temp = path.with_suffix(".tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)


def update(record, status, reason=""):
    record.update(status=status, reason=reason)
    save(DATA / (record["id"] + ".json"), json.dumps(record, ensure_ascii=False))


def records():
    rows = [json.loads(p.read_bytes()) for p in DATA.glob("*.json") if re.fullmatch(ID, p.stem)]
    return sorted(rows, key=lambda row: row["created"], reverse=True)


def initialize():
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    for record in records():
        if record["status"] in ("queued", "running"):
            if (DATA / (record["id"] + ".html")).is_file():
                update(record, "done")
            else:
                update(record, "failed", "The server stopped before research finished. Please try again.")


def run(record):
    # Avoid concurrent subscription runs and overlapping temporary logins.
    with one_run:
        if engine.stopping.is_set():
            return
        update(record, "running")
        try:
            article = engine.research(record["question"])
            save(DATA / (record["id"] + ".html"), article)
        except engine.ResearchError as error:
            update(record, "failed", str(error))
        except subprocess.TimeoutExpired:
            update(record, "failed", "Research exceeded one hour. Try a more focused question.")
        except Exception as error:
            print("Research error:", type(error).__name__, flush=True)
            update(record, "failed", "Could not complete research. Check the installation, file permissions and free space.")
        else:
            update(record, "done")


def submit(question):
    record = dict(id=uuid4().hex, question=question, created=datetime.now(timezone.utc).isoformat())
    update(record, "queued")
    threading.Thread(target=run, args=(record,), daemon=False).start()
    return "/requests/" + record["id"]


def page(title, content, refresh=False):
    meta = ('<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            + ('<meta http-equiv="refresh" content="5">' if refresh else "")
            + "<style>" + (ROOT / "app.css").read_text(encoding="utf-8") + "</style>")
    shell = (ROOT / "template.html").read_text(encoding="utf-8").replace('href="#top" class="brand"', 'href="/" class="brand"')
    # Insert user content last, so question text can never become template syntax.
    return (shell.replace("<!--LANG-->", "en").replace("<!--META-->", meta)
            .replace("<!--TITLE-->", title).replace("<!--STORY-->", content))


def form(value=""):
    return f'''<form method="post" action="/requests">
    <label class="label" for="question">Business question</label>
    <textarea id="question" name="question" rows="3" required maxlength="12000"
    placeholder="Should we move our largest repeat customers from cards to bank payments?">{escape(value)}</textarea>
    <div class="actions"><p class="note">Include relevant markets, figures and constraints. Leave out confidential details.</p>
    <button class="button" type="submit">Start research <span>↗</span></button></div></form>'''


def home():
    content = '''<div class="intro"><div><h1>What’s the <em>decision?</em></h1>
    <p class="deck">Ask a business question. Get a research article with sources, economic analysis and options you can compare.</p></div>
    <svg viewBox="0 0 450 250" aria-hidden="true"><use href="#relief"/></svg></div>''' + form()
    rows = records()
    if rows:
        content += '<div class="group"><h2>Your research</h2>'
        for row in rows:
            status = row["status"]
            content += f'''<a href="/requests/{row['id']}" class="row"><span class="badge {status}">{status}</span>
            <time class="note">{row['created'][:10]}</time><b>{escape(row['question'])}</b></a>'''
        content += '</div>'
    content += '<div class="group"><h2>Sample articles</h2><div class="samples">'
    for key, (topic, headline) in SAMPLES.items():
        content += f'''<a class="sample" href="/samples/{key}.html">
        <svg viewBox="0 -50 450 360" aria-hidden="true"><use href="#relief"/></svg>
        <div><span class="eyebrow">{topic}</span><b>{headline}</b></div></a>'''
    return page("Research", content + '</div></div>')


def request_page(record):
    status = record["status"]
    content = f'''<div class="request"><a href="/">← All research</a>
    <div class="meta"><span class="badge {status}" data-status="{status}">{status}</span>
    <time>{record['created'][:10]}</time></div><h1>{escape(record['question'])}</h1>'''
    if status == "failed":
        content += '<p class="deck">' + escape(record["reason"]) + '</p>' + form(record["question"])
    elif status == "done":
        url = f'/requests/{record["id"]}/article.html'
        content += f'''<div class="actions"><a class="button" href="{url}">Open article <span>↗</span></a>
        <a download="EvidenceAtlas-{record['id'][:8]}.html" href="{url}">Save HTML ↓</a></div>'''
    else:
        text = ("Waiting for the current research to finish." if status == "queued" else
                "Research is underway. This can take several minutes.")
        content += f'''<p class="deck">{text}</p>
        <p>This page refreshes automatically. You can close it and return from your research list.</p>'''
    return page("Research request", content + '</div>', status in ("queued", "running"))


class Handler(BaseHTTPRequestHandler):
    def respond(self, body, status=200, *, article=False, location=None):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-DNS-Prefetch-Control", "off")
        self.send_header("Referrer-Policy", "no-referrer" if article else "same-origin")
        self.send_header("Content-Security-Policy", ARTICLE_CSP if article else
                         "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'self'")
        if location:
            self.send_header("Location", location)
        self.end_headers()
        self.wfile.write(data)

    def local(self):
        names = {f"{host}:{self.server.server_port}" for host in ("127.0.0.1", "localhost")}
        if self.server.server_port == 80:
            names.update(("127.0.0.1", "localhost"))
        return self.headers.get("Host") in names

    def do_GET(self):
        if not self.local():
            return self.respond("Invalid local host.", 403)
        path = self.path.partition("?")[0]
        if path == "/":
            return self.respond(home())
        sample = re.fullmatch(r"/samples/([a-z]+)\.html", path)
        if sample and sample[1] in SAMPLES:
            return self.respond((ROOT / path[1:]).read_text(encoding="utf-8"), article=True)
        match = re.fullmatch(rf"/requests/({ID})(/article\.html)?", path)
        if match:
            file = DATA / (match[1] + ".json")
            if file.is_file():
                record = json.loads(file.read_bytes())
                if not match[2]:
                    return self.respond(request_page(record))
                if record["status"] == "done":
                    return self.respond(file.with_suffix(".html").read_text(encoding="utf-8"), article=True)
        self.respond("Page not found.", 404)

    def do_POST(self):
        local_origin = "http://" + self.headers.get("Host", "")
        if not self.local() or self.headers.get("Origin", local_origin) != local_origin:
            return self.respond("Please submit the question from the local application.", 403)
        if self.path != "/requests":
            return self.respond("Page not found.", 404)
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            return self.respond("Expected a web form.", 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= LIMIT:
                return self.respond("Invalid form size.", 413)
            fields = parse_qs(self.rfile.read(length).decode(), max_num_fields=16, errors="strict")
            question = fields.get("question", [""])[0]
        except ValueError:
            return self.respond("Invalid form data.", 400)
        if not question.strip() or len(question) > 12000:
            return self.respond('Enter a question of 1–12,000 characters. <a href="/">Return</a>', 400)
        return self.respond("", 303, location=submit(question))


if __name__ == "__main__":
    os.umask(0o077)
    initialize()
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("PORT", 8080))), Handler) as server:
        print(f"EvidenceAtlas is listening at http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            engine.stopping.set()

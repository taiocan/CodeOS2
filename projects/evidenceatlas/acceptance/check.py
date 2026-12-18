"""Black-box checks for EvidenceAtlas in the networkless acceptance container (no research engine available)."""
from html.parser import HTMLParser
import json
from pathlib import Path
import sys
import time
from urllib.error import URLError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import urlopen

ROOT = "http://127.0.0.1:8080"
MARK = "<script>window.__ea=1</script><b>Is \"cheap\" & fast</b> worth it?"


class Page(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.forms, self.links, self.status, self.text, self.form = [], [], [], [], None
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "data-status" in a:
            self.status.append(a["data-status"])
        if tag == "form":
            self.form = {"method": (a.get("method") or "get").lower(), "action": a.get("action") or "", "fields": set()}
            self.forms.append(self.form)
        elif tag in ("input", "textarea") and self.form is not None and a.get("name"):
            self.form["fields"].add(a["name"])
        elif tag == "a" and a.get("href"):
            self.links.append(a["href"])

    def handle_endtag(self, tag):
        if tag == "form":
            self.form = None

    def handle_data(self, data):
        self.text.append(data)


def get(path):
    with urlopen(urljoin(ROOT, path), timeout=4) as response:
        assert response.status == 200, response.status
        assert response.headers.get_content_type() == "text/html"
        return response.read().decode()


def submit(question):
    form = next(f for f in Page(get("/")).forms if f["method"] == "post" and "question" in f["fields"])
    with urlopen(urljoin(ROOT + "/", form["action"]), urlencode({"question": question}).encode(), timeout=4) as response:
        assert response.status == 200, response.status       # after any redirect
        return urlsplit(response.url).path


def settled(path, question):
    for _ in range(100):
        raw = get(path)
        page = Page(raw)
        assert page.status, "request page shows no data-status"
        if page.status[0] == "failed":
            break
        assert page.status[0] in ("queued", "running"), page.status
        time.sleep(0.1)
    else:
        raise AssertionError("request without a research engine did not fail")
    assert question in "".join(page.text), "question text is not shown as text"
    assert "<script>window.__ea" not in raw and "<b>Is" not in raw, "question text is interpreted as HTML"
    assert any(urlsplit(urljoin(ROOT + "/", link)).path == path for link in Page(get("/")).links), "request not listed"


def check(case, phase):
    for _ in range(50):
        try:
            get("/")
            break
        except (URLError, ConnectionError):
            time.sleep(0.1)
    else:
        raise AssertionError("EvidenceAtlas did not start")
    saved = Path("/observations/requests.json")
    assert case == "journey", case
    if phase == "before":
        path = submit(MARK)
        assert path != "/", "submission does not lead to the request's own page"
        settled(path, MARK)
        saved.write_text(json.dumps([path]))
    else:
        path, = json.loads(saved.read_text())
        settled(path, MARK)                                  # kept across restart, still failed, still escaped
        second = submit("Second question after restart")
        assert second != path
        settled(second, "Second question after restart")
        settled(path, MARK)


check(*sys.argv[1:])

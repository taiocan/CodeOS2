"""Networkless, in-process contract, rendering and executable integration tests."""
import io
import os
import re
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from article import ROOT, ARTICLE_CSP
import engine
import server


HOSTILE = '''<!doctype html><html><head>
<meta http-equiv="refresh" content="0;url=https://bad.example">
<link rel="stylesheet" href="https://bad.example/s">
<base href="https://bad.example">
<style>h1 {color: green} body {background-image:url(https://bad.example/p)}</style>
<script>document.body.innerText="script ran"</script></head>
<body onload="alert(1)"><h1>Safe article</h1>
<img src="https://bad.example/tracker" onerror="alert(2)">
<iframe src="https://bad.example"></iframe>
<form action="https://bad.example"><input type="submit"></form>
<a href="javascript:alert(3)">Bad</a>
<svg viewBox="0 0 100 50"><circle cx="25" cy="25" r="20" fill="blue"/>
<use href="https://bad.example/x"/><set attributeName="href" to="https://bad.example"/></svg>
<a href="#note">Jump</a><p id="note">Note</p>
<a target="_blank" href="https://example.org/p?a=1&amp;b=2" ping="https://bad.example">Source</a>
</body></html>'''


def request(path="/", question=None, origin=None):
    """Run the actual HTTP request parser and handler over memory streams."""
    body = b"" if question is None else urlencode({"question": question}).encode()
    verb = "GET" if question is None else "POST"
    headers = (f"{verb} {path} HTTP/1.0\r\nHost: 127.0.0.1:8080\r\n"
               f"Content-Type: application/x-www-form-urlencoded\r\nContent-Length: {len(body)}\r\n")
    if origin:
        headers += "Origin: " + origin + "\r\n"
    buf = io.BytesIO()
    sock = SimpleNamespace(makefile=lambda *_: io.BytesIO((headers + "\r\n").encode() + body),
                           sendall=buf.write)
    with patch.object(server.Handler, "log_message"):
        server.Handler(sock, ("127.0.0.1", 1), SimpleNamespace(server_port=8080))
    head, html = buf.getvalue().decode().split("\r\n\r\n", 1)
    status, *lines = head.split("\r\n")
    return int(status.split()[1]), dict(line.split(": ", 1) for line in lines), html


class ProductTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.owner = self.base / "owner"
        self.owner.mkdir()
        self.stub = self.base / "stub"
        self.env = patch.dict(os.environ, HOME=str(self.owner), PATH=str(self.owner / "bin"),
                              EVIDENCEATLAS_ENGINE=str(self.stub))
        self.env.start()
        self.addCleanup(self.env.stop)
        for mock in (patch.object(server, "DATA", self.base / "data"),
                     patch.object(engine, "TemporaryDirectory", lambda **kw:
                                  tempfile.TemporaryDirectory(dir=self.base, prefix=kw["prefix"]))):
            mock.start()
            self.addCleanup(mock.stop)
        server.initialize()

    def executable(self, code, path=None):
        path = path or self.stub
        path.write_text("#!/usr/bin/python3\nimport sys,os,json\nfrom pathlib import Path\n"
                        "a=sys.argv[1:]\nlast=Path(a[a.index('-o')+1])\n" + code)
        path.chmod(0o700)

    def settle(self, question, target):
        code, headers, _ = request("/requests", question)
        self.assertEqual(code, 303)
        path = headers["Location"]
        self.assertIn(path, request()[2])
        for _ in range(250):
            code, _, body = request(path)
            self.assertEqual(code, 200)
            if 'data-status="running"' not in body and 'data-status="queued"' not in body:
                break
            time.sleep(.02)
        self.assertIn(f'data-status="{target}"', body)
        self.assertFalse(list(self.base.glob("evidenceatlas-*")))
        return path, body

    def test_journey(self):
        os.environ.pop("EVIDENCEATLAS_ENGINE")
        self.assertIn('name="question"', request()[2])
        question = '<script>x()</script><b>Is "cheap" & fast</b> worth it?'
        path, body = self.settle(question, "failed")
        self.assertIn("Codex was not found", body)
        server.initialize()
        self.assertEqual(request(path)[2], body)
        self.assertIn("&lt;script&gt;x()", body)
        self.assertNotIn("<script>", body + request()[2])
        other, _ = self.settle("A different question", "failed")
        self.assertNotEqual(path, other)
        self.assertIn(path, request()[2])
        self.assertEqual(request(path + "/article.html")[0], 404)

    def test_hostile(self):
        self.executable(f"last.write_text({HOSTILE!r})")
        path, body = self.settle("untrusted", "done")
        url = path + "/article.html"
        self.assertIn(url, body)
        server.initialize()
        code, headers, html = request(url)
        self.assertEqual(code, 200)
        self.assertEqual(headers["Content-Security-Policy"], ARTICLE_CSP)
        self.assertIn("default-src 'none'", ARTICLE_CSP)
        self.assertIn("sandbox", ARTICLE_CSP)
        for bad in ("<script", "script ran", "refresh", "<iframe", "<link", "<form", "<input",
                    "bad.example", "javascript:", " onload", " onerror", " ping", "<set ", "<base", 'src="http'):
            self.assertNotIn(bad, html.lower())
        for good in ("color: green", "<svg", "<circle", 'href="#note"', 'id="note"',
                     'href="https://example.org/p?a=1&amp;b=2"', "Content-Security-Policy"):
            self.assertIn(good, html)

    def test_profile_and_template(self):
        # Exercise the production copy path with a toy installation and fake login.
        os.environ.pop("EVIDENCEATLAS_ENGINE")
        cli = self.owner / "installation/bin/codex"
        cli.parent.mkdir(parents=True)
        (self.owner / "bin").mkdir()
        (self.owner / "bin/codex").symlink_to(cli)
        login = self.owner / ".codex/auth.json"
        login.parent.mkdir()
        login.write_text("test-only")
        self.executable('''
p=Path(os.environ["CODEX_HOME"])
w=Path.cwd()
assert (p/"auth.json").read_text()=="test-only"
assert (p/"auth.json").stat().st_mode & 0o777 == 0o600
assert all(d.stat().st_mode & 0o777 == 0o700 for d in [p,w,w.parent])
assert set(os.environ) <= {"HOME","CODEX_HOME","PATH","LC_CTYPE"}
assert os.environ["PATH"]=="/usr/bin:/bin"
assert Path(sys.argv[0])==Path(os.environ["HOME"])/"bin/codex"
assert p.parent==w.parent==Path(os.environ["HOME"]).parent
assert a[:5]==["exec","--json","--skip-git-repo-check","-m","gpt-6.3-astra"]
assert "--sandbox" not in a and a[-1]=="-" and last==w/"last-message.txt"
assert [a[i+1] for i,v in enumerate(a) if v=="--disable"]==["apps","plugins","browser_use","browser_use_external","computer_use","in_app_browser"]
assert "web_search=live" in a and "approval_policy=never" in a and 'default_permissions="agent"' in a
assert 'permissions.agent.filesystem={"%s"="none",":root"="read","%s"="write","%s"="none","/var/run/docker.sock"="none"}' % (p,w,w.parent.parent/"owner") in a
prompt=sys.stdin.read()
last.write_text("Article written")
Path("story.html").write_text('<article lang="de"><h1>Cost &amp; value?</h1><p>%s</p></article>' % len(prompt))
''', cli)
        self.assertIn((ROOT.parent / "intent.md").read_text(), engine.prompt("Δ"))
        self.assertIn((ROOT / "template.html").read_text(), engine.prompt("Δ"))
        path, _ = self.settle("Δ", "done")
        html = request(path + "/article.html")[2]
        self.assertIn(f"<p>{len(engine.prompt('Δ'))}</p>", html)
        self.assertIn('<html lang="de">', html)
        self.assertIn("<title>Cost &amp; value? · EvidenceAtlas", html)
        self.assertEqual(login.read_text(), "test-only")
        self.assertIn(path, request()[2])

    def test_failures(self):
        self.assertEqual(request("/requests", "Q", "https://example.com")[0], 403)
        self.assertEqual(request("/requests", " ")[0], 400)
        self.assertEqual(request("/../intent.md")[0], 404)
        for code in ("sys.exit(2)", "last.write_text('no article')",
                     "Path('story.html').symlink_to('/dev/null')", "last.write_text('')"):
            self.executable(code)
            self.settle("why?", "failed")
        server.update(dict(id="a"*32, question="retained", created="1"), "running")
        server.initialize()
        self.assertIn("stopped", request("/requests/" + "a"*32)[2])

    def test_serial_runs_and_shutdown(self):
        self.executable("""
import time
Path("ready").touch()
while not Path("finish").exists():
    time.sleep(.025)
last.write_text("<html><body>Complete</body></html>")
""")
        try:
            code, headers, _ = request("/requests", "First", "http://127.0.0.1:8080")
            self.assertEqual(code, 303)
            first = headers["Location"]

            def active():
                for _ in range(250):
                    markers = list(self.base.glob("evidenceatlas-*/work/ready"))
                    if markers:
                        self.assertEqual(len(markers), 1)
                        return markers[0].parent
                    time.sleep(.02)
                self.fail("Stub did not start")

            work = active()
            self.assertIn('data-status="running"', request(first)[2])
            second = request("/requests", "Second")[1]["Location"]
            self.assertIn('data-status="queued"', request(second)[2])
            (work / "finish").touch()
            for _ in range(250):
                if not work.exists():
                    break
                time.sleep(.02)
            self.assertFalse(work.exists())
            self.assertNotEqual(work, active())
            self.assertIn('data-status="done"', request(first)[2])
        finally:
            engine.stopping.set()
            with server.one_run:
                engine.stopping.clear()
        self.assertIn('data-status="failed"', request(second)[2])
        self.assertFalse(list(self.base.glob("evidenceatlas-*")))

    def test_samples(self):
        for key in server.SAMPLES:
            url = f"/samples/{key}.html"
            self.assertIn(url, request()[2])
            code, headers, html = request(url)
            self.assertEqual(code, 200)
            self.assertEqual(headers["Content-Security-Policy"], ARTICLE_CSP)
            self.assertIn("<figure>", html)
            self.assertNotIn("<!--STORY-->", html)
            for anchor in re.findall(r'href="#([^"]+)"', html):
                self.assertEqual(html.count(f'id="{anchor}"'), 1)


if __name__ == "__main__":
    unittest.main()

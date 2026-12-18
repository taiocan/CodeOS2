# EvidenceAtlas

Run from the repository on the owner's Linux host with Python 3.10+ and the standard library. The web application and research CLI run on the same host.

```sh
cd projects/evidenceatlas/product
EVIDENCEATLAS_DATA="$HOME/.local/share/evidenceatlas" python3 server.py
```

Open [the local page](http://127.0.0.1:8080/). The server binds to 127.0.0.1 only. `PORT` defaults to 8080 and `EVIDENCEATLAS_DATA` defaults to `/data`. Use a private, writable, persistent directory. One server per data directory and owner is intended. There is no user authentication. Keep the service local.

Submit the question and any useful context. The request page refreshes while research runs. Close it and return from the home page at any time. A successful request offers **Open article** and **Save HTML**. On failure you can edit and resubmit. This creates a separate request. Questions go to the model and can inform live searches, so exclude secrets and sensitive business information.

Each request has a random identifier, a JSON record and, on success, a standalone HTML file in the data directory. Files are replaced atomically. One research invocation runs at a time. On restart, interrupted requests with a finished file become done. Others are marked failed so the server doesn't silently repeat subscription work.

## Read the two examples

These are hand-researched examples created with live web search and the production template. Open either file directly or use the sample links on the home page. No login is needed to read them.

- [When should a wholesaler switch to bank debits?](samples/ach.html) Should a US wholesaler on Stripe move repeat $2,000 orders from cards to ACH? The article models payback, delayed confirmation, incentives and credit losses.
- [Cut 30 Copilot seats. Save nothing?](samples/copilot.html) Should a business reduce 100 Copilot Business seats to 70 when 30 people show zero credit use? The article tests the invoice under different usage policies and examines evidence about developer time.

## Research configuration

Use a ChatGPT subscription login in `~/.codex/auth.json`. The real `codex` on PATH must resolve inside the owner's home to a dedicated installation with `bin/codex`. The installation must be separate from the login directory. It must run from an executable `/tmp` with PATH set to `/usr/bin:/bin`. Leave `EVIDENCEATLAS_ENGINE` unset for real research. There is no API key or fallback provider.

Keep [the owner's intent](../intent.md) at its repository location. For every run, `engine.py` reads that entire file, [generation.md](generation.md) and [template.html](template.html). It sends them together with the host date and JSON-encoded question on standard input. The assistant uses built-in live web search and writes the article fragment to `story.html` in its work directory. The server supplies the common shell, inserts the title and language, and stores the result. Inspect the sources, calculations and assumptions before acting on an article. The server does not independently fact-check the model.

For each run, the server resolves the executable, goes up two levels and copies that installation into a fresh mode-0700 directory under `/tmp`. The installation, private Codex home and work directory are siblings inside the temporary directory. The temporary login is a mode-0600 copy. The CLI itself authenticates with that copy. The native permission profile excludes both homes containing credentials from the model's shell, prevents shell networking and confines writes to the work directory.

Equivalent command, with placeholders for the absolute paths, run from WORK with a cleared environment:

```sh
env -i HOME=INSTALL PATH=/usr/bin:/bin CODEX_HOME=PRIVATE INSTALL/bin/codex exec \
  --json --skip-git-repo-check -m gpt-6.3-astra \
  -c model_reasoning_effort=high -c approval_policy=never -c web_search=live \
  -c 'default_permissions="agent"' \
  -c 'permissions.agent.filesystem={"PRIVATE"="none",":root"="read","WORK"="write","OWNER_HOME"="none","/var/run/docker.sock"="none"}' \
  --disable apps --disable plugins --disable browser_use --disable browser_use_external \
  --disable computer_use --disable in_app_browser -o WORK/last-message.txt - < prompt
```

The Python invocation passes arguments directly without a shell. Do not add a sandbox flag because it overrides this profile. The server discards process logs, checks the exit code and reads only regular, single-link output files up to 8 MB. It deletes the login copy and temporary tree after the run. The one-hour timeout and normal server shutdown terminate an active CLI process group. A forced kill or power loss can leave a private `/tmp/evidenceatlas-*` directory. Check for these after a crash and remove abandoned copies before restarting.

## Testing without Codex

```sh
python3 -m unittest -v
```

The tests use in-memory HTTP streams, private test directories, executable stubs and a toy installation with a fake login. They check the command, permissions, environment, request lifecycle, persistence, HTML handling and sample links. Verifying actual model access, network isolation and live search requires a real run on the owner's configured host.

For manual testing set `EVIDENCEATLAS_ENGINE` to an absolute executable path, without arguments. Only use trusted local test code. This bypasses copying the installation and login. A substitute receives the same CLI arguments, empty private directories, minimal environment and prompt as the real command. A plain executable does not enforce the Codex permission profile. It runs with the host user's privileges.

For example, save this as `stub.py` in a temporary test directory. For a hostile-content test replace the string with the full document, or read a fixture beside the executable using `Path(__file__).with_name("fixture.html").read_text()`.

```python
#!/usr/bin/python3
from pathlib import Path
import sys
prompt = sys.stdin.read()
out = Path(sys.argv[sys.argv.index("-o") + 1])
out.write_text("""<!doctype html><html><head><style>h1{color:teal}</style></head>
<body><h1>Test article</h1><a href="#note">Jump</a>
<p id="note">Note</p><a href="https://example.org/">Source</a></body></html>""",
               encoding="utf-8")
```

```sh
chmod 700 /path/to/stub.py
EVIDENCEATLAS_ENGINE=/path/to/stub.py EVIDENCEATLAS_DATA="$PWD/test-data" python3 server.py
```

An executable can write a template fragment to `story.html` as described in the generation instructions. In its absence, a complete HTML document written to the `-o` path is accepted. A nonzero exit always fails the request.

## Article boundary

`article.py` reconstructs passive HTML and inline SVG from an allowlist. It removes active elements, refresh, base URLs, event handlers, resource hints and form controls. Anchor links can point to local fragments or HTTP(S) sources. Inline styles, internal SVG references and embedded raster images are supported. The file includes a restrictive content security policy and no-referrer metadata.

The HTTP response adds a CSP sandbox with no permissions, denies framing and disables DNS prefetch. The default resource policy denies all loads except inline styles and data images. Use the local article route for the strongest isolation. A saved file carries the markup filtering and meta policy but cannot carry the HTTP sandbox. External source links navigate on request and lead outside EvidenceAtlas.

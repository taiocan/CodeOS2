"""A local read-only dashboard with a durable cursor."""
from contextlib import ExitStack, closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

from . import journal as engineering_journal

PORT = int(os.environ.get("CODEOS2_PORT", "8767"))


def identity():
    return hashlib.sha256(os.fsencode(engineering_journal.DATABASE.resolve())).hexdigest().encode("ascii")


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
    log_path = engineering_journal.DATABASE.with_name("dashboard.log")
    with log_path.open("a") as log:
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
    raise ValueError(f"Dashboard could not start on {url}; see {log_path}")


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _event_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("Non-finite event number")
    return value


def _name(value):
    return isinstance(value, str) and bool(value.strip())


def _ledger_rows(db, table, *fields, one=False, required=()):
    # Older ledgers may lack a table or individual fields. Read without migrating.
    columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    if not columns or not columns.issuperset(required):
        return None
    select = ", ".join(field if field in columns else "NULL" for field in fields)
    where = " WHERE id=1" if one and "id" in columns else ""
    return db.execute(f"SELECT {select} FROM {table}{where}").fetchall()


def _activity(rows, now):
    ranges = []
    open_interval = damaged = False
    for start, end in rows or ():
        if not _number(start) or (end is not None and (not _number(end) or end < start)):
            damaged = True
            continue
        ranges.append((start, max(start, now) if end is None else end))
        open_interval |= end is None
    active = 0
    end = -math.inf
    for start, stop in sorted(ranges):
        active += max(0, stop - max(start, end))
        end = max(end, stop)
    return (None if rows is None else active), open_interval, bool(ranges), damaged


def _read_journal(path, relative, now, warn):
    events = []
    authorization = opening = previous = None
    reserved = 0
    started = spend = active = None
    open_interval = has_intervals = bad_event = False
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
            db.execute("BEGIN")  # One consistent snapshot for events and accounting.
            for ts, layer, raw in db.execute("SELECT ts, layer, CAST(body AS BLOB) FROM events ORDER BY id"):
                try:
                    body = json.loads(raw, parse_float=_event_float, parse_constant=_event_float)
                    if not isinstance(body, dict) or not _number(ts):
                        raise ValueError("Invalid event")
                except (ValueError, TypeError, RecursionError):
                    bad_event = True
                    continue
                events.append((ts, layer, body))
                if (layer == "direction" and body.get("authorization") in ("open", "closed")
                        and _name(body.get("upgrade"))):
                    if authorization is None or ts >= authorization[0]:
                        authorization = ts, body
                    if body["authorization"] == "open" and (opening is None or ts >= opening[0]):
                        opening = ts, body
                    if "previous" in body and (previous is None or ts >= previous[0]):
                        previous = ts, body["previous"]
            if authorization is not None:
                budget = _ledger_rows(db, "budget", "started", "spend", one=True)
                if budget:
                    started, spend = budget[0]
                reservations = _ledger_rows(db, "reservations", "maximum", "actual")
                reserved = sum(maximum for maximum, actual in reservations or ()
                               if actual is None and _number(maximum))
                active, open_interval, has_intervals, damaged = _activity(
                    _ledger_rows(db, "intervals", "started_at", "ended_at", required=("started_at",)), now)
                if damaged:
                    warn(relative)
    except (OSError, sqlite3.Error):
        warn(relative)
    if authorization is None:
        return None
    if bad_event:
        warn(relative)
    ts, body = authorization
    entry = (body["upgrade"], body.get("objective") or body["upgrade"])
    if not _name(entry[1]):
        entry = (entry[0], entry[0])
    result = dict(journal=relative, state=body["authorization"], limit_usd=body.get("limit_usd"),
                  limit_seconds=body.get("limit_seconds"), spent_usd=(spend - reserved) / 1e6 if _number(spend) else None,
                  reserved_usd=reserved / 1e6, active_seconds=active, history=None)
    if opening and _name(opening[1].get("purpose")):
        result["purpose"] = opening[1]["purpose"]
    return dict(entry=entry, ts=ts, title=body.get("title"), previous=previous[1] if previous else None,
                started=started if _number(started) else None, result=result, events=events,
                live=open_interval and result["state"] == "open",
                development=("Closed" if result["state"] == "closed" else
                             "Active" if open_interval else "Paused" if has_intervals else "Authorized"))


def _history(journal, ledgers):
    previous = journal["previous"]
    if previous is None:
        return None
    if not isinstance(previous, dict) or not _number(previous.get("started")):
        return "missing"
    state = "missing"
    for old in ledgers.get(previous["started"], ()):
        if old is journal:
            continue
        state = "changed"
        if all(_number(previous.get(key)) and _number(old["result"][key])
               and abs(previous[key] - old["result"][key]) <= 0.01 + 1e-12
               for key in ("spent_usd", "active_seconds")):
            return "linked"
    return state


def _entry_state(events):
    verification = dict(verdict="none", candidate=None, source=None, evidence=None, ts=None)
    acceptance = dict(state="none", candidate=None, source=None, ts=None)
    verdicts, acceptances, incidents = {}, [], set()
    conclusive = None
    agent = None
    for ts, layer, body in events:
        source, candidate = body.get("source"), body.get("candidate")
        if source == "FreeHand" and body.get("activity") is not None:
            agent = dict(activity=body["activity"], ts=ts)
        status = body.get("status")
        if layer == "trust":
            if status == "Authorization incident":
                incidents.add(candidate if _name(candidate) else None)
            elif source == "Owner" and status == "Reconciled" and _name(candidate):
                incidents.discard(candidate)
        if (layer != "trust" or not _name(source) or source == "FreeHand" or not isinstance(candidate, str)
                or not re.fullmatch(r"[0-9a-f]{40}", candidate)):
            continue
        verdict = body.get("verdict")
        if source == "Independent verification":
            environment = body.get("environment")
            runtimes = environment.get("runtimes") if isinstance(environment, dict) else None
            if not isinstance(environment, dict) or not _name(environment.get("mode")) or not runtimes:
                continue
            if isinstance(runtimes, dict):
                if not all(_name(key) and _name(value) for key, value in runtimes.items()):
                    continue
            elif not isinstance(runtimes, list) or not all(map(_name, runtimes)):
                continue
            if (verdict not in ("pass", "fail", "inconclusive") or not _name(body.get("checks"))
                    or status != {"pass": "Verified", "fail": "Rejected", "inconclusive": "Inconclusive"}[verdict]
                    or ("corrects" in body and not (isinstance(body["corrects"], list)
                                                    and body["corrects"] and all(map(_name, body["corrects"]))))
                    or not all(isinstance(body.get(key), str) and re.fullmatch(pattern, body[key])
                               for key, pattern in (("baseline", r"[0-9a-f]{40}"), ("evidence", r"[0-9a-f]{64}")))):
                continue
        elif verdict not in ("pass", "fail", "inconclusive"):
            verdict = None
            if ((source == "Host verifier" and status == "Locally verified") or
                    (source == "GitHub Actions" and status == "Independently verified")):
                verdict = "pass"
            elif source == "GitHub Actions" and status == "Rejected by hosted verification":
                verdict = "fail"
        if verdict:
            if verdict != "inconclusive":
                verdicts[candidate] = verdict
                conclusive = (verdict, candidate)
            verification = dict(verdict=verdict, candidate=candidate, source=source, evidence=body.get("evidence"), ts=ts)
        if (source == "GitHub main" and status == "Integrated") or (
                source == "Owner" and body.get("acceptance") == "working baseline"):
            state = "integrated" if source == "GitHub main" else "working baseline"
            acceptances.append(dict(state=state, candidate=candidate, source=source, ts=ts))
    for accepted in acceptances:
        if verdicts.get(accepted["candidate"]) == "pass" and (
                acceptance["state"] != "integrated" or accepted["state"] == "integrated"):
            acceptance = accepted
    return verification, acceptance, agent, bool(incidents), conclusive


def _read_git(*args):
    try:
        return subprocess.run(
            ["git", "--git-dir=.git", "--no-replace-objects", *args],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2, encoding="ascii",
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""


def _main_trees():
    tip = _read_git("show-ref", "--verify", "--hash", "refs/heads/main")
    trees = {}
    if tip:
        history = _read_git("log", "--first-parent", "--no-show-signature", "--no-notes",
                            "--format=%T %H", tip, "--")
        for line in history.splitlines():
            tree, commit = line.split()
            trees.setdefault(tree, commit)  # The first match is the newest on main.
    return trees


def _attention(entry, accepted, incident):
    reasons = set()
    for record in entry["authorizations"]:
        if record["history"] in ("missing", "changed"):
            reasons.add(f"history {record['history']}")
        if record["state"] == "open" and any(
            _number(record[value]) and _number(record[limit]) and record[value] > record[limit]
            for value, limit in (("spent_usd", "limit_usd"), ("active_seconds", "limit_seconds"))
        ):
            reasons.add("limit exceeded")
    if incident:
        reasons.add("authorization incident")
    if not accepted:
        verified = entry["verification"]
        if (entry["kind"] == "objective" and verified["verdict"] == "pass"
                and entry["acceptance"]["candidate"] != verified["candidate"]):
            reasons.add("awaiting decision")
    return [dict(entry=entry["id"], reason=reason) for reason in sorted(reasons)]


def _requirements(documents):
    requirements = []
    for name in documents:
        try:
            lines = Path(name).read_text(encoding="utf-8").splitlines()
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            continue
        section = fence = None
        for line in lines:
            if fence:
                if re.fullmatch(r" {0,3}" + fence + fence[0] + r"*[ \t]*", line):
                    fence = None
                continue
            opening = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
            if opening:
                fence = opening[1]
                continue
            heading = re.fullmatch(r" {0,3}(#{1,6})(?:[ \t]+(.*))?", line)
            if heading:
                section = None
                if len(heading[1]) in (2, 3):
                    text = re.sub(r"(?:^|[ \t]+)#+$", "", (heading[2] or "").strip())
                    section = dict(document=name, heading=text, statement=None)
                    requirements.append(section)
            elif section is not None and section["statement"] is None:
                bold = re.fullmatch(r" {0,3}\*\*((?:(?!\*\*).)+)\*\*[ \t]*", line)
                if bold and bold[1].strip():
                    section["statement"] = bold[1]
    return requirements


def _contract(root, journal):
    prefix, matched, tail = journal.rpartition("/checkout/.codeos2/events.sqlite3")
    if not matched or not prefix or tail:
        return None
    relative = f"{prefix}/contract.json"
    path = root / relative
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        data = json.loads(path.read_text(encoding="utf-8"), parse_float=_event_float,
                          parse_constant=_event_float)
    except (OSError, ValueError, RecursionError):
        return None
    if isinstance(data, dict):
        return {"path": relative, **{key: data[key] for key in ("intent", "scope", "checks") if key in data}}
    return None


def _reference_exists(reference, workdir):
    if (not isinstance(reference, str) or not reference
            or re.match(r"\s*(?:/|[a-z][a-z\d+.-]*:)", reference, re.IGNORECASE)
            or any(char in reference for char in "\\\t\r\n")):
        return False
    relative = Path(reference)
    if ".." in relative.parts:
        return False
    path = workdir / relative
    try:
        return stat.S_ISREG(os.lstat(os.path.join(workdir, reference)).st_mode) and path.resolve().is_relative_to(workdir)
    except (OSError, ValueError, RuntimeError):
        return False


def overview():
    """Rebuild the register from protected specification and identified journals."""
    specification = json.loads(Path("spec/project.json").read_text(encoding="utf-8"))
    database = engineering_journal.DATABASE
    root = database.parent
    workdir = Path.cwd()
    warnings, journals = set(), []
    now = time.time()

    def warn(relative):
        warnings.add(f"Unreadable journal data: {relative}")

    def walk_error(error):
        warn(Path(error.filename).relative_to(root).as_posix())

    if not root.is_symlink() and root.exists():
        for directory, _, files in os.walk(root, onerror=walk_error, followlinks=False):
            directory = Path(directory)
            name = database.name if directory == root else "events.sqlite3"
            if name not in files:
                continue
            path = directory / name
            relative = path.relative_to(root).as_posix()
            try:
                if not stat.S_ISREG(path.lstat().st_mode):
                    continue
            except OSError:
                warn(relative)
                continue
            journal = _read_journal(path, relative, now, warn)
            if journal is not None:
                journals.append(journal)

    upgrades, entries, events, authorizations, ledgers = {}, {}, {}, {}, {}
    main_tip = None
    revisions = {}

    def add_references(view, *fields):
        nonlocal main_tip
        missing = view["missing_references"] = []
        for field in fields:
            if field not in view:
                continue
            reference = view[field]
            if not _reference_exists(reference, workdir):
                missing.append(reference)
                continue
            if main_tip is None:
                main_tip = _read_git("show-ref", "--verify", "--hash", "refs/heads/main")
            if not main_tip:
                continue
            path = Path(reference).as_posix()
            if path not in revisions:
                # Include changes introduced by a merge relative to its first parent.
                revisions[path] = _read_git("--literal-pathspecs", "log", "--first-parent", "-1",
                                            "--no-show-signature", "--no-notes", "--format=%H", main_tip, "--", path)
            revision = revisions[path]
            if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
                view[f"{field}_revision"] = revision

    def add_upgrade(uid, title, registered, acceptance=None, outcome=None):
        upgrades[uid] = dict(id=uid, title=title, registered=registered, objectives=[],
                             acceptance=acceptance, attention=[], outcome=outcome, missing_references=[])

    def add_entry(uid, eid, title, kind, registered=None):
        entry = dict(id=eid, title=title, registered=kind != "unregistered", kind=kind)
        for field in ("outcome", "scope", "acceptance_conditions", "constraints", "contrasting", "contract",
                      "architecture"):
            if isinstance(registered, dict) and field in registered:
                entry[field] = registered[field]
        if isinstance(registered, dict):
            add_references(entry, "contract", "architecture")
        upgrades[uid]["objectives"].append(entry)
        entries[uid, eid] = entry

    for upgrade in specification["upgrades"]:
        uid = upgrade["id"]
        acceptance = upgrade.get("acceptance")
        status = acceptance.get("status") if isinstance(acceptance, dict) else None
        add_upgrade(uid, upgrade.get("title"), True, status, upgrade.get("outcome"))
        view = upgrades[uid]
        for field in ("core_capabilities", "disposition", "superseded_by", "edc", "architecture",
                      "edc_revisions", "constraints", "depends_on"):
            if field in upgrade:
                view[field] = upgrade[field]
        add_references(view, "edc", "architecture")
        if upgrade.get("objectives"):
            for objective in upgrade["objectives"]:
                add_entry(uid, objective["id"], objective.get("title"), "objective", objective)
        else:
            add_entry(uid, uid, upgrade.get("title"), "upgrade")

    journals.sort(key=lambda j: (j["started"] if j["started"] is not None else j["ts"], j["result"]["journal"]))
    for journal in journals:
        uid, eid = journal["entry"]
        title = journal["title"]
        if uid not in upgrades:
            add_upgrade(uid, title, False)
        upgrade = upgrades[uid]
        upgrade["title"] = upgrade["title"] or title
        if (uid, eid) not in entries:
            kind = "upgrade" if uid == eid and upgrade["registered"] else "unregistered"
            add_entry(uid, eid, upgrade["title"] if uid == eid else title, kind)
        entries[uid, eid]["title"] = entries[uid, eid]["title"] or title
        authorizations.setdefault((uid, eid), []).append(journal)
        if journal["started"] is not None:
            ledgers.setdefault(journal["started"], []).append(journal)
        for event in journal["events"]:
            body = event[2]
            target_upgrade = body.get("upgrade") or uid
            target_entry = body.get("objective") or (eid if target_upgrade == uid else target_upgrade)
            if _name(target_upgrade) and _name(target_entry):
                events.setdefault((target_upgrade, target_entry), []).append(event)

    development_order = ("Active", "Paused", "Authorized", "Closed")
    main_trees = None
    for key, entry in entries.items():
        records = authorizations.get(key, ())
        for journal in records:
            record = journal["result"]
            record["history"] = _history(journal, ledgers)
            contract = _contract(root, record["journal"])
            if contract is not None:
                record["contract"] = contract
        verification, acceptance, agent, incident, conclusive = _entry_state(
            sorted(events.get(key, ()), key=lambda e: e[0]))
        main_match = None
        if acceptance["state"] == "none" and conclusive and conclusive[0] == "pass":
            candidate = conclusive[1]
            tree = _read_git("rev-parse", "--verify", candidate + "^{commit}^{tree}")
            if tree:
                if main_trees is None:
                    main_trees = _main_trees()
                main_match = main_trees.get(tree)
                if main_match:
                    acceptance = dict(state="integrated", candidate=main_match,
                                      source="Protected main, same tree as " + candidate[:12], ts=None)
        development = min((j["development"] for j in records), key=development_order.index,
                          default="Under another authorization" if verification["verdict"] != "none" else "Not started")
        entry["title"] = entry["title"] or entry["id"]
        entry.update(development=development, verification=verification, acceptance=acceptance, agent=agent,
                     authorizations=[j["result"] for j in records])
        upgrade = upgrades[key[0]]
        accepted = upgrade["acceptance"] == "accepted" or main_match is not None
        upgrade["attention"].extend(_attention(entry, accepted, incident))

    for upgrade in upgrades.values():
        upgrade["title"] = upgrade["title"] or upgrade["id"]
        records = []
        for entry in upgrade["objectives"]:
            for journal in authorizations.get((upgrade["id"], entry["id"]), ()):
                record = journal["result"]
                # Display the live clock at dashboard resolution. History and limit
                # checks above still use the full-precision ledger snapshot.
                if journal["live"]:
                    record["active_seconds"] = math.floor(record["active_seconds"])
                records.append(record)
        upgrade["totals"] = dict(
            spent_usd=sum(r["spent_usd"] for r in records if r["spent_usd"] is not None),
            reserved_usd=sum(r["reserved_usd"] for r in records),
            active_seconds=sum(r["active_seconds"] or 0 for r in records),
            active_complete=all(r["active_seconds"] is not None for r in records),
            complete=not warnings and all(r["history"] not in ("missing", "changed") for r in records),
        )
    return dict(warnings=sorted(warnings), upgrades=list(upgrades.values()),
                requirements=_requirements(specification.get("direction", ())),
                product_requirements=specification.get("product_requirements", []),
                repository=specification.get("repository"),
                objectives=specification.get("objectives", []),
                mission=specification.get("mission"), principles=specification.get("principles", []))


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
        if url.path == "/overview":
            body = json.dumps(overview()).encode()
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
            with ExitStack() as stack:
                db = None
                while True:
                    # Wait for the writer to create the journal and its table.
                    if db is None:
                        path = engineering_journal.DATABASE
                        if path.is_file():
                            candidate = stack.enter_context(closing(sqlite3.connect(
                                path.absolute().as_uri() + "?mode=ro", uri=True)))
                            if candidate.execute(
                                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'"
                            ).fetchone():
                                db = candidate
                            else:
                                stack.close()
                    rows = () if db is None else db.execute(
                        "SELECT id, ts, layer, body FROM events WHERE id > ? ORDER BY id LIMIT 100",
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

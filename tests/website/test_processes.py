"""Items 51 and 68, adversarial F, Y: behaviour that only real sockets and real processes prove. Each
runs in a subprocess, because tests/conftest.py rightly blocks sockets in the test process. Everything
stays on the loopback interface; nothing reaches a network."""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def python(code: str, *args: str, timeout: int = 90) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-c", textwrap.dedent(code), *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout,
                          env={"PYTHONPATH": str(ROOT), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""), "PATH": os.environ.get("PATH", "")})


GUARD = """
    import http.server, json, threading
    import requests
    from app.integrations.website.client import callback_session
    from app.integrations.website.transport import WebsiteCallbackTransport
    from app.dispatch.transport import NotSubmittedError, TransportRequest
    from app.core.enums import Channel

    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))  # unread bytes would reset the connection
            seen.append(self.path)
            self.send_response(%(status)s)
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/hook"
    request = TransportRequest(request_id="da_1", rfc_message_id="website:attempt:da_1", sender_mailbox="website:http", sender_name="S",
                               recipient="website-visitor:vis_1", subject="s", body="hello", channel=Channel.WEBSITE,
                               conversation_ref="c", trigger_ref="m", reply_ref="wr_1")
    transport = WebsiteCallbackTransport(url, "secret", timeout_seconds=5, session=callback_session(guard_peers=%(guard)s),
                                         guard_targets=False)
    try:
        result = transport.submit(request)
        outcome = result.outcome.value + ":" + result.reason_code
    except NotSubmittedError as exc:
        outcome = "NOT_SUBMITTED:" + exc.reason_code
    print(json.dumps({"outcome": outcome, "seen": seen}))
"""


def test_the_connection_guard_refuses_a_private_peer_before_any_byte_is_sent() -> None:
    """DNS rebinding in its purest form: the pre-flight lookup is skipped entirely, the socket really
    connects to 127.0.0.1, and the guard on the connected socket alone must stop it."""
    completed = python(GUARD % {"status": 200, "guard": True})
    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    assert report == {"outcome": "NOT_SUBMITTED:WEBSITE_CALLBACK_NOT_CONNECTED", "seen": []}


def test_without_the_guard_the_same_request_arrives() -> None:
    completed = python(GUARD % {"status": 200, "guard": False})
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {"outcome": "ACCEPTED:WEBSITE_CALLBACK_ACCEPTED", "seen": ["/hook"]}


def test_a_real_redirect_is_not_followed() -> None:
    completed = python(GUARD % {"status": 302, "guard": False})
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {"outcome": "NOT_ACCEPTED:WEBSITE_CALLBACK_HTTP_302", "seen": ["/hook"]}


WRITER = """
    import sys
    from app.integrations.website.contracts import WebsiteMessageRequest
    from app.integrations.website.inbox import WebsiteInbox
    from app.persistence import Database, SystemClock

    path, name, count = sys.argv[1], sys.argv[2], int(sys.argv[3])
    accepted = duplicates = 0
    for number in range(count):
        for attempt in range(2):  # every message is delivered twice
            shared = number % 2 == 0  # half of them race with the other writer for the same id
            message_id = f"shared-{number}" if shared else f"{name}-{number}"
            visitor = "shared-visitor" if shared else name
            request = WebsiteMessageRequest(conversation_id=f"conv-{visitor}", message_id=message_id, visitor_id=visitor, message=f"hello {message_id}")
            with Database(path) as db:
                box = WebsiteInbox(db, SystemClock(), provider="http", endpoint="website:http")
                result = box.accept(request, correlation_id="c1")
            accepted += not result.duplicate
            duplicates += result.duplicate
    print(accepted, duplicates)
"""

DRAINER = """
    import sys, time
    from app.integrations.website.inbox import WebsiteInbox
    from app.persistence import Database, SystemClock

    path, total = sys.argv[1], int(sys.argv[2])
    done = []
    deadline = time.monotonic() + 60
    while len(done) < total and time.monotonic() < deadline:
        with Database(path) as db:
            box = WebsiteInbox(db, SystemClock(), provider="http", endpoint="website:http")
            claims = box.claim_due("drainer", limit=10)
            for claim in claims:
                assert box.settle_processed(claim, "em_1")
                done.append(claim.message.external_message_id)
    print(len(done), len(set(done)))
"""


def test_several_processes_share_one_database_without_losing_or_repeating_a_message(tmp_path: Path) -> None:
    """The web process and the scheduler on one SQLite file, under contention, with real processes:
    every message accepted exactly once, drained exactly once, and the file stays intact."""
    path = tmp_path / "shared.sqlite3"
    writers = 2
    init = python(f"""
        from app.persistence import Database, SystemClock
        with Database({str(path)!r}) as db:
            db.initialize_schema(SystemClock())
    """)
    assert init.returncode == 0, init.stderr
    count = 30
    unique = (count // 2) + writers * (count - count // 2)
    procs = [subprocess.Popen([sys.executable, "-c", textwrap.dedent(WRITER), str(path), f"w{n}", str(count)], cwd=ROOT, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, env={"PYTHONPATH": str(ROOT), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")})
             for n in range(writers)]
    drainer = subprocess.Popen([sys.executable, "-c", textwrap.dedent(DRAINER), str(path), str(unique)], cwd=ROOT, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, env={"PYTHONPATH": str(ROOT), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")})
    results = [p.communicate(timeout=120) for p in procs]
    assert all(p.returncode == 0 for p in procs), results
    accepted = sum(int(out.split()[0]) for out, _ in results)
    duplicates = sum(int(out.split()[1]) for out, _ in results)
    assert accepted == unique and accepted + duplicates == writers * count * 2
    out, err = drainer.communicate(timeout=120)
    assert drainer.returncode == 0, err
    assert out.split() == [str(unique), str(unique)]  # all of them, each once
    check = python(f"""
        import sqlite3
        raw = sqlite3.connect({str(path)!r})
        print(raw.execute("PRAGMA integrity_check").fetchone()[0], raw.execute("SELECT COUNT(*) FROM website_messages WHERE status = 'PROCESSED'").fetchone()[0])
    """)
    assert check.stdout.split() == ["ok", str(unique)], check.stderr


REAL_SERVER = """
    import hashlib, hmac, json, os, sys, threading, time
    import requests, uvicorn
    from app.persistence import Database, SystemClock
    from app.runtime.env import load_config
    from app.web.app import create_app
    from datetime import UTC, datetime

    path, secret = sys.argv[1], sys.argv[2]
    environ = {"SALES_AGENT_" + k: v for k, v in json.loads(sys.argv[3]).items()}
    config = load_config(environ, now=datetime.now(UTC))
    with Database(path) as db:
        db.initialize_schema(SystemClock())
    server = uvicorn.Server(uvicorn.Config(create_app(config), host="127.0.0.1", port=0, log_config=None, server_header=False,
                                           date_header=False, access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    body = json.dumps({"conversation_id": "c", "message_id": "m", "visitor_id": "v", "message": "hi"}).encode()
    stamp = str(int(time.time()))
    signature = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    headers = {"X-Sales-Agent-Timestamp": stamp, "X-Sales-Agent-Signature": signature}
    first, again = (requests.post(base + "/website/messages", data=body, headers=headers, timeout=5) for _ in range(2))
    bad = requests.post(base + "/website/messages", data=body, timeout=5)
    health = requests.get(base + "/health", timeout=5)
    print(json.dumps({"first": first.status_code, "duplicate": again.json()["duplicate"], "bad": bad.status_code, "health": health.status_code,
                      "server_header": "server" in health.headers}))
    server.should_exit = True
    thread.join(timeout=5)
"""


def test_the_real_server_answers_over_a_real_socket(tmp_path: Path) -> None:
    from tests.runtime.builders import env
    from tests.website.builders import SHARED_SECRET, website_values
    path = tmp_path / "server.sqlite3"
    values = {k.removeprefix("SALES_AGENT_"): v for k, v in env(path, **website_values()).items()}
    completed = python(REAL_SERVER, str(path), SHARED_SECRET, json.dumps(values))
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {"first": 202, "duplicate": True, "bad": 401, "health": 200, "server_header": False}

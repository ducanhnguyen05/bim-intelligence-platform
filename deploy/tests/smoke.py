#!/usr/bin/env python3
"""Checks a running deployment from the outside, over HTTPS through nginx, the way users reach it.

Used by the `compose` CI job (.github/workflows/ci.yml); runs by hand too (Python 3.10+, standard library only):
  python3 deploy/tests/smoke.py basic limits     # TLS, headers, cookies, CSRF, proxy limits
  python3 deploy/tests/smoke.py workflow         # needs the demo data (accounts in deploy/secrets/demo-accounts.txt)
  python3 deploy/tests/smoke.py verify [--write] # after a restart / restore: everything from `workflow` is still there
  python3 deploy/tests/smoke.py empty            # a wiped deployment holds no accounts

Stages:
  basic     the certificate is valid for localhost (verified against deploy/certs/cert.pem); security headers on
            the viewer; secure, HttpOnly session cookies after a real sign-in; CSRF enforced; API health; Django
            admin and its static files served
  limits    the proxy refuses oversized bodies (413) before they reach the API: > 251 MB on the upload route,
            > 1 MB elsewhere
  workflow  manager signs in → uploads a 20 MB IFC (streamed through the proxy) → the background worker ingests
            it → manager creates a task on an element for a worker → the worker sees only their tasks and
            starts it → the manager sees the status, the history and the 3D overlay colour; the stored file
            downloads byte-identical. Writes deploy/secrets/smoke-state.json for `verify`.
  verify    the state from `workflow` survived (task status and history, version, file bytes, demo data);
            with --write the worker then completes the task (the restored database accepts writes)
  empty     no demo account can sign in
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.cookiejar import CookieJar
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
REPO = DEPLOY.parent
BASE = os.environ.get("SMOKE_BASE_URL", "https://localhost:8443").rstrip("/")
CA_FILE = Path(os.environ.get("SMOKE_CA_FILE", DEPLOY / "certs" / "cert.pem"))
ACCOUNTS_FILE = Path(os.environ.get("SMOKE_ACCOUNTS_FILE", DEPLOY / "secrets" / "demo-accounts.txt"))
STATE_FILE = Path(os.environ.get("SMOKE_STATE_FILE", DEPLOY / "secrets" / "smoke-state.json"))
FIXTURE = REPO / "apps" / "viewer" / "tests" / "fixtures" / "demo-house.ifc"
DEMO_PROJECT = "Riverside Clinic (demo)"
DEMO_TASKS = 15


class Failure(Exception):
    pass


def check(condition, message: str) -> None:
    if not condition:
        raise Failure(message)
    print(f"  ok  {message}")


def tls_context() -> ssl.SSLContext | None:
    if not BASE.startswith("https:"):
        return None
    ctx = ssl.create_default_context(cafile=str(CA_FILE))  # verifies chain and host name against our certificate
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)  # a self-signed certificate is its own CA
    return ctx


class Client:
    """A browser-like API client: session and CSRF cookies, Origin header, JSON bodies."""

    def __init__(self) -> None:
        self.jar = CookieJar()
        handlers = [urllib.request.HTTPCookieProcessor(self.jar)]
        if ctx := tls_context():
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        self.opener = urllib.request.build_opener(*handlers)
        self.last_headers: http.client.HTTPMessage | None = None

    def cookie(self, name: str):
        return next((c for c in self.jar if c.name == name), None)

    def request(self, method: str, path: str, body=None, *, data: bytes | None = None, headers=None, timeout=60):
        h = {"Origin": BASE, "Accept": "application/json"} | (headers or {})
        if method not in ("GET", "HEAD") and (token := self.cookie("csrftoken")):
            h["X-CSRFToken"] = token.value
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
        try:
            with self.opener.open(req, timeout=timeout) as r:
                status, raw, self.last_headers = r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            status, raw, self.last_headers = e.code, e.read(), e.headers
        ctype = (self.last_headers.get("Content-Type") or "") if self.last_headers else ""
        return status, (json.loads(raw) if raw and "json" in ctype else raw)

    def ok(self, method: str, path: str, body=None, **kw):
        status, payload = self.request(method, path, body, **kw)
        if not 200 <= status < 300:
            raise Failure(f"{method} {path} → {status}: {payload!r:.300}")
        return payload

    def login(self, username: str, password: str) -> int:
        self.ok("GET", "/api/auth/csrf")
        status, _ = self.request("POST", "/api/auth/login", {"username": username, "password": password})
        return status


def accounts() -> dict[str, tuple[str, str]]:
    """role-or-username → (username, password), from the seed_demo output saved by demo.sh or CI."""
    text = ACCOUNTS_FILE.read_text(encoding="utf-8")
    found: dict[str, tuple[str, str]] = {}
    for role, username, password in re.findall(r"^\s+(owner|manager|logistics|worker)\s+(\S+)\s+(\S+)", text, re.MULTILINE):
        found[username] = (username, password)
        found.setdefault(role, (username, password))
    if "manager" not in found or "demo.electrician" not in found:
        raise Failure(f"no demo accounts in {ACCOUNTS_FILE}")
    return found


def signed_in(who: str) -> Client:
    username, password = accounts()[who]
    c = Client()
    status = c.login(username, password)
    if status != 200:
        raise Failure(f"sign-in as {username} → {status}")
    return c


def padded_ifc(target_bytes: int) -> bytes:
    """The synthetic demo house padded with unreferenced points to `target_bytes`: still a valid IFC file."""
    text = FIXTURE.read_text(encoding="latin-1")
    next_id = max(int(n) for n in re.findall(r"^#(\d+)=", text, re.MULTILINE)) + 1
    head, tail = text.rsplit("ENDSEC;\nEND-ISO-10303-21;", 1)
    lines, size = [], len(text)
    while size < target_bytes:
        line = f"#{next_id}=IFCCARTESIANPOINT((0.,0.,{next_id}.));\n"
        lines.append(line)
        size += len(line)
        next_id += 1
    return (head + "".join(lines) + "ENDSEC;\nEND-ISO-10303-21;" + tail).encode("latin-1")


def raw_post_status(path: str, content_length: int) -> tuple[int, str]:
    """Sends only the headers of a POST announcing `content_length` bytes, and returns the proxy's answer."""
    url = urllib.parse.urlsplit(BASE)
    if url.scheme == "https":
        conn = http.client.HTTPSConnection(url.hostname, url.port or 443, context=tls_context(), timeout=30)
    else:
        conn = http.client.HTTPConnection(url.hostname, url.port or 80, timeout=30)
    try:
        conn.putrequest("POST", path)
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(content_length))
        conn.putheader("Origin", BASE)
        conn.endheaders()
        r = conn.getresponse()
        return r.status, (r.getheader("Server") or "")
    finally:
        conn.close()


# --- stages -------------------------------------------------------------------------------------------------


def stage_basic() -> None:
    c = Client()
    status, page = c.request("GET", "/")
    check(status == 200 and b"<html" in page.lower(), f"viewer served over TLS, certificate valid for {BASE}")
    h = c.last_headers
    check("default-src 'self'" in (h.get("Content-Security-Policy") or ""), "viewer has the Content-Security-Policy")
    check(h.get("X-Frame-Options") == "DENY" and h.get("X-Content-Type-Options") == "nosniff", "framing/sniffing off")
    check(c.ok("GET", "/api/health") == {"status": "ok"}, "API healthy through the proxy (database reachable)")
    status, _ = c.request("GET", "/api/projects/")
    check(status in (401, 403), f"projects need a session ({status})")

    status, _ = c.request("GET", "/admin/login/")
    check(status == 200, "Django admin reachable through the proxy")
    status, css = c.request("GET", "/static/admin/css/base.css")
    check(status == 200 and len(css) > 1000, "collected static files served by nginx")

    fresh = Client()
    status, payload = fresh.request("POST", "/api/auth/login", {"username": "x", "password": "y"})
    text = payload.decode(errors="replace") if isinstance(payload, bytes) else json.dumps(payload)
    check(status == 403 and "CSRF" in text, "POST without a CSRF token refused (403)")
    c.ok("GET", "/api/auth/csrf")
    csrf = c.cookie("csrftoken")
    check(csrf is not None and csrf.secure, "CSRF cookie is Secure")
    status, _ = c.request("POST", "/api/auth/login", {"username": "nobody", "password": "wrong-password-1"})
    check(status == 400, "wrong credentials refused (400)")
    status, payload = c.request(
        "POST", "/api/auth/login", {"username": "nobody", "password": "x"}, headers={"Origin": "https://evil.example"}
    )
    check(status == 403, "a cross-site Origin is refused by the CSRF check (403)")


def stage_basic_session() -> None:
    """Session cookie flags, after a real sign-in (needs the demo accounts)."""
    c = signed_in("manager")
    session = c.cookie("sessionid")
    check(session is not None and session.secure, "session cookie is Secure")
    check(session.has_nonstandard_attr("HttpOnly"), "session cookie is HttpOnly")
    me = c.ok("GET", "/api/auth/me")
    check(me.get("username") == accounts()["manager"][0], "signed in through the proxy")


def stage_limits() -> None:
    model = uuid.uuid4()
    status, server = raw_post_status(f"/api/models/{model}/versions/", 300 * 1024 * 1024)
    check(status == 413 and server.startswith("nginx"), f"300 MB upload refused by the proxy (413 from {server!r})")
    status, server = raw_post_status("/api/auth/login", 2 * 1024 * 1024)
    check(status == 413 and server.startswith("nginx"), "2 MB body on a JSON route refused by the proxy (413)")


def stage_workflow() -> None:
    manager = signed_in("manager")
    project = next((p for p in manager.ok("GET", "/api/projects/") if p["name"] == DEMO_PROJECT), None)
    check(project is not None and project["role"] == "manager", "manager sees the demo project")
    pid = project["id"]
    summary = manager.ok("GET", f"/api/projects/{pid}/tasks/summary/")
    check(
        summary["total"] == DEMO_TASKS and all(summary["by_status"].values()),
        f"demo tasks in all statuses: {summary['by_status']}",
    )

    model = manager.ok("POST", f"/api/projects/{pid}/models/", {"name": "Smoke test model"})
    data = padded_ifc(20 * 1024 * 1024)
    started = time.monotonic()
    version = manager.ok(
        "POST",
        f"/api/models/{model['id']}/versions/",
        data=data,
        headers={"Content-Type": "application/octet-stream", "X-File-Name": "smoke-house.ifc"},
        timeout=300,
    )
    check(version["status"] == "queued", f"20 MB upload accepted in {time.monotonic() - started:.1f} s, queued")
    deadline = time.monotonic() + 300
    while version["status"] in ("queued", "processing") and time.monotonic() < deadline:
        time.sleep(2)
        version = manager.ok("GET", f"/api/versions/{version['id']}/")
    check(version["status"].startswith("ready"), f"ingested by the background worker ({version['status']})")

    elements = manager.ok("GET", f"/api/versions/{version['id']}/elements/")["results"]
    wall = next(e for e in elements if e.get("name") == "Wall South")
    members = manager.ok("GET", f"/api/projects/{pid}/members/")
    electrician = next(m for m in members if m["username"] == "demo.electrician")
    task = manager.ok(
        "POST",
        f"/api/projects/{pid}/tasks/",
        {"version_id": version["id"], "global_id": wall["global_id"], "title": "Smoke test: drill cable entry",
         "assignee_id": electrician["user_id"], "priority": "high"},
    )
    check(task["status"] == "not_started", "manager created a task on an element for the electrician")

    worker = signed_in("demo.electrician")
    mine = worker.ok("GET", f"/api/projects/{pid}/tasks/?page_size=100")["results"]
    check(any(t["id"] == task["id"] for t in mine), "the worker sees the new task")
    check(all(t["assignee"]["username"] == "demo.electrician" for t in mine), "the worker sees only their own tasks")
    status, _ = worker.request("GET", f"/api/projects/{pid}/tasks/summary/")
    check(status == 403, "the worker cannot read the project summary (403)")
    task = worker.ok(
        "POST", f"/api/tasks/{task['id']}/status/", {"row_version": task["row_version"], "status": "in_progress"}
    )
    check(task["status"] == "in_progress", "the worker started the task")

    detail = manager.ok("GET", f"/api/tasks/{task['id']}/")
    check(detail["status"] == "in_progress", "the manager sees the new status")
    check(
        any(e["kind"] == "status" and e["actor"] == "demo.electrician" for e in detail["history"]),
        "the history records the worker's status change",
    )
    overlay = manager.ok("GET", f"/api/versions/{version['id']}/task-overlay/?scope=project")
    colour = next((e["status"] for e in overlay["elements"] if e["global_id"] == wall["global_id"]), None)
    check(colour == "in_progress", "the 3D overlay shows the element in progress")

    status, body = manager.request("GET", f"/api/versions/{version['id']}/file", headers={"Accept": "*/*"}, timeout=120)
    digest = hashlib.sha256(data).hexdigest()
    check(status == 200 and hashlib.sha256(body).hexdigest() == digest, "the stored file downloads byte-identical")

    STATE_FILE.write_text(json.dumps({"project": pid, "task": task["id"], "version": version["id"], "sha256": digest}))
    print(f"  state saved to {STATE_FILE}")


def stage_verify(write: bool) -> None:
    state = json.loads(STATE_FILE.read_text())
    manager = signed_in("manager")
    detail = manager.ok("GET", f"/api/tasks/{state['task']}/")
    check(detail["status"] == "in_progress", "the task and its status survived")
    check(any(e["kind"] == "status" for e in detail["history"]), "its history survived")
    version = manager.ok("GET", f"/api/versions/{state['version']}/")
    check(version["status"].startswith("ready"), "the uploaded version is still ready")
    status, body = manager.request("GET", f"/api/versions/{state['version']}/file", headers={"Accept": "*/*"}, timeout=120)
    check(status == 200 and hashlib.sha256(body).hexdigest() == state["sha256"], "the stored IFC file is intact")
    summary = manager.ok("GET", f"/api/projects/{state['project']}/tasks/summary/")
    check(summary["total"] == DEMO_TASKS + 1, f"all {DEMO_TASKS + 1} tasks are there")
    if write:
        worker = signed_in("demo.electrician")
        t = worker.ok("GET", f"/api/tasks/{state['task']}/")
        t = worker.ok(
            "POST", f"/api/tasks/{state['task']}/status/", {"row_version": t["row_version"], "status": "completed"}
        )
        check(t["status"] == "completed", "the worker completed the task (writes work)")
        check(manager.ok("GET", f"/api/tasks/{state['task']}/")["status"] == "completed", "the manager sees it completed")


def stage_empty() -> None:
    username, password = accounts()["manager"]
    status = Client().login(username, password)
    check(status == 400, f"{username} cannot sign in on the wiped deployment ({status})")


def main(argv: list[str]) -> int:
    stages = {
        "basic": stage_basic,
        "session": stage_basic_session,
        "limits": stage_limits,
        "workflow": stage_workflow,
        "verify": lambda: stage_verify("--write" in argv),
        "empty": stage_empty,
    }
    names = [a for a in argv if not a.startswith("--")]
    unknown = [n for n in names if n not in stages]
    if not names or unknown:
        print(__doc__)
        return 2
    try:
        for name in names:
            print(f"[{name}] {BASE}")
            stages[name]()
    except (Failure, OSError, KeyError, StopIteration) as e:
        print(f"FAILED: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""Checks a running deployment from the outside, over HTTPS through nginx, the way users reach it.

Used by the `compose` CI job (.github/workflows/ci.yml); runs by hand too (Python 3.10+, standard library only):
  python3 deploy/tests/smoke.py basic limits     # TLS, headers, cookies, CSRF, proxy limits
  python3 deploy/tests/smoke.py workflow         # needs the demo data (accounts in deploy/secrets/demo-accounts.txt)
  python3 deploy/tests/smoke.py logistics        # after `workflow`: the materials workflow of v0.4.0
  python3 deploy/tests/smoke.py documents        # after `workflow`: service documents of v0.6.0
  python3 deploy/tests/smoke.py verify [--write] # after a restart / restore: everything from `workflow` and
                                                 # `logistics` is still there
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
  logistics Logistics role and its limits (manager, worker) → the Excel template downloaded, filled in (standard
            library only) and uploaded → preview → confirmation by digest (a wrong digest is refused) → the same
            file again refused → manager requests the material for the demo door task → Logistics approves →
            partial receipt of the imported delivery → reservation → the worker sees the task materially ready
            → issue → balances equal the ledger sums; no commercial data in any manager or worker response
  documents the demo owner creates a project, uploads a 2 MB synthetic PDF (through the proxy's document route,
            above the 1 MB default), the worker reads its text, the owner links and publishes it; search finds the
            page, the file downloads byte-identical with no-store and nosniff, a non-member gets 404
  verify    the state from `workflow` and `logistics` survived (task status and history, version, file bytes,
            demo data, stock figures, ledger sums, import, readiness, the published document, its searchable page
            and PDF bytes); with --write the worker then completes the task, Logistics receives more of the
            delivery and the owner withdraws the document, which then leaves the search (the restored database
            accepts writes)
  empty     no demo account can sign in
"""

from __future__ import annotations

import hashlib
import http.client
import io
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
import zipfile
from datetime import date, timedelta
from http.cookiejar import CookieJar
from pathlib import Path
from xml.sax.saxutils import escape

DEPLOY = Path(__file__).resolve().parents[1]
REPO = DEPLOY.parent
BASE = os.environ.get("SMOKE_BASE_URL", "https://localhost:8443").rstrip("/")
CA_FILE = Path(os.environ.get("SMOKE_CA_FILE", DEPLOY / "certs" / "cert.pem"))
ACCOUNTS_FILE = Path(os.environ.get("SMOKE_ACCOUNTS_FILE", DEPLOY / "secrets" / "demo-accounts.txt"))
STATE_FILE = Path(os.environ.get("SMOKE_STATE_FILE", DEPLOY / "secrets" / "smoke-state.json"))
FIXTURE = REPO / "apps" / "viewer" / "tests" / "fixtures" / "demo-house.ifc"
DEMO_PROJECT = "Riverside Clinic (demo)"
DEMO_TASKS = 15
DOOR_TASK = "Hang door G-01"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
# Never sent to managers or workers. Prices are JSON strings; quoted so timestamps cannot match.
COMMERCIAL_KEYS = ("supplier", "reference", "unit_price", "currency", "delivery_line", "delivery_id", "import_id",
                   "source_import", "close_reason")  # fmt: skip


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
        self.bodies: list[str] = []  # every response body, for the confidentiality checks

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
        if "json" in ctype:
            self.bodies.append(f"{method} {path} {raw.decode(errors='replace')}")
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
    pattern = r"^\s+(owner|manager|logistics|worker)\s+(\S+)\s+(\S+)"
    for role, username, password in re.findall(pattern, text, re.MULTILINE):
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


def synthetic_pdf(lines: list[str], pad_bytes: int = 0) -> bytes:
    """A one-page PDF with the given lines in Helvetica, padded with comment lines to about `pad_bytes`: original,
    fictitious text, standard library only. The cross-reference offsets are computed, so strict readers accept it."""
    text = " ".join(f"({ln.replace(chr(92), '').replace('(', '').replace(')', '')}) Tj T*" for ln in lines)
    stream = f"BT /F1 12 Tf 50 750 Td 16 TL {text} ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> "
        b"/Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    while len(out) < pad_bytes:
        out += b"%" + b"0" * 1022 + b"\n"
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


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
    status, server = raw_post_status(f"/api/projects/{model}/documents/", 150 * 1024 * 1024)
    check(status == 413 and server.startswith("nginx"), "150 MB document upload refused by the proxy (413)")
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


def filled_template(template: bytes, sheets: dict[str, list[list]]) -> bytes:
    """The downloaded template with rows added below each named sheet's header, with the standard library only:
    inline strings and numbers. Each sheet's declared <dimension> is left as it was (stale), as some tools leave
    it; the importer must read every row regardless."""
    src = zipfile.ZipFile(io.BytesIO(template))
    names = dict(re.findall(r'<sheet name="([^"]+)"[^>]*r:id="([^"]+)"', src.read("xl/workbook.xml").decode()))
    rels = dict(re.findall(r'Target="/?([^"]+)" Id="([^"]+)"', src.read("xl/_rels/workbook.xml.rels").decode()))
    rels = {rid: (t if t.startswith("xl/") else f"xl/{t}") for t, rid in rels.items()}
    targets = {rels[names[title]]: rows for title, rows in sheets.items()}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename in targets:
                xml = []
                for r, values in enumerate(targets[info.filename], start=2):
                    cells = []
                    for c, v in enumerate(values):
                        ref = f"{chr(ord('A') + c)}{r}"
                        if isinstance(v, (int, float)):
                            cells.append(f'<c r="{ref}"><v>{v}</v></c>')
                        else:
                            cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(v))}</t></is></c>')
                    xml.append(f'<row r="{r}">{"".join(cells)}</row>')
                data = data.replace(b"</sheetData>", "".join(xml).encode() + b"</sheetData>")
            dst.writestr(info, data)
    return out.getvalue()


def no_commercial_data(client: Client, who: str, values: list[str]) -> None:
    leaks = [f"{k!r} in {b[:80]}" for b in client.bodies for k in COMMERCIAL_KEYS if f'"{k}":' in b]
    leaks += [f"{v!r} in {b[:80]}" for b in client.bodies for v in values if v in b]
    check(client.bodies and not leaks, f"no commercial data in {len(client.bodies)} {who} responses {leaks[:3]}")


def ledger_sums(c: Client, pid: str, material_id: str) -> dict[str, float]:
    rows, page = [], 1
    while True:
        data = c.ok("GET", f"/api/projects/{pid}/inventory/transactions/?material={material_id}&page={page}")
        rows += data["results"]
        if not data["next"]:
            break
        page += 1
    return {k: sum(float(r[f"{k}_delta"]) for r in rows) for k in ("on_hand", "reserved", "issued")}


def check_stock(c: Client, pid: str, material_id: str, expected: dict[str, str], when: str) -> None:
    m = c.ok("GET", f"/api/materials/{material_id}/")
    figures = {k: m[k] for k in expected}
    check(figures == expected, f"{when}: stock figures {figures}")
    sums = ledger_sums(c, pid, material_id)
    check(
        all(abs(sums[k] - float(m[k])) < 1e-9 for k in ("on_hand", "reserved", "issued")),
        f"{when}: on hand, reserved and issued equal the ledger sums {sums}",
    )


def stage_logistics() -> None:
    logistics = signed_in("demo.logistics")
    manager = signed_in("manager")
    worker = signed_in("demo.installer")
    project = next((p for p in logistics.ok("GET", "/api/projects/") if p["name"] == DEMO_PROJECT), None)
    check(project is not None and project["role"] == "logistics", "demo.logistics signs in with the Logistics role")
    pid = project["id"]
    summary = logistics.ok("GET", f"/api/projects/{pid}/logistics/summary/")
    counts = f"{summary['pending_reviews']} awaiting review, {summary['overdue_lines']} overdue delivery lines"
    check(summary["materials"] >= 11, f"Logistics overview: {summary['materials']} materials, {counts}")
    for path in ("tasks/", "members/"):
        status, _ = logistics.request("GET", f"/api/projects/{pid}/{path}")
        check(status == 403, f"Logistics cannot read {path} (403)")
    for path in ("logistics/summary/", "imports/", "suppliers/", "deliveries/", "imports/template/"):
        status, _ = manager.request("GET", f"/api/projects/{pid}/{path}")
        check(status == 403, f"a manager cannot read {path} (403)")
    status, _ = worker.request("GET", f"/api/projects/{pid}/materials/")
    check(status == 403, "a worker cannot read the catalog or stock (403)")

    # The template, filled in and imported.
    status, template = logistics.request("GET", f"/api/projects/{pid}/imports/template/", headers={"Accept": "*/*"})
    ctype = logistics.last_headers.get("Content-Type") or ""
    check(status == 200 and ctype.startswith(XLSX) and template[:2] == b"PK", "Excel template downloaded")
    tag = uuid.uuid4().hex[:6].upper()
    code, reference, supplier, price = f"SMOKE-BRK-{tag}", f"SMK-{tag}", f"Smoke Supplier {tag}", 3.25
    expected = (date.today() + timedelta(days=3)).isoformat()
    workbook = filled_template(template, {
        "Materials": [[code, "Smoke test bracket", "pcs", "Smoke test"]],
        "OpeningStock": [[code, 5]],
        "Deliveries": [[reference, supplier, code, 10, expected, price]],
    })  # fmt: skip
    upload = {"Content-Type": XLSX, "X-File-Name": f"smoke-{tag}.xlsx"}
    preview = logistics.ok("POST", f"/api/projects/{pid}/imports/", data=workbook, headers=upload)
    s = preview["summary"]
    check(
        preview["status"] == "preview" and (s["materials_new"], s["opening_stock"], s["delivery_lines"], s["errors"])
        == (1, 1, 1, 0),
        f"workbook previewed, nothing applied yet: {s}",
    )
    status, payload = logistics.request("POST", f"/api/imports/{preview['id']}/confirm/", {"digest": "0" * 64})
    check(status == 409 and payload["code"] == "preview_changed", "a confirmation naming another preview is refused")
    applied = logistics.ok("POST", f"/api/imports/{preview['id']}/confirm/", {"digest": preview["digest"]})
    check(applied["status"] == "applied", "preview confirmed and applied")
    status, payload = logistics.request("POST", f"/api/projects/{pid}/imports/", data=workbook, headers=upload)
    check(status == 409 and payload["code"] == "already_imported", "the same file again is refused (409)")
    material = logistics.ok("GET", f"/api/projects/{pid}/materials/?q={code}")["results"][0]
    check((material["on_hand"], material["incoming"]) == ("5", "10"), "opening stock 5 on hand, 10 incoming")

    # The manager requests the material for the demo door task; Logistics approves.
    door = next(t for t in manager.ok("GET", f"/api/projects/{pid}/tasks/?page_size=100")["results"]
                if t["title"] == DOOR_TASK)  # fmt: skip
    task = manager.ok("POST", f"/api/tasks/{door['id']}/materials/", {"material_id": material["id"], "quantity": "8"})
    req = next(r for r in task["requirements"] if r["material"]["code"] == code)
    check(req["status"] == "pending_review", f"manager requested 8 × {code} for “{DOOR_TASK}”")
    task = logistics.ok("POST", f"/api/requirements/{req['id']}/review/", {"row_version": req["row_version"],
                                                                         "decision": "approve"})  # fmt: skip
    req = next(r for r in task["requirements"] if r["id"] == req["id"])
    check(req["status"] == "approved", "Logistics approved the request")
    mine = worker.ok("GET", f"/api/tasks/{door['id']}/materials/")
    shown = next(r for r in mine["requirements"] if r["material"]["code"] == code)
    # 5 in stock and 10 on order: the last of the 8 comes with the delivery, so that is the estimate.
    check(shown["missing"] == "8" and shown["estimate"] == {"source": "incoming", "date": expected}
          and "available" not in shown, f"the worker sees what is missing and its estimate, not the stock: "
          f"{shown['estimate']}")  # fmt: skip

    # Partial receipt, reservation, readiness, issue.
    delivery = next(d for d in logistics.ok("GET", f"/api/projects/{pid}/deliveries/")["results"]
                    if d["reference"] == reference)  # fmt: skip
    line = delivery["lines"][0]
    moved = logistics.ok("POST", f"/api/projects/{pid}/inventory/transactions/", {
        "kind": "receipt", "delivery_line_id": line["id"], "quantity": "4", "row_version": line["row_version"],
        "request_id": str(uuid.uuid4())})  # fmt: skip
    line = moved["delivery_line"]
    check((line["received"], line["remaining"], line["status"]) == ("4", "6", "partially_received"),
          "partial receipt: 4 of 10 received, 6 still incoming")  # fmt: skip
    moved = logistics.ok("POST", f"/api/projects/{pid}/inventory/transactions/", {
        "kind": "reserve", "requirement_id": req["id"], "quantity": "8", "row_version": req["row_version"],
        "request_id": str(uuid.uuid4())})  # fmt: skip
    check(moved["requirement"]["reserved"] == "8", "8 reserved for the door task")
    check(moved["readiness"]["state"] == "ready", "the door task is materially ready")
    mine = next(t for t in worker.ok("GET", f"/api/projects/{pid}/tasks/?page_size=100")["results"]
                if t["id"] == door["id"])  # fmt: skip
    check(mine["readiness"]["state"] == "ready", "the worker sees the task materially ready")
    req = moved["requirement"]
    moved = logistics.ok("POST", f"/api/projects/{pid}/inventory/transactions/", {
        "kind": "issue", "requirement_id": req["id"], "quantity": "8", "row_version": req["row_version"],
        "request_id": str(uuid.uuid4())})  # fmt: skip
    check(moved["requirement"]["issued"] == "8", "8 issued to the door task")
    stock = {"on_hand": "1", "reserved": "0", "issued": "8", "incoming": "6"}
    check_stock(logistics, pid, material["id"], stock, "after the issue")

    values = [supplier, reference, f'"{price:.2f}"', f"smoke-{tag}.xlsx", "Demo Supplier", "DEL-A-", "DEL-B-"]
    manager.ok("GET", f"/api/tasks/{door['id']}/materials/")
    manager.ok("GET", f"/api/projects/{pid}/materials/?q={code}")
    manager.ok("GET", f"/api/projects/{pid}/requirements/")
    manager.ok("GET", f"/api/projects/{pid}/tasks/summary/")
    manager.ok("GET", f"/api/tasks/{door['id']}/")
    worker.ok("GET", f"/api/projects/{pid}/tasks/mine/summary/")
    worker.ok("GET", f"/api/tasks/{door['id']}/")
    no_commercial_data(manager, "manager", values)
    no_commercial_data(worker, "worker", values)

    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    state["logistics"] = {"project": pid, "material": material["id"], "line": line["id"], "import": preview["id"],
                          "task": door["id"], "stock": stock, "values": values}  # fmt: skip
    STATE_FILE.write_text(json.dumps(state))
    print(f"  state saved to {STATE_FILE}")


def verify_logistics(state: dict, write: bool) -> None:
    logistics = signed_in("demo.logistics")
    pid = state["project"]
    check_stock(logistics, pid, state["material"], state["stock"], "after restart or restore")
    check(logistics.ok("GET", f"/api/imports/{state['import']}/")["status"] == "applied", "the import is still applied")
    worker = signed_in("demo.installer")
    task = worker.ok("GET", f"/api/tasks/{state['task']}/materials/")
    check(task["readiness"]["state"] == "ready", "the worker still sees the door task materially ready")
    no_commercial_data(worker, "worker", state["values"])
    if write:
        line = logistics.ok("GET", f"/api/projects/{pid}/deliveries/?open=1")["results"]
        line = next(ln for d in line for ln in d["lines"] if ln["id"] == state["line"])
        logistics.ok("POST", f"/api/projects/{pid}/inventory/transactions/", {
            "kind": "receipt", "delivery_line_id": line["id"], "quantity": "2", "row_version": line["row_version"],
            "request_id": str(uuid.uuid4())})  # fmt: skip
        stock = {"on_hand": "3", "reserved": "0", "issued": "8", "incoming": "4"}
        check_stock(logistics, pid, state["material"], stock, "after a receipt on the restored database")


DOC_WORD = "zephyrine"  # an invented word: only the smoke document contains it


def stage_documents() -> None:
    owner = signed_in("owner")
    project = owner.ok("POST", "/api/projects/", {"name": "Smoke test documents"})
    pid = project["id"]
    data = synthetic_pdf(
        ["Smoke test pump P-1 (synthetic)", f"Replace the {DOC_WORD} gasket every 3 years.", "Tighten crosswise."],
        pad_bytes=2 * 1024 * 1024,
    )
    meta = urllib.parse.quote(json.dumps({"title": "Smoke test pump manual", "category": "manual", "language": "en"}))
    started = time.monotonic()
    doc = owner.ok(
        "POST",
        f"/api/projects/{pid}/documents/?meta={meta}",
        data=data,
        headers={"Content-Type": "application/pdf", "X-File-Name": "smoke-pump.pdf"},
        timeout=300,
    )
    check(doc["pending_revision"] is not None, f"2 MB PDF accepted through the proxy in {time.monotonic() - started:.1f} s")
    deadline = time.monotonic() + 120
    while doc["pending_revision"]["extraction_state"] in ("queued", "running", "deferred") and time.monotonic() < deadline:
        time.sleep(1)
        doc = owner.ok("GET", f"/api/documents/{doc['id']}/")
    rev = doc["pending_revision"]
    check(rev["extraction_state"] == "ready", f"the worker read the text ({rev['extraction_state']})")
    doc = owner.ok("POST", f"/api/documents/{doc['id']}/links/",
                   {"row_version": doc["row_version"], "target": {"kind": "project"}})  # fmt: skip
    rev = owner.ok("GET", f"/api/document-revisions/{rev['id']}/")
    owner.ok("POST", f"/api/document-revisions/{rev['id']}/publish/", {"row_version": rev["row_version"], "applies": True})
    doc = owner.ok("GET", f"/api/documents/{doc['id']}/")
    check(doc["current_revision"]["id"] == rev["id"], "linked to the building and published after confirmation")
    hits = owner.ok("GET", f"/api/projects/{pid}/documents/search/?q={DOC_WORD}")
    check(hits["count"] == 1 and hits["results"][0]["page"] == 1, "search finds the page")
    status, body = owner.request("GET", f"/api/document-revisions/{rev['id']}/file", headers={"Accept": "*/*"})
    h = owner.last_headers
    digest = hashlib.sha256(data).hexdigest()
    check(status == 200 and hashlib.sha256(body).hexdigest() == digest, "the PDF downloads byte-identical")
    check("no-store" in (h.get("Cache-Control") or "") and h.get("X-Content-Type-Options") == "nosniff",
          "the PDF is not cached and not sniffed")  # fmt: skip
    outsider = signed_in("manager")
    status, _ = outsider.request("GET", f"/api/documents/{doc['id']}/")
    check(status == 404, "a user outside the project gets 404")
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    state["documents"] = {"project": pid, "document": doc["id"], "revision": rev["id"], "sha256": digest}
    STATE_FILE.write_text(json.dumps(state))


def verify_documents(state: dict, write: bool) -> None:
    owner = signed_in("owner")
    doc = owner.ok("GET", f"/api/documents/{state['document']}/")
    check(doc["current_revision"]["id"] == state["revision"], "the published document survived")
    hits = owner.ok("GET", f"/api/projects/{state['project']}/documents/search/?q={DOC_WORD}")
    check(hits["count"] == 1, "its page is still found")
    status, body = owner.request("GET", f"/api/document-revisions/{state['revision']}/file", headers={"Accept": "*/*"})
    check(status == 200 and hashlib.sha256(body).hexdigest() == state["sha256"], "the stored PDF is intact")
    if write:
        owner.ok("POST", f"/api/documents/{state['document']}/withdraw/",
                 {"row_version": doc["row_version"], "reason": "Smoke test: withdrawn after the restore."})  # fmt: skip
        hits = owner.ok("GET", f"/api/projects/{state['project']}/documents/search/?q={DOC_WORD}")
        check(hits["count"] == 0, "the owner withdrew it, and the search no longer finds it (writes work)")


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
    if "logistics" in state:
        verify_logistics(state["logistics"], write)
    if "documents" in state:
        verify_documents(state["documents"], write)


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
        "logistics": stage_logistics,
        "documents": stage_documents,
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

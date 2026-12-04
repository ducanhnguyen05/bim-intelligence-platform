"""Permission matrix: every API route x {anonymous, owner, manager, logistics, worker, viewer, stranger} -> expected
status.

test_every_api_route_is_in_the_matrix fails when a route is added without an entry here, so no endpoint can
ship untested. Strangers get 404 (never 403) so other users' resources do not reveal their existence.
"""

import uuid
from datetime import timedelta

import pytest
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver
from django.utils import timezone

from assistant.models import AiProposal
from bim.ingest import ingest
from logistics import importer
from logistics import services as logistics
from projects.models import ProjectMembership
from projects.services import add_version
from tasks.services import create_task

from .ifc_edits import MINIMAL_IFC4, WALL_SOUTH, demo_bytes
from .logistics_helpers import SOON

pytestmark = pytest.mark.django_db

ANON, OWNER, MANAGER, WORKER, VIEWER, STRANGER = "anon", "owner", "manager", "worker", "viewer", "stranger"
LOGISTICS = "logistics"
ROLES = (OWNER, MANAGER, LOGISTICS, WORKER, VIEWER)
RECEIPT_ID = "6f2d0a7e-3c51-4b8e-9a43-1d2e5f6a7b8c"


def read(ok=200):
    """Readable by every member; anonymous 401, non-members 404."""
    return {ANON: 401, **dict.fromkeys(ROLES, ok), STRANGER: 404}


def own(ok=200):
    """Only the requesting user (the owner here); every other member gets 404, as a stranger does."""
    return {ANON: 401, **dict.fromkeys(ROLES, 404), OWNER: ok, STRANGER: 404}


def write(ok, *allowed):
    """Changeable by the listed roles only; other members 403."""
    members = {r: (ok if r in allowed else 403) for r in ROLES}
    return {ANON: 401, **members, STRANGER: 404}


# name: [(method, path template, body, {who: status})]
MATRIX = {
    "project-list": [
        ("get", "/api/projects/", None, {ANON: 401, **dict.fromkeys(ROLES, 200), STRANGER: 200}),
        ("post", "/api/projects/", {"name": "New"}, {ANON: 401, **dict.fromkeys(ROLES, 201), STRANGER: 201}),
    ],
    "project-detail": [
        ("get", "/api/projects/{p}/", None, read()),
        ("patch", "/api/projects/{p}/", {"name": "Renamed"}, write(200, OWNER)),
        ("delete", "/api/projects/{p}/", None, write(204, OWNER)),
    ],
    "model-list": [
        ("get", "/api/projects/{p}/models/", None, read()),
        ("post", "/api/projects/{p}/models/", {"name": "MEP"}, write(201, OWNER, MANAGER)),
    ],
    "model-detail": [
        ("get", "/api/models/{m}/", None, read()),
        ("patch", "/api/models/{m}/", {"name": "Arch"}, write(200, OWNER, MANAGER)),
    ],
    "version-list": [
        ("get", "/api/models/{m}/versions/", None, read()),
        ("upload", "/api/models/{m}/versions/", None, write(201, OWNER, MANAGER)),
    ],
    "object-detail": [
        ("get", "/api/models/{m}/objects/{g}/", None, read()),
    ],
    "version-detail": [
        ("get", "/api/versions/{v}/", None, read()),
    ],
    "version-retry": [  # the version is ready, so those allowed get 409 (only failed versions can be retried)
        ("post", "/api/versions/{v}/retry/", {}, write(409, OWNER, MANAGER)),
    ],
    "version-file": [
        ("get", "/api/versions/{v}/file", None, read()),
    ],
    "element-list": [
        ("get", "/api/versions/{v}/elements/", None, read()),
    ],
    "element-detail": [
        ("get", "/api/versions/{v}/elements/{g}/", None, read()),
    ],
    # --- v0.3.0: members, tasks, identity review ---
    "member-list": [
        ("get", "/api/projects/{p}/members/", None, write(200, OWNER, MANAGER)),
        ("post", "/api/projects/{p}/members/", {"username": "newbie", "role": "worker"}, write(201, OWNER)),
    ],
    "member-detail": [  # the target is the viewer member: owners manage anyone, every member may leave
        ("patch", "/api/projects/{p}/members/{c}/", {"role": "worker"}, write(200, OWNER)),
        ("delete", "/api/projects/{p}/members/{c}/", None, write(200, OWNER, VIEWER)),
    ],
    "task-list": [
        ("get", "/api/projects/{p}/tasks/", None, write(200, OWNER, MANAGER, WORKER)),
        (
            "post",
            "/api/projects/{p}/tasks/",
            {"version_id": "{v}", "global_id": "{g}", "title": "Paint", "assignee_id": "{w}"},
            write(201, OWNER, MANAGER),
        ),
    ],
    "task-summary": [
        ("get", "/api/projects/{p}/tasks/summary/", None, write(200, OWNER, MANAGER)),
    ],
    "task-mine-summary": [
        ("get", "/api/projects/{p}/tasks/mine/summary/", None, write(200, WORKER)),
    ],
    "task-detail": [  # the task is assigned to the worker
        ("get", "/api/tasks/{t}/", None, write(200, OWNER, MANAGER, WORKER)),
        ("patch", "/api/tasks/{t}/", {"row_version": 1, "title": "Plaster"}, write(200, OWNER, MANAGER)),
    ],
    "task-status": [
        (
            "post",
            "/api/tasks/{t}/status/",
            {"row_version": 1, "status": "in_progress"},
            write(200, OWNER, MANAGER, WORKER),
        ),
    ],
    "task-overlay": [
        ("get", "/api/versions/{v}/task-overlay/?scope=project", None, write(200, OWNER, MANAGER)),
        ("get", "/api/versions/{v}/task-overlay/?scope=mine", None, write(200, WORKER)),
    ],
    "object-confirm-identity": [  # the element is not flagged, so those allowed get 409
        (
            "post",
            "/api/models/{m}/objects/{g}/confirm-identity/",
            {"version_id": "{v}", "note": "Checked on site against the drawings."},
            write(409, OWNER, MANAGER),
        ),
    ],
    # --- v0.4.0: logistics (ADR-004) ---
    "material-list": [
        ("get", "/api/projects/{p}/materials/", None, write(200, OWNER, MANAGER, LOGISTICS)),
        ("post", "/api/projects/{p}/materials/", {"code": "SCREW-4X40", "name": "Screw", "unit": "pcs"},
         write(201, OWNER, LOGISTICS)),
    ],
    "material-detail": [
        ("get", "/api/materials/{mat}/", None, write(200, OWNER, MANAGER, LOGISTICS)),
        ("patch", "/api/materials/{mat}/", {"row_version": 1, "name": "Steel hinge"}, write(200, OWNER, LOGISTICS)),
    ],
    "inventory-transactions": [
        ("get", "/api/projects/{p}/inventory/transactions/", None, write(200, OWNER, LOGISTICS)),
        ("post", "/api/projects/{p}/inventory/transactions/",
         {"kind": "receipt", "delivery_line_id": "{dl}", "quantity": "5", "row_version": 1, "request_id": RECEIPT_ID},
         write(201, OWNER, LOGISTICS)),
    ],
    "supplier-list": [
        ("get", "/api/projects/{p}/suppliers/", None, write(200, OWNER, LOGISTICS)),
        ("post", "/api/projects/{p}/suppliers/", {"name": "Other Supplies"}, write(201, OWNER, LOGISTICS)),
    ],
    "delivery-list": [
        ("get", "/api/projects/{p}/deliveries/", None, write(200, OWNER, LOGISTICS)),
        ("post", "/api/projects/{p}/deliveries/",
         {"supplier_id": "{s}", "reference": "PO-2", "lines": [
             {"material_id": "{mat}", "ordered_quantity": "3", "expected_date": "{soon}"}]},
         write(201, OWNER, LOGISTICS)),
    ],
    "delivery-detail": [
        ("get", "/api/deliveries/{d}/", None, write(200, OWNER, LOGISTICS)),
    ],
    "delivery-line-detail": [
        ("patch", "/api/delivery-lines/{dl}/", {"row_version": 1, "expected_date": "{later}"},
         write(200, OWNER, LOGISTICS)),
    ],
    "task-materials": [  # the task is assigned to the worker
        ("get", "/api/tasks/{t}/materials/", None, write(200, OWNER, MANAGER, LOGISTICS, WORKER)),
        ("post", "/api/tasks/{t}/materials/", {"material_id": "{mat2}", "quantity": "1"}, write(201, OWNER, MANAGER)),
    ],
    "requirement-detail": [
        ("patch", "/api/requirements/{r}/", {"row_version": 1, "quantity": "3"}, write(200, OWNER, MANAGER)),
    ],
    "requirement-cancel": [
        ("post", "/api/requirements/{r}/cancel/", {"row_version": 1}, write(200, OWNER, MANAGER)),
    ],
    "requirement-review": [
        ("post", "/api/requirements/{r}/review/", {"row_version": 1, "decision": "approve"},
         write(200, OWNER, LOGISTICS)),
    ],
    "requirement-list": [
        ("get", "/api/projects/{p}/requirements/", None, write(200, OWNER, MANAGER, LOGISTICS)),
    ],
    "import-template": [
        ("get", "/api/projects/{p}/imports/template/", None, write(200, OWNER, LOGISTICS)),
    ],
    "import-list": [
        ("get", "/api/projects/{p}/imports/", None, write(200, OWNER, LOGISTICS)),
        ("xlsx", "/api/projects/{p}/imports/", None, write(201, OWNER, LOGISTICS)),
    ],
    "import-detail": [
        ("get", "/api/imports/{imp}/", None, write(200, OWNER, LOGISTICS)),
    ],
    "import-confirm": [
        ("post", "/api/imports/{imp}/confirm/", {"digest": "{digest}"}, write(200, OWNER, LOGISTICS)),
    ],
    "logistics-summary": [
        ("get", "/api/projects/{p}/logistics/summary/", None, write(200, OWNER, LOGISTICS)),
    ],
    # The assistant is off by default (AI_ENABLED=False, project ai_mode disabled): members get 409 ai_disabled.
    "assistant-status": [
        ("get", "/api/projects/{p}/assistant/", None, read()),
    ],
    "assistant-ask": [
        ("post", "/api/projects/{p}/assistant/ask/", {"question": "Overdue tasks?"}, read(409)),
    ],
    "assistant-targets": [
        ("post", "/api/projects/{p}/assistant/targets/", {"conversation": "x", "refs": ["E1"]}, read(409)),
    ],
    "assistant-cancel": [  # a cancel flag is namespaced by the caller; it never touches another user's run
        ("post", "/api/assistant/runs/" + RECEIPT_ID + "/cancel/", {}, {ANON: 401, **dict.fromkeys(ROLES, 202),
                                                                         STRANGER: 202}),
    ],
    # CP3 proposals: each member lists only their own; a proposal is visible to and decided by its requester only.
    # The assistant is off for this project, so even the requester cannot confirm (409 ai_disabled); rejecting
    # changes nothing and stays possible.
    "assistant-proposals": [
        ("get", "/api/projects/{p}/assistant/proposals/", None, read()),
    ],
    "assistant-proposal": [
        ("get", "/api/assistant/proposals/{prop}/", None, own()),
    ],
    "assistant-proposal-confirm": [
        ("post", "/api/assistant/proposals/{prop}/confirm/", {}, own(409)),
    ],
    "assistant-proposal-reject": [
        ("post", "/api/assistant/proposals/{prop}/reject/", {}, own(200)),
    ],
}  # fmt: skip


def import_workbook(code: str) -> bytes:
    """A one-row Materials workbook."""
    from .test_logistics_import import workbook

    return workbook(materials=[[code, "Imported material", "pcs"]])


def fill(body, world):
    """Replace "{key}" values in a request body with the world's values (ids keep their type)."""
    if isinstance(body, dict):
        return {k: fill(v, world) for k, v in body.items()}
    if isinstance(body, list):
        return [fill(v, world) for v in body]
    if isinstance(body, str) and body.startswith("{") and body.endswith("}"):
        value = world[body[1:-1]]
        return value if isinstance(value, int) else str(value)
    return body


# Routes meant to be used without signing in; their behaviour is tested in test_api.py.
PUBLIC = {"health", "auth-csrf", "auth-me", "auth-login", "auth-logout", "auth-register"}

CASES = [
    pytest.param(name, method, path, body, who, expected, id=f"{name}-{method}-{who}")
    for name, rows in MATRIX.items()
    for method, path, body, statuses in rows
    for who, expected in statuses.items()
]


def api_route_names(patterns=None, prefix=""):
    names = set()
    for p in patterns if patterns is not None else get_resolver().url_patterns:
        if isinstance(p, URLResolver):
            names |= api_route_names(p.url_patterns, prefix + str(p.pattern))
        elif isinstance(p, URLPattern) and (prefix + str(p.pattern)).startswith("api/"):
            names.add(p.name)
    return names


def test_every_api_route_is_in_the_matrix():
    assert api_route_names() == set(MATRIX) | PUBLIC


@pytest.fixture
def world(tmp_path, settings, project, ifc_model, alice, bob, make_user):
    settings.STORAGE_ROOT = tmp_path / "storage"
    users = {OWNER: alice, STRANGER: bob}
    for role, name in ((MANAGER, "maria"), (LOGISTICS, "lena"), (WORKER, "wendy"), (VIEWER, "carol")):
        users[role] = make_user(name)
        ProjectMembership.objects.create(project=project, user=users[role], role=role)
    make_user("newbie")
    version, _ = add_version(ifc_model, alice, [demo_bytes()], "house.ifc")
    ingest(version.pk)
    task = create_task(
        alice, project, version_id=version.pk, global_id=WALL_SOUTH, title="Tile", assignee_id=users[WORKER].pk
    )
    hinge = logistics.create_material(alice, project, code="HINGE-01", name="Hinge", unit="pcs")
    handle = logistics.create_material(alice, project, code="HANDLE-01", name="Handle", unit="pcs")
    logistics.record_opening_stock(alice, project, hinge.pk, "10")
    supplier = logistics.create_supplier(alice, project, "Acme Hardware Ltd")
    delivery = logistics.create_delivery(alice, project, supplier_id=str(supplier.pk), reference="PO-1", lines=[
        {"material_id": str(hinge.pk), "ordered_quantity": "30", "expected_date": SOON.isoformat()}])  # fmt: skip
    requirement = logistics.add_requirement(alice, task.pk, material_id=str(hinge.pk), quantity="2")
    preview = importer.create_preview(alice, project, import_workbook("PRE-1"), "pre.xlsx")
    now = timezone.now()
    proposal = AiProposal.objects.create(
        project=project, user=alice, role=OWNER, kind="update_task", run_ref=uuid.uuid4(), sequence=1,
        args={"task_id": str(task.pk), "fields": {"priority": "high"}, "status": None, "comment": ""},
        preview={"task": {"title": "Tile"}, "changes": [{"field": "priority", "from": "normal", "to": "high"}]},
        expected={"task_row_version": task.row_version}, provider="fake", model="scripted",
        created_at=now, expires_at=now + timedelta(minutes=15),
    )  # fmt: skip
    return {
        "p": project.pk,
        "m": ifc_model.pk,
        "v": version.pk,
        "g": WALL_SOUTH,
        "t": task.pk,
        "w": users[WORKER].pk,
        "c": users[VIEWER].pk,
        "soon": SOON.isoformat(),
        "later": (SOON + timedelta(days=30)).isoformat(),
        "mat": hinge.pk,
        "mat2": handle.pk,
        "s": supplier.pk,
        "d": delivery.pk,
        "dl": delivery.lines.get().pk,
        "r": requirement.pk,
        "imp": preview.pk,
        "digest": preview.digest,
        "prop": proposal.pk,
        "users": users,
    }


@pytest.mark.parametrize(("name", "method", "path", "body", "who", "expected"), CASES)
def test_permission_matrix(world, name, method, path, body, who, expected):
    client = Client()
    if who != ANON:
        client.force_login(world["users"][who])
    url = path.format(**world)
    if method == "upload":
        r = client.post(url, MINIMAL_IFC4, content_type="application/octet-stream", headers={"X-File-Name": "new.ifc"})
    elif method == "xlsx":
        r = client.post(url, import_workbook("UP-1"), content_type=importer.XLSX)
    elif method == "get":
        r = client.get(url)
    else:
        r = getattr(client, method)(url, fill(body, world), content_type="application/json")
    assert r.status_code == expected, (r.status_code, getattr(r, "data", None))
    if expected == 401:
        assert r.headers.get("WWW-Authenticate")


# --- CSRF (review finding C3): every state-changing route refuses a request without the CSRF token -----------

MUTATING = [
    pytest.param(method, path, body, id=f"{name}-{method}")
    for name, rows in MATRIX.items()
    for method, path, body, _ in rows
    if method not in {"get"}
] + [
    pytest.param("post", "/api/auth/logout", {}, id="auth-logout-post"),
    pytest.param("post", "/api/auth/login", {"username": "alice", "password": "x"}, id="auth-login-post"),
    pytest.param("post", "/api/auth/register", {"username": "newbie", "password": "x" * 20}, id="auth-register-post"),
]


def state_of(world):
    from django.contrib.auth import get_user_model

    from bim.models import BimObject
    from logistics.models import Delivery, DeliveryLine, InventoryTxn, Material, MaterialImport, StockBalance, Supplier
    from logistics.models import TaskMaterialRequirement as Requirement
    from projects.models import IfcModel, ModelVersion, Project
    from tasks.models import Task, TaskEvent

    return {
        "projects": sorted(Project.objects.values_list("name", "description")),
        "models": sorted(IfcModel.objects.values_list("name", flat=True)),
        "versions": sorted(ModelVersion.objects.values_list("number", "status")),
        "users": get_user_model().objects.count(),
        "memberships": sorted(ProjectMembership.objects.values_list("user__username", "role")),
        "tasks": sorted(Task.objects.values_list("title", "status", "row_version", "assignee_id")),
        "events": TaskEvent.objects.count(),
        "review": sorted(BimObject.objects.values_list("global_id", "needs_review", "review_reasons")),
        "materials": sorted(Material.objects.values_list("code", "name", "unit", "archived_at", "row_version")),
        "balances": sorted(StockBalance.objects.values_list("material__code", "on_hand", "reserved", "issued")),
        "suppliers": sorted(Supplier.objects.values_list("name", flat=True)),
        "deliveries": sorted(Delivery.objects.values_list("reference", flat=True)),
        "lines": sorted(
            DeliveryLine.objects.values_list("received_quantity", "expected_date", "closed_at", "row_version")
        ),
        "requirements": sorted(
            Requirement.objects.values_list("status", "required_quantity", "reserved_quantity", "row_version")
        ),
        "ledger": InventoryTxn.objects.count(),
        "imports": sorted(MaterialImport.objects.values_list("file_name", "status")),
    }


def send(client, method, url, body, **extra):
    if method == "xlsx":
        return client.post(url, import_workbook("UP-1"), content_type=importer.XLSX, **extra)
    if method == "upload":
        return client.post(
            url, MINIMAL_IFC4, content_type="application/octet-stream", headers={"X-File-Name": "n.ifc"}, **extra
        )
    return getattr(client, method)(url, body, content_type="application/json", **extra)


@pytest.mark.parametrize(("method", "path", "body"), MUTATING)
def test_state_changing_requests_without_a_csrf_token_are_refused(world, settings, method, path, body):
    settings.ALLOW_SIGNUP = True
    client = Client(enforce_csrf_checks=True)
    if not path.startswith(("/api/auth/login", "/api/auth/register")):
        client.force_login(world["users"][OWNER])
    client.get("/api/auth/csrf")  # the cookie is present; only the header is missing
    before = state_of(world)
    r = send(client, method, path.format(**world), fill(body, world))
    assert r.status_code == 403, (r.status_code, getattr(r, "data", None))
    assert state_of(world) == before
    if path == "/api/auth/logout":
        assert client.get("/api/auth/me").json()["authenticated"] is True


def test_the_csrf_check_accepts_the_token_from_the_cookie(world):
    client = Client(enforce_csrf_checks=True)
    client.force_login(world["users"][OWNER])
    token = client.get("/api/auth/csrf").json()["csrfToken"]
    r = client.post("/api/projects/", {"name": "With token"}, content_type="application/json", HTTP_X_CSRFTOKEN=token)
    assert r.status_code == 201


# --- project list isolation (review finding C3) ------------------------------------------------------------------


def test_the_project_list_shows_only_the_users_own_projects(world, make_user):
    from projects.services import create_project

    create_project(world["users"][STRANGER], "Bob's own", "")
    listed = {}
    for who in (OWNER, VIEWER, STRANGER):
        client = Client()
        client.force_login(world["users"][who])
        listed[who] = sorted((p["name"], p["role"]) for p in client.get("/api/projects/").json())
    project_name = ProjectMembership.objects.get(user=world["users"][OWNER]).project.name
    assert listed == {
        OWNER: [(project_name, "owner")],
        VIEWER: [(project_name, "viewer")],
        STRANGER: [("Bob's own", "owner")],
    }
    newcomer = Client()
    newcomer.force_login(make_user("dave"))
    assert newcomer.get("/api/projects/").json() == []

"""Permission matrix: every API route x {anonymous, the seven project roles, stranger} -> expected status.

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
from service import plans
from service import services as service
from tasks.services import create_task

from .ifc_edits import COLUMN, GID, MINIMAL_IFC4, WALL_SOUTH, demo_bytes
from .logistics_helpers import SOON

PDF = __import__("documents.synthetic", fromlist=["leaflet"]).leaflet("Permission test", ["A new revision."])

pytestmark = pytest.mark.django_db

ANON, OWNER, MANAGER, WORKER, VIEWER, STRANGER = "anon", "owner", "manager", "worker", "viewer", "stranger"
LOGISTICS, FACILITY, TECHNICIAN = "logistics", "facility_manager", "technician"
ROLES = (OWNER, MANAGER, LOGISTICS, WORKER, VIEWER, FACILITY, TECHNICIAN)
SERVICE = (OWNER, FACILITY)
SLAB = GID["Ground Slab"]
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
        # The world has service documents, which are never deleted (CP3-D10): the owner gets 409 has_documents.
        # Deleting a project without documents: test_api.py.
        ("delete", "/api/projects/{p}/", None, write(409, OWNER)),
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
    # --- v0.6.0: service management (ADR-006). The orders, requests and the record are the technician's own ---
    "service-summary": [
        ("get", "/api/projects/{p}/service/summary/", None, write(200, *SERVICE, TECHNICIAN)),
    ],
    "service-people": [
        ("get", "/api/projects/{p}/service/people/", None, write(200, *SERVICE)),
    ],
    "asset-list": [
        ("get", "/api/projects/{p}/assets/", None, write(200, *SERVICE, TECHNICIAN)),
        ("post", "/api/projects/{p}/assets/", {"version_id": "{v}", "global_id": "{g3}", "code": "S-3", "name": "Slab"},
         write(201, *SERVICE)),
    ],
    "asset-bulk": [
        ("post", "/api/projects/{p}/assets/bulk/",
         {"mode": "preview", "version_id": "{v}", "items": [{"global_id": "{g3}", "code": "S-3", "name": "Slab"}]},
         write(200, *SERVICE)),
        ("post", "/api/projects/{p}/assets/bulk/",
         {"mode": "confirm", "version_id": "{v}", "items": [{"global_id": "{g3}", "code": "S-3", "name": "Slab"}]},
         write(201, *SERVICE)),
    ],
    "asset-detail": [
        ("get", "/api/assets/{asset}/", None, write(200, *SERVICE, TECHNICIAN)),
        ("patch", "/api/assets/{asset}/", {"row_version": 1, "name": "Renamed"}, write(200, *SERVICE)),
    ],
    "asset-retire": [
        ("post", "/api/assets/{idle}/retire/", {"row_version": "{idle_rv}", "reason": "Removed"},
         write(200, *SERVICE) | {TECHNICIAN: 404}),
    ],
    "asset-replace": [
        ("post", "/api/assets/{idle}/replace/",
         {"row_version": "{idle_rv}", "reason": "Worn out", "code": "C-2B", "name": "New"},
         write(201, *SERVICE) | {TECHNICIAN: 404}),
    ],
    "work-order-list": [
        ("get", "/api/projects/{p}/work-orders/", None, write(200, *SERVICE, TECHNICIAN)),
        ("post", "/api/projects/{p}/work-orders/", {"asset_id": "{asset}", "kind": "inspection", "title": "Inspect"},
         write(201, *SERVICE)),
    ],
    "work-order-detail": [
        ("get", "/api/work-orders/{wo}/", None, write(200, *SERVICE, TECHNICIAN)),
        ("patch", "/api/work-orders/{wo}/", {"row_version": 1, "title": "Other"}, write(200, *SERVICE)),
    ],
    "work-order-status": [
        ("post", "/api/work-orders/{wo}/status/",
         {"row_version": 1, "status": "in_progress", "on_behalf_of": "{tech}"}, write(200, *SERVICE, TECHNICIAN)),
        ("post", "/api/work-orders/{wo}/status/", {"row_version": 1, "status": "cancelled", "comment": "Not needed"},
         write(200, *SERVICE)),
    ],
    "work-order-submit": [
        ("post", "/api/work-orders/{wo2}/submit/",
         {"row_version": 2, "performed_on": "{today}", "work_done": "Checked", "condition": "good",
          "on_behalf_of": "{tech}"}, write(200, *SERVICE, TECHNICIAN)),
    ],
    "work-order-review": [
        ("post", "/api/work-orders/{wo3}/review/", {"row_version": 3, "decision": "approve"}, write(200, *SERVICE)),
    ],
    "service-record-list": [
        ("get", "/api/projects/{p}/service-records/", None, write(200, *SERVICE, TECHNICIAN)),
    ],
    "service-record-detail": [
        ("get", "/api/service-records/{rec}/", None, write(200, *SERVICE, TECHNICIAN)),
    ],
    "service-record-amendments": [
        ("post", "/api/service-records/{rec}/amendments/", {"text": "Two bolts, not one.", "reason": "Typing error"},
         write(201, *SERVICE)),
    ],
    "service-request-list": [
        ("get", "/api/projects/{p}/service-requests/", None, write(200, *SERVICE, TECHNICIAN)),
        ("post", "/api/projects/{p}/service-requests/",
         {"request_id": RECEIPT_ID, "work_order_id": "{wo}", "kind": "defect", "description": "Loose"},
         write(201, TECHNICIAN)),
    ],
    "service-request-detail": [
        ("get", "/api/service-requests/{sr}/", None, write(200, *SERVICE, TECHNICIAN)),
    ],
    "service-request-decide": [
        ("post", "/api/service-requests/{sr}/decide/", {"row_version": 1, "decision": "accept"}, write(200, *SERVICE)),
    ],
    "service-request-reply": [
        ("post", "/api/service-requests/{sr2}/reply/", {"row_version": 2, "text": "On the left"},
         write(200, TECHNICIAN)),
    ],
    "service-request-withdraw": [
        ("post", "/api/service-requests/{sr}/withdraw/", {"row_version": 1}, write(200, TECHNICIAN)),
    ],
    # --- v0.6.0 CP2: maintenance plans, the due list, location confirmation and the service overlay. A technician
    # sees no plan (403 on every plan route) and gets overlay colours from their own orders only ---
    "asset-plans": [
        ("get", "/api/assets/{asset}/plans/", None, write(200, *SERVICE) | {TECHNICIAN: 403}),
        ("post", "/api/assets/{asset}/plans/",
         {"kind": "inspection", "basis": "calendar", "interval_unit": "month", "interval_count": 1,
          "first_due": "{soon}", "title": "Monthly", "preview": True}, write(200, *SERVICE)),
        ("post", "/api/assets/{asset}/plans/",
         {"kind": "inspection", "basis": "calendar", "interval_unit": "month", "interval_count": 1,
          "first_due": "{soon}", "title": "Monthly"}, write(201, *SERVICE)),
    ],
    "asset-confirm-location": [
        ("post", "/api/assets/{asset}/confirm-location/",
         {"version_id": "{v}", "reason": "Checked on site", "row_version": "{asset_rv}"},
         write(409, *SERVICE)),  # the location is not in doubt here: test_service_location.py covers the rest
    ],
    "maintenance-plan-list": [
        ("get", "/api/projects/{p}/maintenance-plans/", None, write(200, *SERVICE)),
    ],
    "maintenance-plan-detail": [
        ("get", "/api/maintenance-plans/{plan}/", None, write(200, *SERVICE)),
        ("patch", "/api/maintenance-plans/{plan}/", {"row_version": 1, "title": "Renamed"}, write(200, *SERVICE)),
    ],
    "maintenance-plan-state": [
        ("post", "/api/maintenance-plans/{plan}/state/", {"row_version": 1, "state": "paused", "reason": "Closed"},
         write(200, *SERVICE)),
    ],
    "maintenance-plan-schedule": [
        ("post", "/api/maintenance-plans/{plan}/schedule/",
         {"row_version": 1, "first_due": "{later}", "reason": "Moved"}, write(200, *SERVICE)),
    ],
    "service-due": [
        ("get", "/api/projects/{p}/service/due/", None, write(200, *SERVICE)),
    ],
    "service-overlay": [
        ("get", "/api/versions/{v}/service-overlay/", None, write(200, *SERVICE, TECHNICIAN)),
    ],
    # operational documents (CP3.1): technicians read what is linked to their unfinished work; drafts are not theirs
    "document-list": [
        ("get", "/api/projects/{p}/documents/", None, write(200, *SERVICE, TECHNICIAN)),
        ("pdf", "/api/projects/{p}/documents/?meta={meta}", None, write(201, *SERVICE)),
    ],
    "document-summary": [("get", "/api/projects/{p}/documents/summary/", None, write(200, *SERVICE))],
    "document-search": [
        ("get", "/api/projects/{p}/documents/search/?q=filter", None, write(200, *SERVICE, TECHNICIAN)),
    ],
    "equipment-type-list": [
        ("get", "/api/projects/{p}/equipment-types/", None, write(200, *SERVICE)),
        ("post", "/api/projects/{p}/equipment-types/",
         {"code": "NEW-1", "name": "New", "manufacturer": "Maker", "model_designation": "M"}, write(201, *SERVICE)),
    ],
    "equipment-type-detail": [
        ("get", "/api/equipment-types/{etype}/", None, write(200, *SERVICE)),
        ("patch", "/api/equipment-types/{etype}/", {"row_version": 1, "notes": "Roof"}, write(200, *SERVICE)),
    ],
    "document-detail": [
        ("get", "/api/documents/{doc}/", None, write(200, *SERVICE, TECHNICIAN)),
        ("patch", "/api/documents/{doc}/", {"row_version": "{doc_rv}", "title": "Renamed", "reason": "Typo"},
         write(200, *SERVICE)),
    ],
    "document-history": [("get", "/api/documents/{doc}/history/", None, write(200, *SERVICE))],
    "document-revisions": [("pdf", "/api/documents/{doc}/revisions/?row_version={doc_rv}", None, write(201, *SERVICE))],
    "document-links": [
        ("post", "/api/documents/{doc}/links/",
         {"row_version": "{doc_rv}", "target": {"kind": "project"}, "applies": True, "reason": "Site-wide"},
         write(200, *SERVICE)),
    ],
    "document-withdraw": [
        ("post", "/api/documents/{doc}/withdraw/", {"row_version": "{doc_rv}", "reason": "Recalled"},
         write(200, *SERVICE)),
    ],
    "document-archive": [
        ("post", "/api/documents/{doc}/archive/", {"row_version": "{doc_rv}", "reason": "Gone"}, write(200, *SERVICE)),
    ],
    "document-link-remove": [
        ("post", "/api/document-links/{dlink}/remove/", {"row_version": "{draft_doc_rv}"},
         write(200, *SERVICE) | {TECHNICIAN: 404}),
    ],
    "revision-detail": [
        ("get", "/api/document-revisions/{rev}/", None, write(200, *SERVICE, TECHNICIAN)),
        ("patch", "/api/document-revisions/{draft}/", {"row_version": "{draft_rv}", "issuer": "Maker"},
         write(200, *SERVICE) | {TECHNICIAN: 404}),
    ],
    "revision-file": [("get", "/api/document-revisions/{rev}/file", None, write(200, *SERVICE, TECHNICIAN))],
    "revision-pages": [("get", "/api/document-revisions/{rev}/pages/", None, write(200, *SERVICE, TECHNICIAN))],
    "revision-submit": [
        ("post", "/api/document-revisions/{draft}/submit/", {"row_version": "{draft_rv}"},
         write(200, *SERVICE) | {TECHNICIAN: 404}),
    ],
    "revision-publish": [
        ("post", "/api/document-revisions/{draft}/publish/", {"row_version": "{draft_rv}", "applies": True},
         write(200, *SERVICE) | {TECHNICIAN: 404}),
    ],
    "revision-reject": [  # a draft is not in review: access passes, the state is refused
        ("post", "/api/document-revisions/{draft}/reject/", {"row_version": "{draft_rv}", "reason": "No"},
         write(409, *SERVICE) | {TECHNICIAN: 404}),
    ],
    "revision-discard": [
        ("post", "/api/document-revisions/{draft}/discard/", {"row_version": "{draft_rv}", "reason": "Duplicate"},
         write(200, *SERVICE) | {TECHNICIAN: 404}),
    ],
    "revision-retry": [  # not failed: access passes, the state is refused
        ("post", "/api/document-revisions/{draft}/retry/", {"row_version": "{draft_rv}"},
         write(409, *SERVICE) | {TECHNICIAN: 404}),
    ],
    "asset-equipment-type": [
        ("post", "/api/assets/{asset}/equipment-type/", {"row_version": "{asset_rv}", "equipment_type": "{etype}"},
         write(200, *SERVICE)),
    ],
    "asset-warranty": [
        ("post", "/api/assets/{asset}/warranty/", {"row_version": "{asset_rv}", "warranty_until": "2030-12-31"},
         write(200, *SERVICE)),
    ],
    "asset-documents": [("get", "/api/assets/{asset}/documents/", None, write(200, *SERVICE, TECHNICIAN))],
    "work-order-documents": [("get", "/api/work-orders/{wo}/documents/", None, write(200, *SERVICE, TECHNICIAN))],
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


def service_world(owner, project, version, tech):
    """Two assets: one with the technician's open, started and submitted orders and two requests (one waiting for
    their reply), and an idle one with a completed order."""
    from datetime import date

    asset, idle = (
        service.register_asset(owner, project, version_id=version.pk, global_id=g, code=c, name=n)
        for g, c, n in ((WALL_SOUTH, "W-1", "South wall"), (COLUMN, "C-2", "Column"))
    )

    def order(a, kind="inspection", **kw):
        return service.create_order(owner, project, asset_id=a.pk, kind=kind, title="Check", assignee_id=tech.pk, **kw)

    def start(w):
        return service.change_status(tech, w.pk, w.row_version, "in_progress")

    def submit(w):
        done = {"performed_on": date.today(), "work_done": "Checked", "condition": "good", "results": {}}
        return service.submit(tech, w.pk, w.row_version, **done)

    wo, wo2, wo3 = order(asset), start(order(asset)), submit(start(order(asset)))[0]
    _, record = submit(start(order(idle, kind="preventive", review_required=False)))
    sr, sr2 = (
        service.create_request(tech, project, request_id=uuid.uuid4(), work_order_id=wo.pk, kind="defect",
                               description="Cracked", priority="normal")[0]
        for _ in range(2)
    )  # fmt: skip
    service.decide(owner, sr2.pk, 1, "clarify", "Which side?")
    plan, _ = plans.create_plan(owner, asset.pk, kind="inspection", title="Monthly check", basis="calendar",
                                interval_unit="month", interval_count=1, first_due=SOON)  # fmt: skip
    docs = document_world(owner, project, asset)
    idle.refresh_from_db()
    asset.refresh_from_db()
    return {**docs, "asset": asset.pk, "asset_rv": asset.row_version, "plan": plan.pk, "idle": idle.pk,
            "idle_rv": idle.row_version, "wo": wo.pk, "wo2": wo2.pk, "wo3": wo3.pk, "rec": record.pk, "sr": sr.pk,
            "sr2": sr2.pk, "tech": tech.pk, "g3": SLAB,
            "today": date.today().isoformat()}  # fmt: skip


def document_world(owner, project, asset):
    """A published technician manual on the asset (the technician has open work there), an extracted draft also
    linked to it, and an equipment type."""
    import json
    from urllib.parse import quote

    from documents import extraction, storage
    from documents import services as docs
    from documents import synthetic as pdfs
    from documents.models import Document

    def upload(body, title):
        staged = storage.stage([body], 10**8)
        try:
            meta = {"title": title, "category": "manual", "language": "en", "audience": "technicians"}
            return docs.create_document(owner, project.pk, meta, staged, "m.pdf")
        finally:
            staged.discard()

    rev, draft = upload(pdfs.manual(), "Manual"), upload(pdfs.manual(revision="Z"), "Draft")
    while extraction.run_next():
        pass
    on_asset = {"kind": "asset", "id": str(asset.pk)}
    link = docs.add_link(owner, draft.document_id, 1, on_asset)
    doc = docs.add_link(owner, rev.document_id, 1, on_asset).document
    rev.refresh_from_db()
    docs.publish(owner, rev.pk, rev.row_version, applies=True)
    doc.refresh_from_db()
    draft.refresh_from_db()
    t = docs.create_type(
        owner, project.pk, {"code": "T-1", "name": "Type", "manufacturer": "M", "model_designation": "D"}
    )
    meta = {"title": "New", "category": "datasheet", "language": "fi"}
    return {"doc": doc.pk, "doc_rv": doc.row_version, "rev": rev.pk, "draft": draft.pk, "draft_rv": draft.row_version,
            "draft_doc_rv": Document.objects.get(pk=draft.document_id).row_version, "dlink": link.pk, "etype": t.pk,
            "meta": quote(json.dumps(meta))}  # fmt: skip


@pytest.fixture
def world(tmp_path, settings, project, ifc_model, alice, bob, make_user):
    settings.STORAGE_ROOT = tmp_path / "storage"
    settings.DOCUMENT_MIN_FREE_STORAGE_BYTES = 0
    settings.DOCUMENT_DB_DISK_PATH = ""
    users = {OWNER: alice, STRANGER: bob}
    for role, name in ((MANAGER, "maria"), (LOGISTICS, "lena"), (WORKER, "wendy"), (VIEWER, "carol"),
                       (FACILITY, "fiona"), (TECHNICIAN, "tess")):  # fmt: skip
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
    serviced = service_world(alice, project, version, users[TECHNICIAN])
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
        **serviced,
    }


@pytest.mark.parametrize(("name", "method", "path", "body", "who", "expected"), CASES)
def test_permission_matrix(world, name, method, path, body, who, expected):
    client = Client()
    if who != ANON:
        client.force_login(world["users"][who])
    url = path.format(**world)
    if method == "upload":
        r = client.post(url, MINIMAL_IFC4, content_type="application/octet-stream", headers={"X-File-Name": "new.ifc"})
    elif method == "pdf":
        r = client.generic("POST", url, PDF, content_type="application/pdf", headers={"X-File-Name": "new.pdf"})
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
    from documents.models import Document, DocumentLink, DocumentRevision, EquipmentType
    from logistics.models import Delivery, DeliveryLine, InventoryTxn, Material, MaterialImport, StockBalance, Supplier
    from logistics.models import TaskMaterialRequirement as Requirement
    from projects.models import IfcModel, ModelVersion, Project
    from service.models import CompletionRecord, ServiceAsset, ServiceEvent, ServiceRequest, WorkOrder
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
        "assets": sorted(ServiceAsset.objects.values_list("code", "name", "status", "row_version")),
        "orders": sorted(WorkOrder.objects.values_list("number", "title", "status", "row_version")),
        "records": sorted(CompletionRecord.objects.values_list("review", flat=True)),
        "requests": sorted(ServiceRequest.objects.values_list("status", "row_version")),
        "service_events": ServiceEvent.objects.count(),
        "imports": sorted(MaterialImport.objects.values_list("file_name", "status")),
        "documents": sorted(Document.objects.values_list("title", "status", "row_version", "current_revision__number")),
        "revisions": sorted(DocumentRevision.objects.values_list("number", "review_state", "row_version")),
        "types": sorted(EquipmentType.objects.values_list("code", "row_version")),
        "links": sorted(DocumentLink.objects.values_list("pk", "removed_at")),
    }


def send(client, method, url, body, **extra):
    if method == "xlsx":
        return client.post(url, import_workbook("UP-1"), content_type=importer.XLSX, **extra)
    if method == "upload":
        return client.post(
            url, MINIMAL_IFC4, content_type="application/octet-stream", headers={"X-File-Name": "n.ifc"}, **extra
        )
    if method == "pdf":
        return client.generic("POST", url, PDF, content_type="application/pdf", **extra)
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

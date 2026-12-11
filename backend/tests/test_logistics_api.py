"""Logistics over HTTP (v0.4.0, ADR-004): role-shaped responses, confidentiality of commercial data in every
manager and worker response (keys and values, errors, summaries, history), input validation and revocation."""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta

import pytest

from logistics import services
from logistics.models import TaskMaterialRequirement
from projects.models import ProjectMembership
from tasks import services as task_services

from .ifc_edits import WALL_EAST, WALL_SOUTH
from .logistics_helpers import (
    SOON,
    client,
    consistent,
    delivery,
    move,
    requirement,
    rid,
    row_version,
    supplier,
    task,
)

pytestmark = pytest.mark.django_db

# Commercial and private logistics data: owners and logistics only.
SUPPLIER, REFERENCE, PRICE = "Acme Hardware Ltd", "PO-ACME-7731", "12.34"
DELIVERY_NOTE, CLOSE_REASON, LEDGER_REASON = "Gate code 4411", "Supplier discontinued", "Damaged in transit"
SECRET_VALUES = (SUPPLIER, REFERENCE, PRICE, DELIVERY_NOTE, CLOSE_REASON, LEDGER_REASON, "Requirement lowered")
SECRET_KEYS = {"supplier", "suppliers", "reference", "delivery_reference", "unit_price", "currency", "delivery",
               "deliveries", "delivery_line", "delivery_id", "incoming_lines", "close_reason", "reason", "import_id",
               "transactions", "ledger"}  # fmt: skip
INSTRUCTIONS = "Use the long screws behind the radiator"
REVIEW_COMMENT = "Approved: take the brass ones"  # shared operational note


def keys_of(data) -> set:
    if isinstance(data, dict):
        return set(data) | {k for v in data.values() for k in keys_of(v)}
    if isinstance(data, list):
        return {k for v in data for k in keys_of(v)}
    return set()


@pytest.fixture
def scenario(lx):
    """A project with every kind of commercial data recorded, seen through one task assigned to wendy."""
    lx.t = task(lx, "Hang door", instructions=INSTRUCTIONS, deadline=date.today() + timedelta(days=3))
    lx.other = task(lx, "Other door", global_id=WALL_EAST, assignee=lx.walt)
    s = supplier(lx, SUPPLIER)
    (line,) = delivery(lx, s, REFERENCE, [(lx.hinge, "10", SOON, PRICE)], note=DELIVERY_NOTE)
    (closed,) = delivery(lx, s, "PO-2", [(lx.cable, "5", SOON, "1.00")])
    lx.line = line
    move(lx, "receipt", "6", line=line, reason=LEDGER_REASON)
    services.update_delivery_line(lx.lena, lx.project, closed.pk, 1, close=True, close_reason=CLOSE_REASON)
    move(lx, "correction", "-1", m=lx.hinge, reason=LEDGER_REASON)
    lx.req = requirement(lx, lx.t, lx.hinge, "4", approve=False)
    services.review_requirement(lx.lena, lx.req.pk, 1, "approve", REVIEW_COMMENT)
    move(lx, "reserve", "4", req=lx.req, reason=LEDGER_REASON)
    move(lx, "issue", "1", req=lx.req, reason=LEDGER_REASON)
    services.update_requirement(lx.maria, lx.req.pk, row_version(lx.req), quantity="3")  # ledger: auto-release
    lx.cable_req = requirement(lx, lx.t, lx.cable, "200")  # short: estimate from the delivery
    requirement(lx, lx.other, lx.hinge, "2")
    return lx


def manager_and_worker_responses(site):
    p, t = site.project.pk, site.t.pk
    m, v, g = site.model.pk, site.v1.pk, WALL_SOUTH
    manager = [
        ("get", f"/api/projects/{p}/materials/"),
        ("get", f"/api/projects/{p}/materials/?shortage=1&include_archived=1"),
        ("get", f"/api/materials/{site.hinge.pk}/"),
        ("get", f"/api/tasks/{t}/materials/"),
        ("get", f"/api/projects/{p}/requirements/"),
        ("get", f"/api/projects/{p}/tasks/"),
        ("get", f"/api/projects/{p}/tasks/?readiness=partial,ready"),
        ("get", f"/api/projects/{p}/tasks/summary/"),
        ("get", f"/api/tasks/{t}/"),
        ("get", f"/api/versions/{v}/task-overlay/?scope=project"),
        ("get", f"/api/models/{m}/objects/{g}/"),
        ("get", f"/api/projects/{p}/"),
        # refused requests: their errors must not leak either
        ("get", f"/api/projects/{p}/suppliers/"),
        ("get", f"/api/projects/{p}/deliveries/"),
        ("get", f"/api/deliveries/{site.line.delivery_id}/"),
        ("get", f"/api/projects/{p}/inventory/transactions/"),
        ("get", f"/api/projects/{p}/logistics/summary/"),
        ("post", f"/api/projects/{p}/inventory/transactions/",
         {"kind": "receipt", "delivery_line_id": str(site.line.pk), "quantity": "1", "row_version": 2,
          "request_id": rid()}),
        ("patch", f"/api/delivery-lines/{site.line.pk}/", {"row_version": 2, "closed": True, "close_reason": "x"}),
        ("patch", f"/api/requirements/{site.req.pk}/", {"row_version": row_version(site.req), "quantity": "0.5"}),
        ("patch", f"/api/requirements/{site.req.pk}/", {"row_version": row_version(site.req), "quantity": "0"}),
        ("post", f"/api/tasks/{t}/materials/", {"material_id": str(site.hinge.pk), "quantity": "1"}),
        ("post", f"/api/requirements/{site.req.pk}/cancel/", {"row_version": row_version(site.req)}),
    ]  # fmt: skip
    worker = [
        ("get", f"/api/tasks/{t}/materials/"),
        ("get", f"/api/projects/{p}/tasks/"),
        ("get", f"/api/projects/{p}/tasks/mine/summary/"),
        ("get", f"/api/tasks/{t}/"),
        ("get", f"/api/versions/{v}/task-overlay/?scope=mine"),
        ("get", f"/api/projects/{p}/materials/"),
        ("get", f"/api/materials/{site.hinge.pk}/"),
        ("get", f"/api/projects/{p}/requirements/"),
        ("get", f"/api/tasks/{site.other.pk}/materials/"),
        ("get", f"/api/projects/{p}/inventory/transactions/"),
        ("post", f"/api/requirements/{site.req.pk}/review/", {"row_version": 1, "decision": "approve"}),
    ]
    out = []
    for user, calls in ((site.maria, manager), (site.wendy, worker)):
        c = client(user)
        for method, url, *body in calls:
            r = (c.get(url) if method == "get"
                 else getattr(c, method)(url, body[0], content_type="application/json"))  # fmt: skip
            out.append((user.username, method, url, r.status_code, r.json()))
    return out


def test_managers_and_workers_never_receive_commercial_or_private_logistics_data(scenario):
    responses = manager_and_worker_responses(scenario)
    assert {(who, s) for who, _, _, s, _ in responses} >= {("maria", 200), ("maria", 403), ("maria", 409),
                                                           ("wendy", 200), ("wendy", 403), ("wendy", 404)}  # fmt: skip
    for who, method, url, _, body in responses:
        text = json.dumps(body)
        assert not keys_of(body) & SECRET_KEYS, (who, method, url, keys_of(body) & SECRET_KEYS)
        for secret in SECRET_VALUES:
            assert secret not in text, (who, method, url, secret)
    # what they do see: the shared review comment and an estimate (a source and a date, nothing more)
    task_view = client(scenario.maria).get(f"/api/tasks/{scenario.t.pk}/materials/").json()
    hinge, cable = task_view["requirements"]
    assert (hinge["review_comment"], hinge["reserved"], hinge["issued"]) == ("", "2", "1")  # edited: review cleared
    assert cable["estimate"] == {"source": "none", "date": None}


def test_the_review_comment_is_shared_with_the_manager_and_the_worker(scenario):
    c = client(scenario.maria)
    r = c.patch(f"/api/requirements/{scenario.cable_req.pk}/", {"row_version": 2, "note": "For the door frame"},
                content_type="application/json")  # fmt: skip
    assert r.status_code == 200, r.json()
    review = client(scenario.lena).post(
        f"/api/requirements/{scenario.cable_req.pk}/review/", {"row_version": 3, "decision": "approve"},
        content_type="application/json",
    )  # fmt: skip
    assert review.status_code == 409 and review.json()["code"] == "not_pending"
    history = client(scenario.wendy).get(f"/api/tasks/{scenario.t.pk}/").json()["history"]
    materials = [e for e in history if e["kind"] == "materials"]
    assert any(e["comment"] == REVIEW_COMMENT for e in materials)
    assert all(SUPPLIER not in json.dumps(e) for e in history)


def test_the_owner_and_logistics_see_the_commercial_data(scenario):
    for user in (scenario.owner, scenario.lena):
        c = client(user)
        d = c.get(f"/api/deliveries/{scenario.line.delivery_id}/").json()
        assert (d["supplier"]["name"], d["reference"], d["note"], d["lines"][0]["unit_price"]) == (
            SUPPLIER, REFERENCE, DELIVERY_NOTE, PRICE
        )  # fmt: skip
        ledger = c.get(f"/api/projects/{scenario.project.pk}/inventory/transactions/?kind=receipt").json()
        assert [(t["delivery_line"]["delivery_reference"], t["reason"]) for t in ledger["results"]] == [
            (REFERENCE, LEDGER_REASON)
        ]
        detail = c.get(f"/api/materials/{scenario.hinge.pk}/").json()
        assert {"incoming_lines", "issued", "row_version"} <= set(detail)


def test_logistics_sees_tasks_only_through_requirement_views(scenario):
    c = client(scenario.lena)
    p, t = scenario.project.pk, scenario.t.pk
    for url in (
        f"/api/projects/{p}/tasks/",
        f"/api/tasks/{t}/",
        f"/api/projects/{p}/tasks/summary/",
        f"/api/projects/{p}/members/",
        f"/api/versions/{scenario.v1.pk}/task-overlay/?scope=project",
    ):
        assert c.get(url).status_code == 403, url  # fmt: skip
    assert (
        c.patch(f"/api/tasks/{t}/", {"row_version": 1, "deadline": None}, content_type="application/json").status_code
        == 403
    )  # noqa: E501
    queue = c.get(f"/api/projects/{p}/requirements/").json()
    view = c.get(f"/api/tasks/{t}/materials/").json()
    for body in (queue, view):
        assert INSTRUCTIONS not in json.dumps(body) and "history" not in keys_of(body)
    assert view["task"]["assignee"] == "wendy"
    assert {x["task"]["title"] for x in queue["results"]} == {"Hang door", "Other door"}
    # One element's requirements, for the Materials tab of the property panel (v0.6.0).
    only = c.get(f"/api/projects/{p}/requirements/?bim_object={scenario.t.bim_object_id}").json()
    same = {
        x["task"]["id"]
        for x in queue["results"]
        if x["task"]["element"]["global_id"] == scenario.t.bim_object.global_id
    }
    assert {x["task"]["id"] for x in only["results"]} == same and str(t) in same
    assert c.get(f"/api/projects/{p}/requirements/?bim_object={uuid.uuid4()}").json()["count"] == 0
    assert c.get(f"/api/projects/{p}/requirements/?bim_object=door").status_code == 400


def test_workers_see_only_their_own_tasks_materials(scenario):
    w = client(scenario.wendy)
    assert w.get(f"/api/tasks/{scenario.t.pk}/materials/").status_code == 200
    assert w.get(f"/api/tasks/{scenario.other.pk}/materials/").status_code == 404
    task_services.update_task(scenario.maria, scenario.t.pk, row_version(scenario.t), {"assignee_id": scenario.walt.pk})
    assert w.get(f"/api/tasks/{scenario.t.pk}/materials/").status_code == 404
    assert client(scenario.carol).get(f"/api/tasks/{scenario.t.pk}/materials/").status_code == 403


# --- the task API gains readiness ----------------------------------------------------------------------------------


def test_task_lists_and_summaries_carry_readiness_and_filter_by_it(scenario):
    m = client(scenario.maria)
    p = scenario.project.pk
    listed = m.get(f"/api/projects/{p}/tasks/").json()["results"]
    assert {t["title"]: t["readiness"]["state"] for t in listed} == {"Hang door": "awaiting_review",
                                                                    "Other door": "not_ready"}  # fmt: skip
    services.review_requirement(scenario.lena, scenario.req.pk, row_version(scenario.req), "approve")
    listed = m.get(f"/api/projects/{p}/tasks/").json()["results"]
    assert {t["title"]: t["readiness"]["state"] for t in listed} == {"Hang door": "partial",
                                                                    "Other door": "not_ready"}  # fmt: skip
    assert [t["title"] for t in m.get(f"/api/projects/{p}/tasks/?readiness=partial").json()["results"]] == ["Hang door"]
    assert [t["title"] for t in m.get(f"/api/projects/{p}/tasks/?at_risk=1").json()["results"]] == ["Hang door"]
    assert m.get(f"/api/projects/{p}/tasks/?readiness=bogus").status_code == 400
    summary = m.get(f"/api/projects/{p}/tasks/summary/").json()["readiness"]
    assert (summary["by_state"]["partial"], summary["by_state"]["not_ready"], summary["at_risk"]) == (1, 1, 1)
    mine = client(scenario.wendy).get(f"/api/projects/{p}/tasks/mine/summary/").json()["readiness"]
    assert (mine["by_state"]["partial"], mine["at_risk"]) == (1, 1)
    detail = m.get(f"/api/tasks/{scenario.t.pk}/").json()
    assert detail["readiness"] == {"state": "partial", "missing_count": 1, "at_risk": True, "element_issue": None}
    r = m.patch(f"/api/tasks/{scenario.other.pk}/", {"row_version": 1, "materials_not_required": True},
                content_type="application/json")  # fmt: skip
    assert (r.status_code, r.json()["code"]) == (409, "has_requirements")


# --- the HTTP surface: validation, idempotency, revocation ---------------------------------------------------------


def post_txn(site, user=None, **body):
    return client(user or site.lena).post(
        f"/api/projects/{site.project.pk}/inventory/transactions/", body, content_type="application/json"
    )


def test_a_repeated_submission_is_replayed_over_http(scenario):
    other = TaskMaterialRequirement.objects.get(task=scenario.other)
    body = {"kind": "reserve", "requirement_id": str(other.pk), "quantity": "1",
                     "row_version": row_version(other), "request_id": rid()}  # fmt: skip
    first = post_txn(scenario, **body)
    again = post_txn(scenario, **body)
    assert (first.status_code, again.status_code) == (201, 200)
    assert (first.json()["replayed"], again.json()["replayed"]) == (False, True)
    assert first.json()["transaction"]["id"] == again.json()["transaction"]["id"]
    assert first.json()["requirement"]["reserved"] == "1"
    conflict = post_txn(scenario, **(body | {"quantity": "2"}))
    assert (conflict.status_code, conflict.json()["code"]) == (409, "request_id_reused")
    assert consistent()


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"kind": "teleport"}, 400, "invalid_kind"),
        ({"kind": "opening", "quantity": "1"}, 400, "invalid_kind"),
        ({"kind": "reserve", "requirement_id": "not-an-id", "quantity": "1", "row_version": 1}, 404,
         "requirement_not_found"),
        ({"kind": "receipt", "delivery_line_id": 7, "quantity": "1", "row_version": 1}, 404,
         "delivery_line_not_found"),
        ({"kind": "correction", "material_id": {"x": 1}, "quantity": "1", "reason": "x"}, 404, "material_not_found"),
        ({"kind": "correction", "material_id": "{hinge}", "quantity": "abc", "reason": "x"}, 400, "invalid_number"),
        ({"kind": "correction", "material_id": "{hinge}", "quantity": "1", "reason": 5}, 400, "invalid_text"),
        ({"kind": "correction", "material_id": "{hinge}", "quantity": "1", "reason": "x\u0000"}, 400, "invalid_text"),
    ],
)  # fmt: skip
def test_malformed_movements_are_refused_with_4xx(lx, body, status, code):
    body = {"request_id": rid(), **{k: (str(lx.hinge.pk) if v == "{hinge}" else v) for k, v in body.items()}}
    r = post_txn(lx, **body)
    assert (r.status_code, r.json().get("code")) == (status, code), r.json()
    assert consistent()


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/api/projects/{p}/inventory/transactions/", {"kind": "release", "quantity": "1", "row_version": "1",
                                                               "request_id": "x"}),
        ("post", "/api/projects/{p}/inventory/transactions/", []),
        ("get", "/api/projects/{p}/inventory/transactions/?kind=bogus", None),
        ("get", "/api/projects/{p}/inventory/transactions/?material=nope", None),
        ("get", "/api/projects/{p}/requirements/?readiness=bogus", None),
        ("get", "/api/projects/{p}/requirements/?review=maybe", None),
        ("get", "/api/projects/{p}/materials/?q=a%00b", None),
        ("post", "/api/projects/{p}/materials/", {"code": "OK-1", "name": "x", "unit": "gallon"}),
        ("post", "/api/projects/{p}/materials/", {"code": "OK-1", "name": "", "unit": "pcs"}),
        ("post", "/api/projects/{p}/deliveries/", {"supplier_id": "nope", "reference": "R", "lines": []}),
        ("post", "/api/projects/{p}/deliveries/", {"supplier_id": "{s}", "reference": "R", "lines": "x"}),
        ("post", "/api/projects/{p}/deliveries/", {"supplier_id": "{s}", "reference": "R", "lines": [
            {"material_id": "{hinge}", "ordered_quantity": "1", "expected_date": "1999-01-01"}]}),
        ("post", "/api/projects/{p}/deliveries/", {"supplier_id": "{s}", "reference": "R", "lines": [
            {"material_id": "{hinge}", "ordered_quantity": "1", "expected_date": "{soon}", "unit_price": "-1"}]}),
        ("post", "/api/projects/{p}/suppliers/", {"name": ""}),
        ("patch", "/api/delivery-lines/{line}/", {"row_version": 1, "closed": False}),
        ("patch", "/api/delivery-lines/{line}/", {"row_version": 1, "expected_date": "tomorrow"}),
        ("post", "/api/tasks/{t}/materials/", {"material_id": "{hinge}", "quantity": "1.5"}),
        ("post", "/api/tasks/{t}/materials/", {"material_id": "nope", "quantity": "1"}),
        ("patch", "/api/requirements/{req}/", {"row_version": "1", "quantity": "2"}),
    ],
)  # fmt: skip
def test_invalid_requests_get_4xx_never_5xx(lx, method, path, body):
    s = supplier(lx)
    (line,) = delivery(lx, s, "PO-1", [(lx.hinge, "3", SOON, None)])
    t = task(lx)
    req = requirement(lx, t, lx.hinge, "1")
    values = {"p": lx.project.pk, "s": s.pk, "line": line.pk, "t": t.pk, "req": req.pk, "hinge": lx.hinge.pk,
              "soon": SOON.isoformat()}  # fmt: skip
    url = path.format(**values)
    payload = json.loads(json.dumps(body).replace("{hinge}", str(lx.hinge.pk)).replace("{s}", str(s.pk))
                         .replace("{soon}", SOON.isoformat())) if body is not None else None  # fmt: skip
    c = client(lx.owner)
    r = c.get(url) if method == "get" else getattr(c, method)(url, payload, content_type="application/json")
    assert 400 <= r.status_code < 500, (r.status_code, r.content[:300])


def test_a_removed_or_demoted_logistics_member_loses_access_at_once(lx):
    req = requirement(lx, task(lx), lx.hinge, "2")
    body = {"kind": "reserve", "requirement_id": str(req.pk), "quantity": "1", "row_version": row_version(req)}
    ProjectMembership.objects.filter(user=lx.lena).update(role="viewer")
    r = post_txn(lx, request_id=rid(), **body)
    assert r.status_code == 403
    assert client(lx.lena).get(f"/api/projects/{lx.project.pk}/materials/").status_code == 403
    ProjectMembership.objects.filter(user=lx.lena).delete()
    assert post_txn(lx, request_id=rid(), **body).status_code == 404
    assert client(lx.lena).get(f"/api/materials/{lx.hinge.pk}/").status_code == 404
    assert consistent()


def test_lists_are_paginated(lx):
    for i in range(3):
        move(lx, "correction", "1", m=lx.hinge, reason=f"Count {i}")
    c = client(lx.lena)
    page = c.get(f"/api/projects/{lx.project.pk}/inventory/transactions/?page_size=2").json()
    assert (page["count"], len(page["results"]), page["results"][0]["reason"]) == (5, 2, "Count 2")
    assert c.get(f"/api/projects/{lx.project.pk}/inventory/transactions/?page=9").status_code == 404
    mats = c.get(f"/api/projects/{lx.project.pk}/materials/").json()
    assert [m["code"] for m in mats["results"]] == ["CABLE-3X1.5", "HINGE-01"]


def test_creating_catalog_and_delivery_rows_over_http(lx):
    c = client(lx.lena)
    p = lx.project.pk
    r = c.post(f"/api/projects/{p}/materials/", {"code": " screw-4x40 ", "name": "Screw", "unit": "pcs",
                                                 "category": "Fixings"}, content_type="application/json")  # fmt: skip
    assert (r.status_code, r.json()["code"], r.json()["on_hand"]) == (201, "SCREW-4X40", "0")
    dup = c.post(f"/api/projects/{p}/materials/", {"code": "SCREW-4x40", "name": "Screw", "unit": "pcs"},
                 content_type="application/json")  # fmt: skip
    assert (dup.status_code, dup.json()["code"]) == (409, "duplicate_code")
    s = c.post(f"/api/projects/{p}/suppliers/", {"name": "Bolt & Co"}, content_type="application/json").json()
    again = c.post(f"/api/projects/{p}/suppliers/", {"name": "bolt & co"}, content_type="application/json")
    assert (again.status_code, again.json()["code"]) == (409, "duplicate_supplier")
    d = c.post(f"/api/projects/{p}/deliveries/", {"supplier_id": s["id"], "reference": "PO-9", "note": "Rear gate",
               "lines": [{"material_id": r.json()["id"], "ordered_quantity": 100, "expected_date": SOON.isoformat(),
                          "unit_price": "0.05"}]}, content_type="application/json")  # fmt: skip
    assert d.status_code == 201, d.json()
    assert (d.json()["value"], d.json()["status"], d.json()["lines"][0]["remaining"]) == ("5.00", "open", "100")
    line = d.json()["lines"][0]
    patched = c.patch(f"/api/delivery-lines/{line['id']}/", {"row_version": 1, "expected_date": (
        SOON + timedelta(days=7)).isoformat()}, content_type="application/json")  # fmt: skip
    assert (patched.status_code, patched.json()["row_version"]) == (200, 2)
    stale = c.patch(f"/api/delivery-lines/{line['id']}/", {"row_version": 1, "closed": True, "close_reason": "x"},
                    content_type="application/json")  # fmt: skip
    assert (stale.status_code, stale.json()["code"]) == (409, "stale")

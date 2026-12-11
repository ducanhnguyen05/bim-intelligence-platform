"""Service management: registration, work orders, completion, review, requests, and who sees what (ADR-006)."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest
from django.http import Http404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from bim.ingest import ingest
from bim.models import BimObject
from projects import members
from projects.models import ProjectMembership
from service import services
from service.models import (
    CompletionRecord,
    RecordAmendment,
    ServiceAsset,
    ServiceEvent,
    ServiceRequest,
    WorkOrder,
)
from service.services import ServiceError

from .ifc_edits import COLUMN, GID, WALL_EAST, WALL_SOUTH, demo_bytes, revised_demo
from .service_helpers import CHECKLIST, DONE, PASSED, days_ago, today
from .test_review_findings import upload

pytestmark = pytest.mark.django_db
SLAB = GID["Ground Slab"]


def refused(code, fn, /, *args, status=None, **kw) -> ServiceError:
    with pytest.raises(ServiceError) as e:
        fn(*args, **kw)
    assert e.value.code == code, (e.value.code, e.value.detail)
    if status:
        assert e.value.status == status
    return e.value


def kinds(subject) -> list[str]:
    return list(subject.events.order_by("id").values_list("kind", flat=True))


def new_version(sv, data: bytes):
    v = ingest(upload(sv.model, sv.owner, data).pk)
    sv.version_number = v.number
    sv.model.refresh_from_db()
    return v


# --- registration ---------------------------------------------------------------------------------------------------


def test_registering_stores_what_the_person_entered_and_the_confirmed_version(sv):
    a = sv.register(COLUMN, "C-1", "Column", manufacturer="Steel Oy", installed_on=days_ago(30), condition="fair",
                    responsible_id=sv.frank.pk)  # fmt: skip
    assert (a.status, a.condition, a.condition_on, a.responsible) == ("in_service", "fair", today(), sv.frank)
    assert a.confirmed_version == sv.v1 and a.bim_object.global_id == COLUMN
    created = a.events.get()
    assert created.kind == "created" and created.actor_name == "fiona" and created.changes["code"] == [None, "C-1"]
    assert (sv.asset.condition, sv.asset.condition_on) == ("unknown", None)


def test_an_element_has_one_current_asset_and_a_code_is_used_once(sv):
    assert refused("asset_exists", sv.register, code="W-2", status=409)
    refused("code_exists", sv.register, COLUMN, "W-1")
    services.retire_asset(sv.fiona, sv.asset.pk, 1, "Demolished")
    refused("code_exists", sv.register)  # the retired asset keeps its code
    again = sv.register(code="W-2")
    assert again.pk != sv.asset.pk and ServiceAsset.objects.filter(bim_object=again.bim_object).count() == 2


def test_registration_needs_a_usable_current_element(sv, make_project, bob):
    refused("element_not_found", sv.register, "3ZYW59sxj8lei475l7EhLX", "X-1", status=404)
    BimObject.objects.filter(global_id=COLUMN).update(needs_review=True)
    refused("element_needs_review", sv.register, COLUMN, "C-1", status=409)
    refused("responsible_not_eligible", sv.register, SLAB, "S-1", responsible_id=sv.tess.pk)
    new_version(sv, revised_demo(sv.tmp))
    with pytest.raises(ServiceError) as e:  # an old version is open in the browser
        services.register_asset(sv.fiona, sv.project, version_id=sv.v1.pk, global_id=SLAB, code="S-1", name="S")
    assert e.value.code == "not_current_version"
    refused("element_not_found", sv.register, WALL_EAST, "E-1")  # removed in the revision
    other = make_project(bob, "Other")
    with pytest.raises(ServiceError) as e:
        services.register_asset(bob, other, version_id=sv.v1.pk, global_id=SLAB, code="S-1", name="S")
    assert e.value.code == "version_not_found"


@pytest.mark.parametrize("code", ["", " ", "-A", "A-", "A" * 33, "A\nB?", "ä1", "A;B"])
def test_invalid_codes_are_refused(code):
    refused("invalid_code", services.normal_code, code, status=400)


def test_codes_are_normalized():
    assert services.normal_code("  door   g-01 ") == "DOOR G-01"


def test_spaces_and_storeys_are_not_equipment(sv):
    from bim.models import ElementSnapshot

    snap = ElementSnapshot(is_spatial=True, is_opening=False, duplicate_count=1, bim_object=sv.asset.bim_object)
    assert services.element_problem(snap)[0] == "not_equipment"


def bulk(sv, mode, *items, who="fiona", version=None):
    rows = [{"global_id": g, "code": c, "name": n} for g, c, n in items]
    body = {"mode": mode, "version_id": str(version or sv.v1.pk), "items": rows}
    return sv.post(who, f"/api/projects/{sv.project.pk}/assets/bulk/", body)


def test_bulk_preview_gives_a_reason_per_item_and_registers_nothing(sv):
    r = bulk(sv, "preview", (COLUMN, "c-1", "Column"), (WALL_SOUTH, "W-9", "Wall"), (SLAB, "C-1", "Slab"),
             (COLUMN, "C-3", "Again"), (WALL_EAST, "W-1", "East"),
             ("3ZYW59sxj8lei475l7EhLX", "Z-1", "Gone"))  # fmt: skip
    assert r.status_code == 200
    items = r.json()["items"]
    assert [i["reason"] and i["reason"]["code"] for i in items] == [
        None, "asset_exists", "duplicate_code", "duplicate_element", "code_exists", "element_not_found",
    ]  # fmt: skip
    assert items[0]["code"] == "C-1" and items[0]["element"] == {
        "name": "Column C1", "ifc_class": "IFCCOLUMN", "storey": items[0]["element"]["storey"],
    }  # fmt: skip
    assert ServiceAsset.objects.count() == 1


def test_bulk_confirm_registers_everything_or_nothing(sv):
    good = (COLUMN, "C-1", "Column"), (SLAB, "S-1", "Slab")
    r = bulk(sv, "confirm", *good, (WALL_SOUTH, "W-9", "Wall"))
    assert r.status_code == 409 and r.json()["code"] == "items_refused"
    assert [i["ok"] for i in r.json()["items"]] == [True, True, False]
    assert ServiceAsset.objects.count() == 1
    r = bulk(sv, "confirm", *good)
    assert r.status_code == 201 and [a["code"] for a in r.json()["assets"]] == ["C-1", "S-1"]
    assert bulk(sv, "confirm", *good).status_code == 409  # a second click finds them registered


def test_bulk_is_limited_to_200_items(sv):
    items = [(COLUMN, f"C-{i}", "Column") for i in range(201)]
    assert bulk(sv, "preview", *items).status_code == 400
    assert bulk(sv, "preview", *items[:200]).status_code == 200
    assert bulk(sv, "preview").status_code == 400


# --- asset changes, retirement and replacement ----------------------------------------------------------------------


def test_editing_an_asset_records_the_change_and_refuses_a_stale_one(sv):
    a = services.update_asset(sv.fiona, sv.asset.pk, 1, {"name": "Wall S", "condition": "poor", "notes": ""})
    assert (a.row_version, a.condition_on) == (2, today())
    e = a.events.last()
    assert e.kind == "edit" and e.changes == {"name": ["South wall", "Wall S"], "condition": ["unknown", "poor"]}
    stale = refused("stale", services.update_asset, sv.fiona, sv.asset.pk, 1, {"name": "X"}, status=409)
    assert stale.row.name == "Wall S"
    assert services.update_asset(sv.fiona, a.pk, 2, {"name": "Wall S"}).row_version == 2  # nothing changed
    a = services.update_asset(sv.fiona, a.pk, 2, {"condition": "unknown"})
    assert a.condition_on is None and a.condition_entered_at is None


def test_the_api_returns_the_current_row_with_a_stale_answer(sv):
    url = f"/api/assets/{sv.asset.pk}/"
    assert sv.patch("fiona", url, {"row_version": 1, "name": "New"}).status_code == 200
    r = sv.patch("frank", url, {"row_version": 1, "name": "Mine"})
    assert r.status_code == 409 and r.json()["code"] == "stale" and r.json()["asset"]["name"] == "New"


def test_an_asset_with_open_work_or_requests_cannot_be_retired(sv):
    w = sv.start(sv.order())
    r, _ = sv.request(w)
    refused("open_work_orders", services.retire_asset, sv.fiona, sv.asset.pk, 1, "Gone", status=409)
    services.change_status(sv.fiona, w.pk, w.row_version, "cancelled", "Not needed")
    refused("open_requests", services.retire_asset, sv.fiona, sv.asset.pk, 1, "Gone", status=409)
    services.decide(sv.fiona, r.pk, 1, "reject", "Will be demolished")
    a = services.retire_asset(sv.fiona, sv.asset.pk, 1, "Demolished")
    assert a.status == "retired" and a.retired_at and kinds(a) == ["created", "retired"]
    refused("asset_retired", services.update_asset, sv.fiona, a.pk, 2, {"name": "X"})
    refused("asset_retired", services.retire_asset, sv.fiona, a.pk, 2, "Again")
    refused("asset_retired", sv.order, a)


def test_replacing_keeps_the_old_history_and_starts_a_new_one(sv):
    w, _ = sv.submitted()
    sv.review(w)
    sv.asset.refresh_from_db()
    new = services.replace_asset(sv.fiona, sv.asset.pk, sv.asset.row_version, "Worn out", code="W-1B", name="New wall",
                                 serial_number="S2")  # fmt: skip
    sv.asset.refresh_from_db()
    assert (sv.asset.status, sv.asset.replaced_by) == ("retired", new)
    assert (new.bim_object, new.condition, new.serial_number) == (sv.asset.bim_object, "unknown", "S2")
    detail = sv.get("fiona", f"/api/assets/{new.pk}/").json()
    assert detail["history"] == [] and detail["replaces"]["code"] == "W-1"
    old = sv.get("fiona", f"/api/assets/{sv.asset.pk}/").json()
    assert len(old["history"]) == 1 and old["replaced_by"]["code"] == "W-1B"


def test_a_removed_or_ambiguous_element_holds_the_location_but_not_the_work(sv):
    a = sv.register(WALL_EAST, "E-1", "East wall")
    w = sv.order(a)
    url = f"/api/assets/{a.pk}/"
    assert sv.get("fiona", url).json()["location"] == {"held": False, "reason": None}
    new_version(sv, revised_demo(sv.tmp))  # Wall East is gone
    assert sv.get("fiona", url).json()["location"] == {"held": True, "reason": "element_removed"}
    assert sv.get("tess", f"/api/work-orders/{w.pk}/").json()["asset"]["location"]["held"] is True
    sv.order(a, title="Still due")  # a bad export does not stop maintenance
    refused("element_removed", services.replace_asset, sv.fiona, a.pk, 1, "New", code="E-2", name="E")
    back = new_version(sv, demo_bytes() + b"\n")  # it returns: a person has to look (CP2), so it stays held
    assert back.number == 3
    assert sv.get("fiona", url).json()["location"] == {"held": True, "reason": "element_reappeared"}
    held = sv.get("fiona", f"/api/projects/{sv.project.pk}/assets/?held=1").json()
    assert [x["code"] for x in held["results"]] == ["E-1"]  # the south wall was there all the time
    BimObject.objects.filter(global_id=WALL_SOUTH).update(needs_review=True)
    south = sv.get("fiona", f"/api/assets/{sv.asset.pk}/").json()
    assert south["location"]["reason"] == "element_needs_review"
    assert sv.get("fiona", f"/api/projects/{sv.project.pk}/service/summary/").json()["assets"]["location_held"] == 2
    assert ServiceAsset.objects.get(pk=a.pk).row_version == 1  # derived, never written back


# --- work orders ----------------------------------------------------------------------------------------------------


def test_orders_are_numbered_per_project_and_reviewed_by_default(sv):
    first, second = sv.order(), sv.order(kind="corrective", assignee=None)
    assert (first.number, second.number) == (1, 2)
    assert first.review_required and second.review_required and sv.order(kind="preventive").review_required
    for kind in ("corrective", "inspection"):
        refused("review_mandatory", sv.order, kind=kind, review_required=False, status=400)
    assert sv.order(kind="preventive", review_required=False).review_required is False


@pytest.mark.parametrize("who", ["wendy", "maria", "fiona", "owner"])
def test_only_technicians_of_the_project_can_be_assigned(sv, who):
    refused("assignee_not_technician", sv.order, assignee=who, status=400)


def test_a_technician_of_another_project_cannot_be_assigned(sv, make_user, make_project):
    other = make_project(sv.owner, "Other")
    sv.tina = make_user("tina")
    ProjectMembership.objects.create(project=other, user=sv.tina, role="technician")
    refused("assignee_not_technician", sv.order, assignee="tina")
    with pytest.raises(ServiceError) as e:
        services.create_order(sv.owner, other, asset_id=sv.asset.pk, kind="inspection", title="X")
    assert e.value.code == "asset_not_found"


# what the assigned technician can do in each status, over all targets of the status endpoint
ALLOWED = {
    ("open", "in_progress"), ("in_progress", "blocked"), ("blocked", "in_progress"),
    ("open", "cancelled"), ("in_progress", "cancelled"), ("blocked", "cancelled"),
}  # fmt: skip


def in_status(sv, status) -> WorkOrder:
    w = sv.order()
    if status == "cancelled":
        return services.change_status(sv.fiona, w.pk, 1, "cancelled", "Not needed")
    if status == "open":
        return w
    w = sv.start(w)
    if status == "blocked":
        return services.change_status(sv.tess, w.pk, w.row_version, "blocked", "No ladder")
    if status in ("awaiting_review", "completed"):
        w, _ = sv.submit(w)
    if status == "completed":
        w, _ = sv.review(w)
    return w


@pytest.mark.parametrize("target", ["in_progress", "blocked", "cancelled"])
@pytest.mark.parametrize("status", WorkOrder.Status.values)
def test_the_status_matrix(sv, status, target):
    w = in_status(sv, status)
    assert w.status == status
    actor = sv.fiona if target == "cancelled" else sv.tess
    if (status, target) in ALLOWED:
        assert services.change_status(actor, w.pk, w.row_version, target, "Because").status == target
        return
    if status == "cancelled" and actor == sv.tess:
        with pytest.raises(Http404):  # a cancelled order is not the technician's any more
            services.change_status(actor, w.pk, w.row_version, target, "Because")
        return
    refused("invalid_transition", services.change_status, actor, w.pk, w.row_version, target, "Because", status=409)


@pytest.mark.parametrize("status", [s for s in WorkOrder.Status.values if s != "in_progress"])
def test_only_work_in_progress_is_submitted_and_only_submitted_work_is_reviewed(sv, status):
    w = in_status(sv, status)
    if status != "cancelled":
        refused("invalid_transition", sv.submit, w)
    if status != "awaiting_review":
        refused("not_under_review", sv.review, w)


def test_a_stale_change_is_refused_everywhere(sv):
    w = sv.start(sv.order())
    for fn in (
        lambda: services.change_status(sv.tess, w.pk, 1, "blocked", "x"),
        lambda: services.update_order(sv.fiona, w.pk, 1, {"title": "x"}),
        lambda: services.submit(sv.tess, w.pk, 1, performed_on=today(), **DONE),
    ):
        refused("stale", fn, status=409)
    w, _ = sv.submit(w)
    refused("stale", services.review, sv.fiona, w.pk, 2, "approved")
    r, _ = sv.request(w)
    r = services.decide(sv.fiona, r.pk, 1, "clarify", "Where?")
    refused("stale", services.decide, sv.frank, r.pk, 1, "accept")
    refused("stale", services.reply, sv.tess, r.pk, 1, "Left")
    refused("stale", services.withdraw, sv.tess, r.pk, 1)


def test_blocking_and_cancelling_need_a_reason(sv):
    w = sv.start(sv.order())
    refused("comment_required", services.change_status, sv.tess, w.pk, 2, "blocked", status=400)
    refused("comment_required", services.change_status, sv.fiona, w.pk, 2, "cancelled")
    w = services.change_status(sv.tess, w.pk, 2, "blocked", "No ladder")
    w = services.change_status(sv.tess, w.pk, 3, "in_progress")
    blocked = w.events.get(changes__status=["in_progress", "blocked"])
    assert blocked.comment == "No ladder" and kinds(w) == ["created", "status", "status", "status"]


def test_unassigned_work_cannot_start_and_technicians_cannot_take_it(sv):
    w = sv.order(assignee=None)
    refused("not_assigned", services.change_status, sv.fiona, w.pk, 1, "in_progress", on_behalf_of=sv.tess.pk)
    with pytest.raises(Http404):
        services.change_status(sv.tess, w.pk, 1, "in_progress")
    assert (
        sv.patch("tess", f"/api/work-orders/{w.pk}/", {"row_version": 1, "assignee_id": sv.tess.pk}).status_code == 404
    )
    mine = sv.order()
    r = sv.patch("tess", f"/api/work-orders/{mine.pk}/", {"row_version": 1, "assignee_id": sv.theo.pk})
    assert r.status_code == 403
    r = sv.post(
        "tess", f"/api/work-orders/{mine.pk}/status/", {"row_version": 1, "status": "cancelled", "comment": "x"}
    )
    assert r.status_code == 403


def test_reassigning_started_work_returns_it_to_open(sv):
    w = sv.start(sv.order())
    w = services.update_order(sv.fiona, w.pk, 2, {"assignee_id": sv.theo.pk})
    assert (w.status, w.assignee, w.started_at) == ("open", sv.theo, None)
    assert w.events.last().changes == {
        "assignee": [services.person(sv.tess), services.person(sv.theo)], "status": ["in_progress", "open"],
    }  # fmt: skip
    with pytest.raises(Http404):
        services.change_status(sv.tess, w.pk, 3, "in_progress")
    assert sv.start(w).assignee == sv.theo


def test_work_under_review_can_neither_be_reassigned_nor_changed_nor_cancelled(sv):
    w, _ = sv.submitted()
    for fields in ({"assignee_id": sv.theo.pk}, {"assignee_id": None}, {"title": "X"}, {"review_required": False}):
        refused("not_editable", services.update_order, sv.fiona, w.pk, w.row_version, fields, status=409)
    refused("invalid_transition", services.change_status, sv.fiona, w.pk, w.row_version, "cancelled", "x")


def test_review_cannot_be_switched_off_after_the_start_or_a_submission(sv):
    w = sv.order(kind="preventive")
    w = services.update_order(sv.fiona, w.pk, 1, {"review_required": False})
    w = services.update_order(sv.fiona, w.pk, 2, {"review_required": True})
    w = sv.start(w)
    refused("work_started", services.update_order, sv.fiona, w.pk, w.row_version, {"review_required": False})
    w, _ = sv.review(sv.submit(w)[0], decision="rejected", note="Again, please")
    refused("work_started", services.update_order, sv.fiona, w.pk, w.row_version, {"review_required": False})
    w = services.update_order(sv.fiona, w.pk, w.row_version, {"assignee_id": sv.theo.pk})  # open again
    refused("work_started", services.update_order, sv.fiona, w.pk, w.row_version, {"review_required": False})
    inspection = sv.order()
    refused("review_mandatory", services.update_order, sv.fiona, inspection.pk, 1, {"review_required": False})
    routine = sv.start(sv.order(kind="preventive", review_required=False))
    on = services.update_order(sv.fiona, routine.pk, 2, {"review_required": True})  # stricter is always possible
    assert on.review_required and sv.submit(on)[0].status == "awaiting_review"


def test_the_checklist_is_fixed_once_work_has_started(sv):
    w = sv.order(checklist=CHECKLIST)
    w = services.update_order(sv.fiona, w.pk, 1, {"checklist": CHECKLIST[:1]})
    assert w.checklist == [{"id": 1, "text": "Fixings tight", "mandatory": True}]
    w = sv.start(w)
    refused("work_started", services.update_order, sv.fiona, w.pk, 3, {"checklist": []})
    w = services.update_order(sv.fiona, w.pk, 3, {"priority": "high", "due_date": today() + timedelta(days=3)})
    assert (w.status, w.priority) == ("in_progress", "high")


def test_a_manager_acts_for_a_technician_only_by_naming_them(sv):
    w = sv.order()
    refused("attribution_required", services.change_status, sv.fiona, w.pk, 1, "in_progress", status=400)
    refused("not_the_assignee", services.change_status, sv.fiona, w.pk, 1, "in_progress", on_behalf_of=sv.theo.pk)
    refused("not_the_assignee", services.change_status, sv.tess, w.pk, 1, "in_progress", on_behalf_of=sv.theo.pk)
    w = services.change_status(sv.fiona, w.pk, 1, "in_progress", on_behalf_of=sv.tess.pk)
    e = w.events.last()
    assert (e.actor_name, e.on_behalf_of_name) == ("fiona", "tess")
    refused("attribution_required", sv.submit, w, sv.fiona)
    w, record = sv.submit(w, sv.fiona, on_behalf_of=sv.tess.pk)
    assert (record.performed_by, record.submitted_by) == (sv.tess, sv.fiona)
    item = sv.get("frank", f"/api/service-records/{record.pk}/").json()
    assert (item["performed_by"], item["submitted_by"], item["on_behalf"]) == ("tess", "fiona", True)


# --- completion and review ------------------------------------------------------------------------------------------


def test_submission_review_and_completion(sv):
    w = sv.order(checklist=CHECKLIST, instructions="Check the wall")
    w, record = sv.submitted(w, results=PASSED, parts_text="2 bolts", minutes=35, follow_up="Paint next year")
    assert w.status == "awaiting_review" and record.review == "pending" and record.sequence == 1
    assert record.checklist == [
        {"id": 1, "text": "Fixings tight", "mandatory": True, "result": "ok", "note": ""},
        {"id": 2, "text": "Surface clean", "mandatory": False, "result": None, "note": ""},
    ]
    assert record.context["order"]["instructions"] == "Check the wall" and record.context["asset"]["code"] == "W-1"
    sv.asset.refresh_from_db()
    assert sv.asset.condition == "unknown"  # not accepted yet
    w, record = sv.review(w, note="Fine")
    assert w.status == "completed" and w.completed_at
    assert (record.review, record.reviewed_by, record.review_note) == ("approved", sv.fiona, "Fine")
    sv.asset.refresh_from_db()
    assert (sv.asset.condition, sv.asset.condition_on, sv.asset.row_version) == ("good", today(), 2)
    assert kinds(w) == ["created", "status", "submission", "review"] and kinds(sv.asset) == ["created", "condition"]
    assert w.events.last().changes["asset_condition"] == ["unknown", "good"]


def test_routine_work_without_review_completes_on_submission(sv):
    w, record = sv.submitted(sv.order(kind="preventive", review_required=False))
    assert (w.status, record.review, record.reviewed_by) == ("completed", "not_required", None)
    sv.asset.refresh_from_db()
    assert sv.asset.condition == "good"


def test_a_rejected_submission_stays_and_the_next_one_is_a_new_record(sv):
    w, first = sv.submitted(condition="poor")
    refused("comment_required", sv.review, w, decision="rejected", status=400)
    w, first = sv.review(w, decision="rejected", note="Photo of the corner is missing")
    assert w.status == "in_progress" and first.review == "rejected"
    sv.asset.refresh_from_db()
    assert sv.asset.condition == "unknown"
    w, second = sv.submit(w, work_done="Checked the corner too.")
    assert second.sequence == 2
    sv.review(w)
    stored = [(r.sequence, r.review, r.work_done) for r in w.records.order_by("sequence")]
    assert stored == [(1, "rejected", DONE["work_done"]), (2, "approved", "Checked the corner too.")]


def test_nobody_reviews_their_own_work(sv):
    # entered on someone's behalf: neither the manager who entered it nor, promoted, the technician who did it
    w = services.change_status(sv.fiona, sv.order().pk, 1, "in_progress", on_behalf_of=sv.tess.pk)
    w, _ = sv.submit(w, sv.fiona, on_behalf_of=sv.tess.pk)
    for decision in ("approved", "rejected"):
        refused("self_review", sv.review, w, decision=decision, note="x", status=403)
    detail = sv.get("fiona", f"/api/work-orders/{w.pk}/").json()
    assert detail["can_review"] is False and sv.get("frank", f"/api/work-orders/{w.pk}/").json()["can_review"] is True
    members.change_role(sv.owner, sv.project, sv.tess.pk, "facility_manager")
    refused("self_review", sv.review, w, sv.tess)
    assert sv.review(w, sv.frank)[0].status == "completed"


def test_the_owner_has_no_exception_from_the_self_review_rule(sv):
    for who in ("fiona", "frank"):
        members.remove_member(sv.owner, sv.project, getattr(sv, who).pk)  # the owner manages alone
    w = sv.order(user=sv.owner)
    w = services.change_status(sv.owner, w.pk, 1, "in_progress", on_behalf_of=sv.tess.pk)
    w, _ = sv.submit(w, sv.owner, on_behalf_of=sv.tess.pk)
    r = sv.post("owner", f"/api/work-orders/{w.pk}/review/", {"row_version": w.row_version, "decision": "approve"})
    assert r.status_code == 403 and r.json()["code"] == "self_review" and "another" in r.json()["detail"]
    w.refresh_from_db()
    assert w.status == "awaiting_review"


def test_submission_checks(sv):
    w = sv.start(sv.order(checklist=CHECKLIST))
    tomorrow = timezone.localdate() + timedelta(days=1)
    refused("performed_in_future", sv.submit, w, performed_on=tomorrow, results=PASSED, status=400)
    refused("checklist_incomplete", sv.submit, w)
    refused("checklist_mismatch", sv.submit, w, results={**PASSED, 3: {"result": "ok", "note": ""}})
    refused("checklist_note_required", sv.submit, w, results={1: {"result": "not_ok", "note": ""}})
    refused("checklist_note_required", sv.submit, w, results={1: {"result": "na", "note": ""}})
    refused("condition_required", sv.submit, w, results=PASSED, condition="unknown")
    assert CompletionRecord.objects.count() == 0
    _, record = sv.submit(w, results={1: {"result": "na", "note": "No fixings on this wall"}})
    assert record.checklist[0]["note"] == "No fixings on this wall"


@pytest.mark.parametrize(
    "change",
    [
        {"performed_on": None}, {"performed_on": "2026-13-01"}, {"performed_on": "1800-01-01"}, {"work_done": " "},
        {"work_done": None}, {"condition": None}, {"condition": "unknown"}, {"minutes": 0}, {"minutes": 14_401},
        {"minutes": "35"}, {"minutes": True}, {"checklist": "ok"}, {"checklist": [{"id": 1}]},
        {"checklist": [{"id": 1, "result": "ok"}, {"id": 1, "result": "ok"}]}, {"checklist": [{"result": "ok"}]},
        {"defects": 5}, {"parts_text": "x" * 10_001}, {"row_version": None}, {"row_version": "2"},
        {"work_done": "a\x00b"},
    ],
)  # fmt: skip
def test_invalid_submissions_are_refused_before_anything_is_written(sv, change):
    w = sv.start(sv.order())
    body = {"row_version": 2, "performed_on": today().isoformat(), "work_done": "Done", "condition": "good"} | change
    r = sv.post("tess", f"/api/work-orders/{w.pk}/submit/", body)
    assert r.status_code == 400, r.content
    w.refresh_from_db()
    assert w.status == "in_progress" and not w.records.exists()


def test_the_condition_follows_the_newest_accepted_observation(sv):
    old = sv.submitted(performed_on=days_ago(10), condition="poor")[0]
    services.update_asset(sv.fiona, sv.asset.pk, 1, {"condition": "fair"})  # observed today
    old, _ = sv.review(old)
    sv.asset.refresh_from_db()
    assert (sv.asset.condition, sv.asset.condition_on) == ("fair", today())  # backdated work does not replace it
    assert old.events.last().changes["asset_condition_kept"] == ["poor", "fair"]
    sv.review(sv.submitted(condition="good")[0])  # the same day, entered later
    sv.asset.refresh_from_db()
    assert sv.asset.condition == "good"


def test_of_two_records_from_one_day_the_later_submission_counts_whatever_the_review_order(sv):
    first = sv.submitted(sv.order(), condition="poor")[0]
    second = sv.submitted(sv.order(), condition="good")[0]
    sv.review(second)
    sv.review(first)
    sv.asset.refresh_from_db()
    assert sv.asset.condition == "good"


def test_amendments_add_to_a_record_without_changing_it(sv):
    w, record = sv.submitted()
    refused("not_accepted", services.amend, sv.fiona, record.pk, "x", "y", status=409)
    sv.review(w)
    record.refresh_from_db()
    before = {f.attname: getattr(record, f.attname) for f in record._meta.concrete_fields}
    url = f"/api/service-records/{record.pk}/amendments/"
    assert sv.post("fiona", url, {"text": "It was 3 bolts."}).status_code == 400  # a reason is required
    r = sv.post("fiona", url, {"text": "It was 3 bolts.", "reason": "Miscounted"})
    assert r.status_code == 201
    assert [(a["text"], a["reason"], a["author"]) for a in r.json()["amendments"]] == [
        ("It was 3 bolts.", "Miscounted", "fiona")
    ]
    record.refresh_from_db()
    assert before == {f.attname: getattr(record, f.attname) for f in record._meta.concrete_fields}
    assert kinds(w)[-1] == "amendment" and RecordAmendment.objects.count() == 1
    own = sv.get("tess", f"/api/service-records/{record.pk}/").json()
    assert own["amendments"][0]["text"] == "It was 3 bolts." and "author" not in own["amendments"][0]


# --- requests -------------------------------------------------------------------------------------------------------


def test_accepting_a_defect_creates_one_corrective_order(sv):
    w = sv.start(sv.order())
    r, created = sv.request(w, description="Cracked corner\nnear the door")
    assert created and r.asset == sv.asset and r.requester_name == "tess"
    body = {"row_version": 1, "decision": "accept", "note": "Please fix",
            "order": {"assignee_id": sv.theo.pk, "due_date": today().isoformat(),
                      "checklist": [{"text": "Corner sealed"}]}}  # fmt: skip
    done = sv.post("fiona", f"/api/service-requests/{r.pk}/decide/", body)
    assert done.status_code == 200 and done.json()["status"] == "accepted"
    repair = WorkOrder.objects.get(request=r)
    assert (repair.kind, repair.review_required, repair.assignee, repair.priority) == (
        "corrective", True, sv.theo, "high",
    )  # fmt: skip
    assert repair.title == "Repair: Cracked corner" and repair.instructions == r.description
    again = sv.post("frank", f"/api/service-requests/{r.pk}/decide/", body | {"row_version": 2})
    assert again.status_code == 409 and again.json()["code"] == "already_decided"
    assert WorkOrder.objects.filter(request=r).count() == 1
    mine = sv.get("tess", f"/api/service-requests/{r.pk}/").json()  # the decision, but not the order
    assert mine["decision_note"] == "Please fix" and "work_order" not in mine and "decided_by" not in mine
    assert "fiona" not in json.dumps(mine) and str(repair.pk) not in json.dumps(mine)
    assert sv.get("tess", f"/api/work-orders/{repair.pk}/").status_code == 404


def test_a_failed_acceptance_changes_nothing(sv):
    r, _ = sv.request(sv.start(sv.order()))
    refused("assignee_not_technician", services.decide, sv.fiona, r.pk, 1, "accept", order={"assignee_id": sv.wendy.pk})
    r.refresh_from_db()
    assert (r.status, r.row_version) == ("submitted", 1) and WorkOrder.objects.filter(kind="corrective").count() == 0


def test_a_question_is_answered_and_never_becomes_an_order(sv):
    r, _ = sv.request(sv.start(sv.order()), kind="clarification", description="Which sealant?")
    refused("not_a_defect", services.decide, sv.fiona, r.pk, 1, "accept", status=400)
    refused("comment_required", services.decide, sv.fiona, r.pk, 1, "answer")
    r = services.decide(sv.fiona, r.pk, 1, "answer", "The grey one")
    assert (r.status, r.decision_note) == ("answered", "The grey one") and WorkOrder.objects.count() == 1
    d, _ = sv.request(sv.start(sv.order()))
    refused("not_a_question", services.decide, sv.fiona, d.pk, 1, "answer", "x")


def test_the_board_can_ask_back_and_the_conversation_is_kept(sv):
    w = sv.start(sv.order())
    r, _ = sv.request(w)
    refused("nothing_asked", services.reply, sv.tess, r.pk, 1, "x")
    r = services.decide(sv.fiona, r.pk, 1, "clarify", "Which corner?")
    refused("already_asked", services.decide, sv.frank, r.pk, 2, "clarify", "And when?")
    with pytest.raises(PermissionDenied):
        services.reply(sv.fiona, r.pk, 2, "x")
    r = services.reply(sv.tess, r.pk, 2, "The left one")
    assert r.status == "submitted" and r.description == "Cracked corner"
    refused("comment_required", services.decide, sv.fiona, r.pk, 3, "reject")
    services.decide(sv.fiona, r.pk, 3, "reject", "Already known")
    seen = sv.get("tess", f"/api/service-requests/{r.pk}/").json()
    assert [(e["kind"], e["actor"], e["comment"]) for e in seen["events"]] == [
        ("created", "tess", ""), ("question", None, "Which corner?"), ("reply", "tess", "The left one"),
        ("decision", None, "Already known"),
    ]  # fmt: skip
    board = sv.get("frank", f"/api/service-requests/{r.pk}/").json()
    assert board["decided_by"] == "fiona" and board["requester"] == "tess"


def test_the_requester_can_withdraw_before_the_decision(sv):
    w = sv.start(sv.order())
    r, _ = sv.request(w)
    with pytest.raises(Http404):
        services.withdraw(sv.theo, r.pk, 1)
    assert services.withdraw(sv.tess, r.pk, 1, "My mistake").status == "withdrawn"
    refused("already_decided", services.decide, sv.fiona, r.pk, 2, "accept")
    other, _ = sv.request(w)
    services.decide(sv.fiona, other.pk, 1, "accept")
    refused("already_decided", services.withdraw, sv.tess, other.pk, 2, status=409)


def test_a_repeated_request_id_returns_the_first_request_only_for_the_same_content(sv):
    w, other = sv.start(sv.order()), sv.order(assignee="theo")
    rid = uuid.uuid4()
    body = {"request_id": str(rid), "work_order_id": str(w.pk), "kind": "defect", "description": "Cracked"}
    url = f"/api/projects/{sv.project.pk}/service-requests/"
    first, second = sv.post("tess", url, body), sv.post("tess", url, body)
    assert (first.status_code, second.status_code) == (201, 200) and first.json()["id"] == second.json()["id"]
    for change in ({"description": "Other"}, {"kind": "clarification"}, {"priority": "high"}):
        r = sv.post("tess", url, body | change)
        assert r.status_code == 409 and r.json()["code"] == "request_id_conflict"
    r = sv.post("theo", url, body | {"work_order_id": str(other.pk)})  # another person's id: no detail about it
    assert r.status_code == 409 and set(r.json()) == {"code", "detail"}
    assert ServiceRequest.objects.count() == 1 and ServiceRequest.objects.get().description == "Cracked"
    services.decide(sv.fiona, first.json()["id"], 1, "accept")
    assert sv.post("tess", url, body).json()["status"] == "accepted"  # a late retry changes nothing


def test_requests_need_an_active_order_of_the_requester(sv):
    theirs = sv.order(assignee="theo")
    refused("order_not_found", sv.request, theirs, status=404)
    refused("order_not_found", sv.request, sv.order(assignee=None))
    done = sv.review(sv.submitted()[0])[0]
    refused("order_not_found", sv.request, done)
    with pytest.raises(PermissionDenied):
        sv.request(theirs, sv.fiona)


# --- what a technician sees, over time ------------------------------------------------------------------------------


def technician_view(sv, who="tess"):
    p = f"/api/projects/{sv.project.pk}"
    lists = ("assets", "work-orders", "service-records", "service-requests")
    return {name: sv.get(who, f"{p}/{name}/").json() for name in lists}


def counts(view) -> dict:
    return {k: v["count"] for k, v in view.items()}


def test_the_technicians_access_follows_the_assignment(sv):
    sv.register(COLUMN, "C-1", "Column")
    hidden = sv.order(assignee="theo", title="Theo's secret work")
    nothing = {"assets": 0, "work-orders": 0, "service-records": 0, "service-requests": 0}
    assert counts(technician_view(sv)) == nothing
    w = sv.order()
    asset = f"/api/assets/{sv.asset.pk}/"
    assert counts(technician_view(sv)) == nothing | {"assets": 1, "work-orders": 1}
    assert sv.get("tess", asset).status_code == 200
    sv.request(sv.start(w))
    w.refresh_from_db()
    w, record = sv.submit(w)
    assert sv.get("tess", asset).status_code == 200  # still their work while it is reviewed
    w, _ = sv.review(w)
    # completed: the order and the record stay readable, the asset does not
    assert counts(technician_view(sv)) == {"assets": 0, "work-orders": 1, "service-records": 1, "service-requests": 1}
    assert sv.get("tess", asset).status_code == 404
    services.update_asset(sv.fiona, sv.asset.pk, 2, {"code": "SECRET-9", "name": "Renamed later"})
    body = json.dumps([technician_view(sv), sv.get("tess", f"/api/work-orders/{w.pk}/").json(),
                       sv.get("tess", f"/api/service-records/{record.pk}/").json()])  # fmt: skip
    for secret in ("SECRET-9", "Renamed later", "Theo", "theo", "fiona", str(hidden.pk)):
        assert secret not in body, secret
    orders = f"/api/projects/{sv.project.pk}/work-orders/"
    assert sv.get("tess", f"{orders}?q=SECRET").json()["count"] == 0  # nor through the search
    assert sv.get("fiona", f"{orders}?q=SECRET").json()["count"] == 2


def test_reassignment_and_cancellation_end_the_access(sv):
    w, rejected = sv.submitted()
    w, rejected = sv.review(w, decision="rejected", note="Again")
    r, _ = sv.request(w)
    services.update_order(sv.fiona, w.pk, w.row_version, {"assignee_id": sv.theo.pk})
    for path in (f"/api/work-orders/{w.pk}/", f"/api/assets/{sv.asset.pk}/"):
        assert sv.get("tess", path).status_code == 404
        assert sv.get("theo", path).status_code == 200
    assert sv.get("tess", f"/api/service-records/{rejected.pk}/").json()["review_note"] == "Again"  # their own
    assert sv.get("tess", f"/api/service-requests/{r.pk}/").status_code == 200
    # the new technician sees neither the earlier submission nor who made it
    seen = sv.get("theo", f"/api/work-orders/{w.pk}/").json()
    assert seen["records"] == [] and "tess" not in json.dumps(seen) and "fiona" not in json.dumps(seen)
    for path in (f"/api/service-records/{rejected.pk}/", f"/api/service-requests/{r.pk}/"):
        assert sv.get("theo", path).status_code == 404
    w.refresh_from_db()
    services.change_status(sv.fiona, w.pk, w.row_version, "cancelled", "Not needed")
    assert sv.get("theo", f"/api/work-orders/{w.pk}/").status_code == 404
    assert counts(technician_view(sv, "theo"))["work-orders"] == 0


def test_a_technician_sees_the_assets_history_without_names(sv):
    w, _ = sv.submitted(defects="Hairline crack", minutes=90)
    sv.review(w, note="Checked by fiona")
    rejected = sv.submitted(sv.order(), work_done="Rejected text")[0]
    sv.review(rejected, decision="rejected", note="No")
    sv.order(assignee="theo")
    seen = sv.get("theo", f"/api/assets/{sv.asset.pk}/").json()
    assert [h["defects"] for h in seen["history"]] == ["Hairline crack"]
    assert set(seen["history"][0]) == {
        "performed_on", "kind", "title", "work_done", "condition", "defects", "follow_up", "amendments",
    }  # fmt: skip
    body = json.dumps(seen)
    for hidden in ("tess", "fiona", "Rejected text", "events", "orders", "minutes", "row_version", "created_by"):
        assert hidden not in body, hidden


def test_a_technician_gets_no_hidden_totals_from_filters_or_the_summary(sv):
    sv.order(assignee="theo")
    sv.order(assignee=None)
    sv.order()
    p = f"/api/projects/{sv.project.pk}"
    for query in ("", f"?assignee={sv.theo.pk}", "?assignee=none", f"?asset={sv.asset.pk}", "?active=1", "?q=WO-1"):
        rows = sv.get("tess", f"{p}/work-orders/{query}").json()
        assert all(r["assignee"]["id"] == sv.tess.pk for r in rows["results"]), query
        assert rows["count"] <= 1
    s = sv.get("tess", f"{p}/service/summary/").json()
    assert sum(s["orders"].values()) == 1 and not {"assets", "unassigned"} & set(s)
    full = sv.get("fiona", f"{p}/service/summary/").json()
    assert full["orders"]["open"] == 3 and full["unassigned"] == 1 and full["assets"]["current"] == 1


def test_service_rows_of_another_project_do_not_exist(sv, make_user, make_project):
    other = make_project(make_user("olga"), "Other")
    for user in (sv.tess, sv.fiona):  # members there too, with a service role
        members.add_member(other.created_by, other, user.username, "technician")
    outsider = make_user("fred")
    ProjectMembership.objects.create(project=other, user=outsider, role="facility_manager")
    w, record = sv.submitted()
    r, _ = sv.request(w)
    paths = [f"/api/assets/{sv.asset.pk}/", f"/api/work-orders/{w.pk}/", f"/api/service-records/{record.pk}/",
             f"/api/service-requests/{r.pk}/", f"/api/projects/{sv.project.pk}/assets/"]  # fmt: skip
    for path in paths:
        assert sv.get(outsider, path).status_code == 404
    assert sv.get("tess", f"/api/projects/{other.pk}/service-records/").json()["count"] == 0


# --- list filters ---------------------------------------------------------------------------------------------------


def test_manager_filters(sv):
    column = sv.register(COLUMN, "C-1", "Column", serial_number="SN-77")
    late = sv.order(column, due_date=days_ago(2), priority="high", assignee="theo", title="Late one")
    sv.order(due_date=today())
    p = f"/api/projects/{sv.project.pk}"

    def found(query):
        return [r["number"] for r in sv.get("fiona", f"{p}/work-orders/{query}").json()["results"]]

    assert found("") == [1, 2]  # by due date
    for query in ("?overdue=1", "?priority=high", f"?assignee={sv.theo.pk}", f"?asset={column.pk}", "?q=late",
                  "?q=c-1", "?q=wo-1"):  # fmt: skip
        assert found(query) == [late.number], query
    assert found("?status=completed,cancelled") == [] and found("?kind=inspection&active=1") == [1, 2]
    for bad in ("?status=done", "?asset=x", "?assignee=x", "?q=%00", "?assignee=99999999999"):
        assert sv.get("fiona", f"{p}/work-orders/{bad}").status_code == 400, bad
    codes = lambda q: [a["code"] for a in sv.get("fiona", f"{p}/assets/{q}").json()["results"]]  # noqa: E731
    assert codes("") == ["C-1", "W-1"] and codes("?q=sn-77") == ["C-1"] and codes(f"?global_id={WALL_SOUTH}") == ["W-1"]
    assert codes("?condition=good") == [] and codes(f"?model={sv.model.pk}&current=1") == ["C-1", "W-1"]
    row = sv.get("fiona", f"{p}/assets/?q=C-1").json()["results"][0]
    assert (row["open_orders"], row["overdue_orders"]) == (1, 1)
    sv.review(sv.submitted(performed_on=days_ago(5))[0])
    records = lambda q: sv.get("fiona", f"{p}/service-records/{q}").json()["count"]  # noqa: E731
    assert records(f"?performed_after={days_ago(6)}&performed_before={days_ago(4)}") == 1
    assert records(f"?performed_after={days_ago(3)}") == 0 and records("?q=w-1&review=approved") == 1


def test_the_people_list_has_only_who_can_be_chosen(sv):
    sv.order()
    people = sv.get("fiona", f"/api/projects/{sv.project.pk}/service/people/").json()
    assert [(t["username"], t["active_orders"]) for t in people["technicians"]] == [("tess", 1), ("theo", 0)]
    assert [r["username"] for r in people["responsible"]] == ["alice", "fiona", "frank"]


# --- role changes ---------------------------------------------------------------------------------------------------


def test_losing_the_technician_role_releases_unfinished_work_and_keeps_submissions(sv):
    opened, started = sv.order(), sv.start(sv.order())
    blocked = services.change_status(sv.tess, sv.start(sv.order()).pk, 2, "blocked", "No ladder")
    review, record = sv.submitted()
    r = sv.patch("owner", f"/api/projects/{sv.project.pk}/members/{sv.tess.pk}/", {"role": "worker"})
    assert r.status_code == 200 and r.json()["unassigned_work_orders"] == 3 and r.json()["unassigned_tasks"] == 0
    for w in (opened, started, blocked):
        w.refresh_from_db()
        assert (w.status, w.assignee, w.started_at) == ("open", None, None)
        last = w.events.last()
        assert last.kind == "assignment" and "role changed from technician to worker" in last.comment
    review.refresh_from_db()
    assert (review.status, review.assignee) == ("awaiting_review", sv.tess)
    for path in (f"/api/work-orders/{review.pk}/", f"/api/service-records/{record.pk}/",
                 f"/api/projects/{sv.project.pk}/service/summary/"):  # fmt: skip
        assert sv.get("tess", path).status_code == 403
    # the review still works; rejected, the work goes to somebody else
    w, record = sv.review(review, decision="rejected", note="Not finished")
    assert (w.status, w.assignee) == ("open", None)
    assert record.performed_by_name == "tess" and record.performed_by == sv.tess
    # back in the role: their own record is readable again, the released work is not theirs
    members.change_role(sv.owner, sv.project, sv.tess.pk, "technician")
    assert counts(technician_view(sv)) == {"assets": 0, "work-orders": 0, "service-records": 1, "service-requests": 0}


def test_an_approved_submission_of_a_former_technician_completes(sv):
    w, _ = sv.submitted()
    members.remove_member(sv.owner, sv.project, sv.tess.pk)
    w, record = sv.review(w)
    assert w.status == "completed" and record.performed_by_name == "tess"
    assert sv.get("tess", f"/api/service-records/{record.pk}/").status_code == 404


def test_responsibility_ends_with_the_role(sv):
    a = services.update_asset(sv.fiona, sv.asset.pk, 1, {"responsible": None})
    services.update_asset(sv.fiona, a.pk, 1, {"responsible_id": sv.frank.pk})
    members.change_role(sv.owner, sv.project, sv.frank.pk, "owner")
    sv.asset.refresh_from_db()
    assert sv.asset.responsible == sv.frank  # still eligible
    _, released = members.change_role(sv.owner, sv.project, sv.frank.pk, "manager")
    assert released == {"unassigned_tasks": 0, "cleared_responsibilities": 1}
    sv.asset.refresh_from_db()
    assert sv.asset.responsible is None and "role changed" in sv.asset.events.last().comment


def test_a_worker_becoming_a_technician_loses_their_tasks_and_the_other_way_round(sv):
    from tasks.services import create_task

    task = create_task(sv.maria, sv.project, version_id=sv.v1.pk, global_id=COLUMN, title="Paint",
                       assignee_id=sv.wendy.pk)  # fmt: skip
    _, released = members.change_role(sv.owner, sv.project, sv.wendy.pk, "technician")
    assert released == {"unassigned_tasks": 1}
    assert sv.get("wendy", f"/api/tasks/{task.pk}/").status_code == 403
    sv.order(assignee="wendy")
    _, released = members.change_role(sv.owner, sv.project, sv.wendy.pk, "worker")
    assert released == {"unassigned_tasks": 0, "unassigned_work_orders": 1}


def test_the_last_owner_cannot_become_a_facility_manager(sv):
    r = sv.patch("owner", f"/api/projects/{sv.project.pk}/members/{sv.owner.pk}/", {"role": "facility_manager"})
    assert r.status_code == 409 and r.json()["code"] == "last_owner"


def test_only_the_owner_sees_work_order_counts_in_the_member_list(sv):
    sv.order()
    url = f"/api/projects/{sv.project.pk}/members/"
    rows = {m["username"]: m for m in sv.get("owner", url).json()}
    assert rows["tess"]["open_work_order_count"] == 1 and rows["wendy"]["open_work_order_count"] == 0
    assert all("open_work_order_count" not in m for m in sv.get("maria", url).json())


def test_deleting_an_account_keeps_names_in_the_records(sv):
    w, record = sv.submitted()
    sv.review(w)
    started = sv.start(sv.order())
    sv.tess.delete()
    record.refresh_from_db()
    started.refresh_from_db()
    assert (record.performed_by, record.performed_by_name) == (None, "tess")
    assert started.assignee is None and started.events.last().actor_name == "tess"
    back = services.update_order(sv.fiona, started.pk, started.row_version, {"assignee_id": sv.theo.pk})
    assert back.status == "open"


# --- IFC review metadata --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["fiona", "tess"])
def test_service_roles_get_the_ifc_but_not_who_reviewed_it(sv, who):
    reasons = [
        {"code": "class_changed", "version": 2, "from": "IFCWALL", "to": "IFCSLAB"},
        {"code": "reviewed", "by_id": sv.maria.pk, "by": "maria", "at": "2026-12-01T00:00:00", "version": 2,
         "note": "Private note about the site", "previous_reasons": [{"code": "reviewed", "by": "maria", "note": "x"}]},
    ]  # fmt: skip
    BimObject.objects.filter(global_id=COLUMN).update(review_reasons=reasons)
    paths = f"/api/versions/{sv.v1.pk}/elements/{COLUMN}/", f"/api/models/{sv.model.pk}/objects/{COLUMN}/"
    for path in paths:
        body = sv.get(who, path)
        assert body.status_code == 200
        assert "maria" not in body.content.decode() and "Private note" not in body.content.decode()
        data = body.json()
        assert data.get("bim_object", data)["review_reasons"] == [
            reasons[0],
            {"code": "reviewed", "at": "2026-12-01T00:00:00", "version": 2, "previous_reasons": [{"code": "reviewed"}]},
        ]
        for other in ("owner", "maria", "wendy", "carol"):  # unchanged for the earlier roles
            data = sv.get(other, path).json()
            assert data.get("bim_object", data)["review_reasons"] == reasons
    assert sv.get(who, f"/api/versions/{sv.v1.pk}/file").status_code == 200


def test_every_event_names_its_actor_and_project(sv):
    w, record = sv.submitted()
    sv.review(w)
    services.amend(sv.fiona, record.pk, "x", "y")
    assert ServiceEvent.objects.exclude(project=sv.project).count() == 0
    assert not ServiceEvent.objects.filter(actor_name="").exists()

"""Requirement lifecycle, material readiness and availability estimates (v0.4.0, ADR-004)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.db import IntegrityError, connection, transaction

from bim.models import BimObject
from logistics import queries, readiness, services
from logistics.models import InventoryTxn, TaskMaterialRequirement
from tasks import services as task_services
from tasks.models import Task, TaskEvent

from .ifc_edits import COLUMN, WALL_EAST
from .logistics_helpers import (
    SOON,
    balance,
    consistent,
    delivery,
    held,
    move,
    refused,
    requirement,
    row_version,
    supplier,
    task,
)

pytestmark = pytest.mark.django_db
TODAY = date.today()


def state(site, t, user=None) -> str:
    return queries.task_materials(user or site.maria, t.pk)["readiness"]["state"]


def readiness_of(site, t, user=None) -> dict:
    return queries.task_materials(user or site.maria, t.pk)["readiness"]


def approve(site, req):
    return services.review_requirement(site.lena, req.pk, row_version(req), "approve")


def set_quantity(site, req, quantity):
    return services.update_requirement(site.maria, req.pk, row_version(req), quantity=quantity)


def set_status(user, t, status, comment=""):
    return task_services.change_status(user, t.pk, row_version(t), status, comment)


def estimates(site, *tasks) -> list:
    out = []
    for t in tasks:
        (r,) = queries.task_materials(site.maria, t.pk)["requirements"]
        out.append(r["estimate"])
    return out


# --- states --------------------------------------------------------------------------------------------------------


def test_a_task_without_requirements_is_not_defined_or_marked_as_needing_none(lx):
    t = task(lx)
    assert state(lx, t) == "not_defined"
    task_services.update_task(lx.maria, t.pk, 1, {"materials_not_required": True})
    assert state(lx, t) == "not_required"
    req = requirement(lx, Task.objects.get(pk=t.pk), lx.hinge, "2", approve=False)
    t.refresh_from_db()
    assert (t.materials_not_required, state(lx, t)) == (False, "awaiting_review")  # adding one clears the flag
    assert TaskEvent.objects.filter(task=t, kind="edit", changes__materials_not_required=[True, False]).exists()
    with pytest.raises(task_services.TaskError) as e:
        task_services.update_task(lx.maria, t.pk, t.row_version, {"materials_not_required": True})
    assert e.value.code == "has_requirements"
    with (
        pytest.raises(IntegrityError, match="active material requirements"),
        transaction.atomic(),
        connection.cursor() as c,
    ):
        c.execute("UPDATE task SET materials_not_required = true WHERE id = %s", [t.pk])
    services.cancel_requirement(lx.maria, req.pk, row_version(req))
    task_services.update_task(lx.maria, t.pk, t.row_version, {"materials_not_required": True})
    assert state(lx, t) == "not_required"


def test_readiness_moves_through_review_reservation_and_issue(lx):
    t = task(lx)
    hinges = requirement(lx, t, lx.hinge, "2", approve=False)
    cable = requirement(lx, t, lx.cable, "10", approve=False)
    assert state(lx, t) == "awaiting_review"
    approve(lx, hinges)
    services.review_requirement(lx.lena, cable.pk, row_version(cable), "request_changes", "Use 3x2.5 cable")
    assert state(lx, t) == "awaiting_review"  # changes requested is not approved either
    set_quantity(lx, cable, "12")
    approve(lx, cable)
    assert readiness_of(lx, t) == {"state": "not_ready", "missing_count": 2, "at_risk": False, "element_issue": None}
    move(lx, "reserve", "1", req=hinges)
    assert (state(lx, t), readiness_of(lx, t)["missing_count"]) == ("partial", 2)
    move(lx, "reserve", "1", req=hinges)
    move(lx, "reserve", "12", req=cable)
    assert state(lx, t) == "ready"
    move(lx, "issue", "2", req=hinges)
    assert state(lx, t) == "ready"  # issued quantities count too
    set_quantity(lx, hinges, "3")
    assert state(lx, t) == "awaiting_review"  # reservations never make an unapproved requirement ready
    approve(lx, hinges)
    assert (state(lx, t), readiness_of(lx, t)["missing_count"]) == ("partial", 1)
    assert consistent()


def test_cancelled_requirements_do_not_count_and_release_their_reservation(lx):
    t = task(lx)
    hinges = requirement(lx, t, lx.hinge, "2")
    move(lx, "reserve", "2", req=hinges)
    cable = requirement(lx, t, lx.cable, "5", approve=False)
    assert state(lx, t) == "awaiting_review"
    services.cancel_requirement(lx.maria, cable.pk, row_version(cable))
    assert state(lx, t) == "ready"
    services.cancel_requirement(lx.maria, hinges.pk, row_version(hinges))
    assert (state(lx, t), balance(lx.hinge)) == ("not_defined", ("4", "0", "0"))
    release = InventoryTxn.objects.filter(kind="release").get()
    assert (release.reserved_delta, release.reason) == (-2, "Requirement cancelled by maria.")
    assert refused(services.cancel_requirement, lx.maria, hinges.pk, row_version(hinges)) == "cancelled"
    requirement(lx, t, lx.hinge, "1")  # a cancelled requirement does not block a new one
    assert refused(requirement, lx, t, lx.hinge, "1") == "duplicate_requirement"
    assert consistent()


def test_a_requirement_with_issued_material_cannot_be_cancelled(lx):
    req = requirement(lx, task(lx), lx.hinge, "2")
    move(lx, "reserve", "2", req=req)
    move(lx, "issue", "1", req=req)
    assert refused(services.cancel_requirement, lx.maria, req.pk, row_version(req)) == "has_issued"
    move(lx, "return", "1", req=req, reason="Not needed")
    services.cancel_requirement(lx.maria, req.pk, row_version(req))
    assert (balance(lx.hinge), held(req)) == (("4", "0", "0"), ("0", "0"))
    assert consistent()


def test_two_tasks_cannot_both_be_ready_on_the_same_stock(lx):
    first = task(lx, "Door 1", deadline=TODAY + timedelta(days=3))
    second = task(lx, "Door 2", deadline=TODAY + timedelta(days=4))
    a = requirement(lx, first, lx.hinge, "4")
    b = requirement(lx, second, lx.hinge, "4")
    move(lx, "reserve", "4", req=a)
    assert refused(move, lx, "reserve", "1", req=b) == "insufficient_stock"
    assert (state(lx, first), state(lx, second)) == ("ready", "not_ready")
    assert estimates(lx, second) == [{"source": "none", "date": None}]
    delivery(lx, supplier(lx), "PO-1", [(lx.hinge, "10", SOON, None)])
    assert estimates(lx, second) == [{"source": "incoming", "date": SOON.isoformat()}]  # never "stock"


# --- the lifecycle -------------------------------------------------------------------------------------------------


def test_lowering_a_requirement_releases_the_excess_but_never_goes_below_what_was_issued(lx):
    req = requirement(lx, task(lx), lx.hinge, "4")
    move(lx, "reserve", "4", req=req)
    move(lx, "issue", "2", req=req)
    set_quantity(lx, req, "3")
    req.refresh_from_db()
    assert (req.status, held(req), balance(lx.hinge)) == ("pending_review", ("1", "2"), ("2", "1", "2"))
    release = InventoryTxn.objects.filter(kind="release").get()
    assert (release.reserved_delta, release.reason) == (-1, "Requirement lowered from 4 to 3 by maria.")
    with pytest.raises(services.LogisticsError) as e:
        set_quantity(lx, req, "1")
    assert (e.value.code, e.value.extra) == ("below_issued", {"issued": "2"})
    set_quantity(lx, req, "6")  # raising keeps the reservation; review again
    assert held(req) == ("1", "2")
    event = TaskEvent.objects.filter(kind="materials").order_by("-id").first()
    assert event.changes == {
        "material": {"code": "HINGE-01", "name": "Door hinge", "unit": "pcs"},
        "action": "changed",
        "quantity": ["3", "6"],
    }
    assert consistent()


def test_review_rules(lx):
    req = requirement(lx, task(lx), lx.hinge, "2", approve=False)
    assert refused(services.review_requirement, lx.lena, req.pk, 1, "request_changes") == "required"
    assert refused(services.review_requirement, lx.lena, req.pk, 1, "maybe") == "invalid_decision"
    assert refused(services.review_requirement, lx.lena, req.pk, 7, "approve") == "stale"
    services.review_requirement(lx.lena, req.pk, 1, "request_changes", "Hinges come in pairs: 2 or 4?")
    assert refused(services.review_requirement, lx.lena, req.pk, 2, "approve") == "not_pending"
    services.update_requirement(lx.maria, req.pk, 2, note="Pairs: 2 is right")  # a note does not resubmit
    assert TaskMaterialRequirement.objects.get(pk=req.pk).status == "changes_requested"
    services.update_requirement(lx.maria, req.pk, 3, quantity="4")
    r = TaskMaterialRequirement.objects.get(pk=req.pk)
    assert (r.status, r.review_comment, r.reviewed_by) == ("pending_review", "", None)


def test_a_completed_task_freezes_its_requirements_until_it_is_reopened(lx):
    t = task(lx)
    req = requirement(lx, t, lx.hinge, "3")
    move(lx, "reserve", "3", req=req)
    move(lx, "issue", "1", req=req)
    set_status(lx.wendy, t, "completed")  # completing consumes nothing
    assert (balance(lx.hinge), held(req)) == (("3", "2", "1"), ("2", "1"))
    assert refused(requirement, lx, t, lx.cable, "1") == "task_completed"
    assert refused(set_quantity, lx, req, "2") == "task_completed"
    assert refused(move, lx, "reserve", "1", req=req) == "task_completed"
    assert refused(move, lx, "issue", "1", req=req) == "task_completed"
    summary = queries.logistics_summary(lx.lena, lx.project)
    assert summary["reservations_on_completed_tasks"] == 1
    queue = queries.requirement_queue(lx.lena, lx.project, reserved_on_completed=True)
    assert [x["task"]["title"] for x in queries.queue_items(queue)] == ["Hang door"]
    move(lx, "release", "1", req=req)  # releases and returns stay possible
    move(lx, "return", "1", req=req, reason="Left over")
    set_status(lx.maria, Task.objects.get(pk=t.pk), "in_progress", "One more hinge needed")
    assert (held(req), state(lx, t)) == (("1", "0"), "partial")
    move(lx, "reserve", "2", req=req)
    assert state(lx, t) == "ready"
    assert consistent()


@pytest.mark.parametrize(("change", "issue"), [({"needs_review": True}, "needs_review"),
                                                ({"status": "removed"}, "removed")])  # fmt: skip
def test_an_unresolved_element_is_reported_and_blocks_new_commitments_only(lx, change, issue):
    t = task(lx)
    req = requirement(lx, t, lx.hinge, "2")
    move(lx, "reserve", "2", req=req)
    move(lx, "issue", "1", req=req)
    BimObject.objects.filter(pk=t.bim_object_id).update(**change)
    assert readiness_of(lx, t) == {"state": "ready", "missing_count": 0, "at_risk": False, "element_issue": issue}
    code = f"element_{issue}"
    set_quantity(lx, req, "3")
    approve(lx, req)
    assert refused(move, lx, "reserve", "1", req=req) == code
    assert refused(move, lx, "issue", "1", req=req) == code
    assert refused(requirement, lx, t, lx.cable, "1") == code
    move(lx, "release", "1", req=req)  # safe release
    move(lx, "return", "1", req=req, reason="Element under review")
    assert consistent()


# --- at risk and summaries -----------------------------------------------------------------------------------------


def test_open_tasks_due_soon_without_ready_materials_are_at_risk(lx, settings):
    settings.LOGISTICS_RISK_DAYS = 7
    soon = task(lx, "Soon, nothing defined", deadline=TODAY + timedelta(days=7))
    late = task(lx, "Overdue, partial", global_id=WALL_EAST, deadline=TODAY - timedelta(days=1))
    later = task(lx, "Later", global_id=COLUMN, deadline=TODAY + timedelta(days=8))
    ready = task(lx, "Soon but ready", deadline=TODAY + timedelta(days=2))
    none = task(lx, "No deadline")
    move(lx, "reserve", "1", req=requirement(lx, late, lx.hinge, "2"))
    move(lx, "reserve", "1", req=requirement(lx, ready, lx.hinge, "1"))
    assert [readiness_of(lx, t)["at_risk"] for t in (soon, late, later, ready, none)] == [
        True, True, False, False, False
    ]  # fmt: skip
    done = task(lx, "Done", deadline=TODAY)
    set_status(lx.wendy, done, "completed")
    assert readiness_of(lx, done)["at_risk"] is False
    counts = readiness.counts(Task.objects.filter(project=lx.project))
    assert counts == {
        "by_state": {"not_defined": 3, "not_required": 0, "awaiting_review": 0, "not_ready": 0, "partial": 1,
                     "ready": 1},
        "at_risk": 2,
    }  # fmt: skip


def test_the_logistics_summary(lx):
    t = task(lx, deadline=TODAY + timedelta(days=1))
    requirement(lx, t, lx.hinge, "10")  # 4 available: a shortage of 6
    requirement(lx, task(lx, "Other", global_id=WALL_EAST), lx.cable, "1", approve=False)
    s = supplier(lx)
    delivery(lx, s, "PO-1", [(lx.hinge, "10", SOON, None)])
    delivery(lx, s, "PO-2", [(lx.cable, "50", TODAY - timedelta(days=2), None)])
    summary = queries.logistics_summary(lx.lena, lx.project)
    assert summary == {
        "materials": 2,
        "shortages": 1,
        "pending_reviews": 1,
        "changes_requested": 0,
        "incoming_lines": 2,
        "overdue_lines": 1,
        "tasks": {
            "by_state": {"not_defined": 0, "not_required": 0, "awaiting_review": 1, "not_ready": 1, "partial": 0,
                         "ready": 0},
            "at_risk": 1,
        },
        "reservations_on_completed_tasks": 0,
    }  # fmt: skip


def test_the_logistics_summary_counts_every_task(lx):
    """Tasks in the same readiness state are counted one by one, and a task with several requirements once."""
    for title in ("A", "B", "C"):
        t = task(lx, title)
        requirement(lx, t, lx.hinge, "10")  # more than the 4 in stock: not ready
        requirement(lx, t, lx.cable, "1")
    by_state = queries.logistics_summary(lx.lena, lx.project)["tasks"]["by_state"]
    assert by_state["not_ready"] == 3
    assert sum(by_state.values()) == 3


# --- estimates -----------------------------------------------------------------------------------------------------


def test_estimates_hand_out_supply_once_in_queue_order(lx):
    """Queue: deadline (none last), priority, creation, id. Supply: stock, incoming by date, then overdue."""
    d1, d2 = TODAY + timedelta(days=5), TODAY + timedelta(days=9)
    t_late = task(lx, "Deadline d2", deadline=d2)
    t_early = task(lx, "Deadline d1, normal", deadline=d1)
    t_none = task(lx, "No deadline")
    t_high = task(lx, "Deadline d1, high", deadline=d1, priority="high")
    t_last = task(lx, "No deadline, created last")
    for t, q in ((t_late, "2"), (t_early, "2"), (t_none, "1"), (t_high, "1"), (t_last, "10")):
        requirement(lx, t, lx.hinge, q)
    s = supplier(lx)
    delivery(lx, s, "PO-IN", [(lx.hinge, "2", SOON, None)])
    delivery(lx, s, "PO-LATE", [(lx.hinge, "5", TODAY - timedelta(days=3), None)])
    # 4 in stock: t_high 1 + t_early 2 (stock, 1 left) -> t_late 2 (1 stock + 1 incoming) -> t_none 1 (incoming)
    # -> t_last 10 (5 overdue, then nothing: none)
    assert estimates(lx, t_high, t_early, t_late, t_none, t_last) == [
        {"source": "stock", "date": TODAY.isoformat()},
        {"source": "stock", "date": TODAY.isoformat()},
        {"source": "incoming", "date": SOON.isoformat()},
        {"source": "incoming", "date": SOON.isoformat()},
        {"source": "none", "date": None},
    ]
    services.cancel_requirement(lx.maria, *TaskMaterialRequirement.objects.filter(task=t_last).values_list(
        "pk", "row_version").get())  # fmt: skip
    requirement(lx, t_last, lx.hinge, "5")
    assert estimates(lx, t_last) == [{"source": "overdue", "date": None}]  # an overdue line has no date


def test_reserved_stock_is_not_offered_again_and_fully_covered_requirements_have_no_estimate(lx):
    first = task(lx, "First", deadline=TODAY + timedelta(days=1))
    second = task(lx, "Second", deadline=TODAY + timedelta(days=2))
    a = requirement(lx, first, lx.hinge, "3")
    requirement(lx, second, lx.hinge, "2")
    move(lx, "reserve", "3", req=a)
    assert estimates(lx, first, second) == [None, {"source": "none", "date": None}]  # 1 available, 2 needed


def test_the_worker_sees_their_task_materials_without_stock_or_ids(lx):
    t = task(lx)
    requirement(lx, t, lx.hinge, "2")
    view = queries.task_materials(lx.wendy, t.pk)
    (r,) = view["requirements"]
    assert set(r) == {"id", "material", "required", "reserved", "issued", "missing", "status", "note",
                      "review_comment", "estimate"}  # fmt: skip
    assert set(r["material"]) == {"code", "name", "unit"}
    assert set(view["task"]) >= {"title", "deadline", "assignee"} and "instructions" not in view["task"]

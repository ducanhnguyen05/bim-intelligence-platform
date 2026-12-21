"""Maintenance plans under concurrency (v0.6.0 CP2; lock order in projects/locks.py: 1, 3, 4b asset, 4c plan,
4e work order, 4f numbering). Every race runs on two real database connections: the first operation stops inside its
transaction holding its locks, the second is seen waiting, then both finish. No test relies on timing luck."""

from __future__ import annotations

from datetime import timedelta

import pytest

from bim import ingest as ingest_module
from bim.ingest import ingest
from projects import members
from service import plans, scheduler, services
from service.models import MaintenancePlan, WorkOrder

from .ifc_edits import WALL_EAST, demo_bytes, revised_demo
from .service_helpers import today
from .test_review_findings import upload
from .test_task_concurrency import code, race

pytestmark = pytest.mark.django_db(transaction=True)
F = today() + timedelta(days=10)  # within the 14 lead days: a tick today creates its order


def plan(sv, asset=None, **kw) -> MaintenancePlan:
    fields = {"kind": "inspection", "title": "Monthly check", "basis": "calendar", "interval_unit": "month",
              "interval_count": 1, "first_due": F, "default_assignee_id": sv.tess.pk} | kw  # fmt: skip
    return plans.create_plan(sv.fiona, (asset or sv.asset).pk, **fields)[0]


def tick():
    return scheduler.tick(today())


def orders(p) -> list[WorkOrder]:
    return list(WorkOrder.objects.filter(plan=p).order_by("occurrence_date"))


def test_two_ticks_create_one_order(sv, monkeypatch):
    p = plan(sv)
    r1, r2 = race(monkeypatch, scheduler, "event", tick, tick)
    assert (r1["value"]["orders_created"], r2["value"]["orders_created"]) == (1, 0)
    assert r2["value"]["failures"] == []
    assert len(orders(p)) == 1


def test_an_edit_waits_for_a_tick_and_is_then_stale(sv, monkeypatch):
    p = plan(sv)
    edit = lambda: plans.update_plan(sv.frank, p.pk, 1, {"title": "Renamed"})  # noqa: E731
    r1, r2 = race(monkeypatch, scheduler, "event", tick, edit)
    assert (code(r1), code(r2)) == ("ok", "stale")
    assert orders(p)[0].title == "Monthly check"


def test_a_tick_waits_for_an_edit_and_uses_it(sv, monkeypatch):
    p = plan(sv)
    edit = lambda: plans.update_plan(sv.frank, p.pk, 1, {"title": "Renamed"})  # noqa: E731
    r1, r2 = race(monkeypatch, plans, "event", edit, tick)
    assert (code(r1), r2["value"]["orders_created"]) == ("ok", 1)
    assert orders(p)[0].title == "Renamed"


def test_a_tick_waits_for_a_pause(sv, monkeypatch):
    p = plan(sv)
    pause = lambda: plans.set_state(sv.frank, p.pk, 1, "paused", "Closed")  # noqa: E731
    r1, r2 = race(monkeypatch, plans, "event", pause, tick)
    assert (code(r1), r2["value"]["orders_created"]) == ("ok", 0)
    assert orders(p) == []


def test_a_role_change_waits_for_a_tick_then_releases_the_order(sv, monkeypatch):
    p = plan(sv)
    leave = lambda: members.change_role(sv.owner, sv.project, sv.tess.pk, "worker")  # noqa: E731
    r1, r2 = race(monkeypatch, scheduler, "event", tick, leave)
    assert (r1["value"]["orders_created"], code(r2)) == (1, "ok")
    (w,) = orders(p)
    p.refresh_from_db()
    assert w.assignee is None and p.default_assignee is None


def test_a_tick_waits_for_a_role_change_and_creates_an_unassigned_order(sv, monkeypatch):
    p = plan(sv)
    leave = lambda: members.change_role(sv.owner, sv.project, sv.tess.pk, "worker")  # noqa: E731
    r1, r2 = race(monkeypatch, plans, "event", leave, tick)
    assert (code(r1), r2["value"]["orders_created"]) == ("ok", 1)
    assert orders(p)[0].assignee is None


def test_a_review_and_a_tick_on_the_same_plan(sv, monkeypatch):
    p = plan(sv, first_due=today() - timedelta(days=0))
    scheduler.tick(today())
    (w,) = orders(p)
    w, _ = sv.submitted(w)
    MaintenancePlan.objects.filter(pk=p.pk).update(next_due=today() + timedelta(days=3))  # due again (test only)
    approve = lambda: sv.review(w, sv.frank)  # noqa: E731
    r1, r2 = race(monkeypatch, services, "event", approve, tick)
    assert code(r1) == "ok" and r2["value"]["failures"] == []
    assert r1["value"][0].status == "completed"


def test_a_completion_reset_waits_for_a_tick(sv, monkeypatch):
    p = plan(sv, basis="completion")
    reset = lambda: plans.reschedule(sv.frank, p.pk, 1, "Other week", first_due=F + timedelta(days=7))  # noqa: E731
    r1, r2 = race(monkeypatch, scheduler, "event", tick, reset)
    assert (r1["value"]["orders_created"], code(r2)) == (1, "stale")
    p.refresh_from_db()
    assert p.next_due is None and len(orders(p)) == 1


def test_a_cancellation_and_a_tick(sv, monkeypatch):
    """Calendar: the cancelled date counts as handled and the next one is created; no deadlock between the two."""
    p = plan(sv)
    tick()
    (w,) = orders(p)
    cancel = lambda: services.change_status(sv.fiona, w.pk, w.row_version, "cancelled", "Closed")  # noqa: E731
    later = lambda: scheduler.tick(F + timedelta(days=25))  # noqa: E731
    r1, r2 = race(monkeypatch, services, "event", cancel, later)
    assert code(r1) == "ok" and (r2["value"]["orders_created"], r2["value"]["failures"]) == (1, [])
    assert [x.status for x in orders(p)] == ["cancelled", "open"]


def test_a_retirement_waits_for_a_tick_and_finds_the_new_order(sv, monkeypatch):
    east = sv.register(WALL_EAST, "E-1", "East wall")
    plan(sv, east)
    retire = lambda: services.retire_asset(sv.frank, east.pk, 1, "Gone")  # noqa: E731
    r1, r2 = race(monkeypatch, scheduler, "event", tick, retire)
    assert (r1["value"]["orders_created"], code(r2)) == (1, "open_work_orders")


def test_a_tick_waits_for_a_retirement_and_creates_nothing(sv, monkeypatch):
    east = sv.register(WALL_EAST, "E-1", "East wall")
    p = plan(sv, east)
    retire = lambda: services.retire_asset(sv.frank, east.pk, 1, "Gone")  # noqa: E731
    r1, r2 = race(monkeypatch, plans, "event", retire, tick)
    assert (code(r1), r2["value"]["orders_created"]) == ("ok", 0)
    p.refresh_from_db()
    assert p.state == "retired" and orders(p) == []


def test_a_failure_between_writes_is_rolled_back_and_recovered(sv, monkeypatch):
    p, other = plan(sv), plan(sv, title="Other")
    real = scheduler.event

    def fail_after_the_order(subject, *args, **kw):
        if isinstance(subject, MaintenancePlan) and subject.pk == p.pk:
            raise RuntimeError("connection lost")
        return real(subject, *args, **kw)

    monkeypatch.setattr(scheduler, "event", fail_after_the_order)
    r = tick()
    assert r["failures"] == [{"plan": str(p.pk), "error": "RuntimeError"}] and r["orders_created"] == 1
    assert orders(p) == [] and len(orders(other)) == 1  # the order of the failed plan was rolled back
    monkeypatch.setattr(scheduler, "event", real)
    assert tick()["orders_created"] == 1 and len(orders(p)) == 1


def test_a_location_confirmation_waits_for_an_ingestion(sv, monkeypatch):
    east = sv.register(WALL_EAST, "E-1", "East wall")
    ingest(upload(sv.model, sv.owner, revised_demo(sv.tmp)).pk)
    v3 = ingest(upload(sv.model, sv.owner, demo_bytes() + b"\n").pk)
    v4 = upload(sv.model, sv.owner, demo_bytes() + b"\n\n")
    confirm = lambda: services.confirm_location(sv.fiona, east.pk, 1, v3.pk, "Checked")  # noqa: E731
    r1, r2 = race(monkeypatch, ingest_module, "duplicated_global_ids", lambda: ingest(v4.pk), confirm)
    assert (code(r1), code(r2)) == ("ok", "not_current_version")

"""Maintenance plans and the scheduler (v0.6.0 CP2, ADR-006). Ticks are given their day; plan writes use the real
today, so every plan here starts in the future and the ticks move forward from it."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction

from projects import members
from service import plans, read, recurrence, scheduler, services
from service.models import MaintenancePlan, SchedulerState, ServiceEvent, WorkOrder
from service.services import ServiceError

from .ifc_edits import COLUMN
from .service_helpers import CHECKLIST, today

pytestmark = pytest.mark.django_db
F = today() + timedelta(days=20)  # the first date of most plans here


def refused(code, fn, /, *args, **kw) -> ServiceError:
    with pytest.raises(ServiceError) as e:
        fn(*args, **kw)
    assert e.value.code == code, (e.value.code, e.value.detail)
    return e.value


def plan(sv, asset=None, *, user=None, **kw) -> MaintenancePlan:
    fields = {"kind": "inspection", "title": "Monthly check", "basis": "calendar", "interval_unit": "month",
              "interval_count": 1, "first_due": F, "default_assignee_id": sv.tess.pk} | kw  # fmt: skip
    return plans.create_plan(user or sv.fiona, (asset or sv.asset).pk, **fields)[0]


def month(n: int, first: date = F) -> date:
    return recurrence.add_months(first, n)


def orders(p) -> list[WorkOrder]:
    return list(WorkOrder.objects.filter(plan=p).order_by("occurrence_date"))


def kinds(p) -> list[str]:
    return list(p.events.order_by("id").values_list("kind", flat=True))


def tick(day):
    r = scheduler.tick(day)
    assert r["failures"] == [], r
    return r


# --- creating and editing plans ------------------------------------------------------------------------------------


def test_a_new_plan_waits_for_its_first_date(sv):
    p = plan(sv)
    assert (p.number, p.state, p.next_index, p.next_due) == (1, "enabled", 0, F)
    assert kinds(p) == ["created"]
    assert tick(F - timedelta(days=15))["orders_created"] == 0
    assert orders(p) == []


def test_the_order_is_created_lead_days_before_its_date_with_a_copy_of_the_plan(sv):
    p = plan(sv, checklist=CHECKLIST, instructions="Look at the joints.", priority="high")
    r = tick(F - timedelta(days=14))
    assert (r["evaluated"], r["orders_created"], r["skipped_occurrences"]) == (1, 1, 0)
    (w,) = orders(p)
    assert (w.occurrence_date, w.due_date, w.assignee, w.kind, w.title) == (F, F, sv.tess, "inspection", p.title)
    assert (w.instructions, w.priority, w.review_required) == ("Look at the joints.", "high", True)
    assert [i["text"] for i in w.checklist] == [i["text"] for i in CHECKLIST]
    # the scheduler is named as an operation, never as a person
    created = w.events.get()
    assert (created.actor, created.actor_name, created.operation) == (None, "", "service_tick")
    assert created.changes["plan"][1] == 1 and created.changes["occurrence"][1] == F.isoformat()
    generated = p.events.get(kind="generated")
    assert generated.operation == "service_tick" and generated.changes["work_order"] == [None, w.number]
    # later plan edits do not change the order
    plans.update_plan(sv.fiona, p.pk, p.row_version + 1, {"title": "Renamed", "checklist": []})
    w.refresh_from_db()
    assert w.title == "Monthly check" and len(w.checklist) == 2


def test_ticks_are_idempotent(sv):
    p = plan(sv)
    day = F - timedelta(days=3)
    assert tick(day)["orders_created"] == 1
    assert tick(day)["orders_created"] == 0
    assert tick(day + timedelta(days=1))["orders_created"] == 0
    p.refresh_from_db()
    assert (p.next_index, p.next_due) == (1, month(1))


def test_the_calendar_follows_the_first_date_not_the_orders(sv):
    first = next(date(y, 1, 31) for y in range(F.year + 1, F.year + 9) if y % 4)  # February has 28 days
    p = plan(sv, first_due=first, lead_days=0)
    for day in (first, date(first.year, 2, 28), date(first.year, 3, 31), date(first.year, 4, 30)):
        tick(day)
    assert [w.occurrence_date for w in orders(p)] == [first, date(first.year, 2, 28), date(first.year, 3, 31),
                                                      date(first.year, 4, 30)]  # fmt: skip
    # a due date moved by hand and early or late completion do not move the next dates
    w = orders(p)[-1]
    services.update_order(sv.fiona, w.pk, w.row_version, {"due_date": date(first.year, 5, 20)})
    tick(date(first.year, 5, 31))
    assert orders(p)[-1].occurrence_date == date(first.year, 5, 31)


def test_leap_day_plans_keep_their_day(sv):
    first = next(date(y, 2, 29) for y in range(today().year + 1, today().year + 9) if recurrence.add_months(
        date(y, 1, 29), 1).day == 29)  # fmt: skip
    p = plan(sv, first_due=first, interval_unit="year", lead_days=0)
    for n in range(5):
        tick(recurrence.occurrence(first, "year", 1, n))
    dates = [w.occurrence_date for w in orders(p)]
    assert dates[1] == date(first.year + 1, 2, 28) and dates[4] == first.replace(year=first.year + 4)


def test_missed_dates_are_skipped_visibly_and_only_the_latest_gets_an_order(sv):
    p = plan(sv)
    r = tick(month(3) + timedelta(days=2))
    assert (r["orders_created"], r["skipped_occurrences"]) == (1, 3)
    assert [w.occurrence_date for w in orders(p)] == [month(3)]
    p.refresh_from_db()
    assert (p.missed_total, p.next_due) == (3, month(4))
    skipped = p.events.get(kind="skipped")
    assert skipped.operation == "service_tick"
    assert skipped.changes["skipped"][1] == {"count": 3, "dates": [F.isoformat(), month(1).isoformat(),
                                                                   month(2).isoformat()], "more": 0}  # fmt: skip
    assert "skipped" in read.plan_items(MaintenancePlan.objects.filter(pk=p.pk))[0]["flags"]


def test_a_plan_that_starts_in_the_past_counts_the_earlier_dates_as_missed(sv):
    first = today() - timedelta(days=95)
    shown = plans.preview("calendar", "month", 1, 14, first, backdate=True)
    n = recurrence.index_on_or_before(first, "month", 1, today())
    assert shown["skipped"]["count"] == n and shown["dates"][0] == {
        "due": recurrence.occurrence(first, "month", 1, n).isoformat(), "created_on": today().isoformat(),
        "past": recurrence.occurrence(first, "month", 1, n) < today()}  # fmt: skip
    p = plan(sv, first_due=first)
    r = tick(today())
    assert r["skipped_occurrences"] == n and orders(p)[0].occurrence_date == recurrence.occurrence(
        first, "month", 1, n)  # fmt: skip
    refused("date_in_past", plans.reschedule, sv.fiona, p.pk, p.row_version + 1, "x", first_due=today() - timedelta(
        days=1))  # fmt: skip


def test_a_missed_date_and_the_upcoming_one_both_get_orders(sv):
    p = plan(sv)
    r = tick(month(1) + timedelta(days=25))  # month(1) has passed, month(2) is within 14 days
    assert (r["orders_created"], r["skipped_occurrences"]) == (2, 1)
    assert [w.occurrence_date for w in orders(p)] == [month(1), month(2)]


def test_catch_up_is_bounded(sv):
    p = plan(sv, interval_unit="day", interval_count=1, lead_days=0)
    r = tick(F + timedelta(days=3650))
    assert (r["orders_created"], r["skipped_occurrences"]) == (1, 3650)
    skipped = p.events.get(kind="skipped").changes["skipped"][1]
    assert (skipped["count"], len(skipped["dates"]), skipped["more"]) == (3650, 24, 3626)


def test_an_older_open_order_is_left_alone(sv):
    p = plan(sv)
    tick(F)
    tick(month(1))
    assert [(w.occurrence_date, w.status) for w in orders(p)] == [(F, "open"), (month(1), "open")]


def test_a_cancelled_calendar_order_counts_as_handled(sv):
    p = plan(sv)
    tick(F)
    (w,) = orders(p)
    services.change_status(sv.fiona, w.pk, w.row_version, "cancelled", "Closed that week")
    p.refresh_from_db()
    assert not p.needs_reset and p.next_due == month(1)
    tick(F + timedelta(days=1))
    assert len(orders(p)) == 1


def test_a_paused_plan_creates_nothing_and_resumes_from_the_next_date(sv, monkeypatch):
    p = plan(sv)
    p = plans.set_state(sv.fiona, p.pk, p.row_version, "paused", "Building closed")
    assert tick(month(2))["evaluated"] == 0
    monkeypatch.setattr(plans, "today", lambda: month(2) + timedelta(days=1))
    p = plans.set_state(sv.fiona, p.pk, p.row_version, "enabled", "Open again")
    assert (p.next_due, p.missed_total) == (month(3), 3)
    assert kinds(p)[-2:] == ["plan_state", "skipped"]
    tick(month(2) + timedelta(days=1))
    assert orders(p) == []
    tick(month(3))
    assert [w.occurrence_date for w in orders(p)] == [month(3)]


def test_pausing_and_retiring_need_a_reason_and_retired_plans_are_frozen(sv):
    p = plan(sv)
    refused("comment_required", plans.set_state, sv.fiona, p.pk, 1, "paused", "")
    p = plans.set_state(sv.fiona, p.pk, 1, "retired", "Not needed")
    refused("plan_retired", plans.update_plan, sv.fiona, p.pk, p.row_version, {"title": "x"})
    refused("plan_retired", plans.set_state, sv.fiona, p.pk, p.row_version, "enabled", "x")
    with pytest.raises(IntegrityError), transaction.atomic():
        MaintenancePlan.objects.filter(pk=p.pk).update(title="Changed behind the service")


def test_plan_checks(sv):
    refused("invalid_lead_time", plan, sv, interval_unit="week", lead_days=7)
    refused("invalid_lead_time", plan, sv, lead_days=91)
    refused("date_in_past", plan, sv, first_due=today() - timedelta(days=366))
    refused("invalid_interval", plan, sv, interval_count=121)
    refused("review_mandatory", plan, sv, review_required=False)
    refused("assignee_not_technician", plan, sv, default_assignee_id=sv.frank.pk)
    p = plan(sv, kind="preventive", review_required=False)
    refused("stale", plans.update_plan, sv.fiona, p.pk, 7, {"title": "x"})
    refused("invalid_lead_time", plans.update_plan, sv.fiona, p.pk, 1, {"lead_days": 31})
    # a technician manages no plans
    with pytest.raises(Exception) as e:
        plan(sv, user=sv.tess)
    assert type(e.value).__name__ == "PermissionDenied"


def test_rescheduling_needs_a_reason_and_a_date_after_the_last_order(sv):
    p = plan(sv)
    tick(F)
    p.refresh_from_db()
    refused("comment_required", plans.reschedule, sv.fiona, p.pk, p.row_version, "", first_due=month(2))
    refused("occurrence_exists", plans.reschedule, sv.fiona, p.pk, p.row_version, "x", first_due=F)
    p, shown = plans.reschedule(sv.fiona, p.pk, p.row_version, "Quarterly from now on", first_due=month(2),
                                interval_unit="month", interval_count=3)  # fmt: skip
    assert (p.first_due, p.next_index, p.next_due, p.interval_count) == (month(2), 0, month(2), 3)
    assert [d["due"] for d in shown["dates"]][:2] == [month(2).isoformat(), month(5).isoformat()]
    assert p.events.order_by("id").last().kind == "schedule"


# --- completion-based plans ----------------------------------------------------------------------------------------


def completion(sv, **kw):
    return plan(sv, basis="completion", first_due=today() + timedelta(days=5), **kw)


def test_a_completion_based_plan_moves_only_when_the_work_is_accepted(sv):
    p = completion(sv)
    tick(today())
    (w,) = orders(p)
    p.refresh_from_db()
    assert p.next_due is None
    assert tick(today() + timedelta(days=60))["orders_created"] == 0  # at most one outstanding order
    w, _ = sv.submitted(w)
    w, _ = sv.review(w, decision="rejected", note="Photos missing")
    p.refresh_from_db()
    assert p.next_due is None and kinds(p) == ["created", "generated"]  # submitted and rejected: nothing moves
    assert (w.status, w.assignee) == ("in_progress", sv.tess)
    w, _ = sv.submit(w)
    w, _ = sv.review(w)
    p.refresh_from_db()
    assert p.next_due == recurrence.add_months(today(), 1) and kinds(p)[-1] == "advanced"


def test_accepted_work_without_review_moves_the_plan_at_once(sv):
    p = completion(sv, kind="preventive", review_required=False)
    tick(today())
    w, _ = sv.submitted(orders(p)[0], performed_on=today() - timedelta(days=2))
    assert w.status == "completed"
    p.refresh_from_db()
    assert p.next_due == recurrence.add_months(today() - timedelta(days=2), 1)  # from the work, not the plan's date


def test_a_cancelled_completion_order_needs_a_reset(sv):
    p = completion(sv)
    tick(today())
    (w,) = orders(p)
    services.change_status(sv.fiona, w.pk, w.row_version, "cancelled", "Wrong equipment")
    p.refresh_from_db()
    assert (p.needs_reset, p.next_due) == (True, None) and kinds(p)[-1] == "reset_needed"
    assert "reset_needed" in read.due_list(sv.project)["results"][0]["flags"]
    assert tick(today() + timedelta(days=90))["orders_created"] == 0
    refused("comment_required", plans.reschedule, sv.fiona, p.pk, p.row_version, "", first_due=today())
    p, _ = plans.reschedule(sv.fiona, p.pk, p.row_version, "Next round", first_due=today() + timedelta(days=7))
    assert not p.needs_reset
    assert tick(today())["orders_created"] == 1


def test_a_completion_plan_with_an_order_cannot_be_rescheduled(sv):
    p = completion(sv)
    tick(today())
    p.refresh_from_db()
    refused("order_outstanding", plans.reschedule, sv.fiona, p.pk, p.row_version, "x", first_due=today() + timedelta(
        days=40))  # fmt: skip


def test_self_review_is_refused_for_plan_orders_entered_on_behalf(sv):
    """CP1 guard, again for plan orders: neither the person who entered the work nor the one who did it reviews it."""
    p = completion(sv)
    tick(today())
    (w,) = orders(p)
    w = services.change_status(sv.fiona, w.pk, w.row_version, "in_progress", on_behalf_of=sv.tess.pk)
    w, _ = sv.submit(w, sv.fiona, on_behalf_of=sv.tess.pk)
    refused("self_review", sv.review, w)
    members.change_role(sv.owner, sv.project, sv.tess.pk, "facility_manager")
    refused("self_review", sv.review, w, sv.tess)
    p.refresh_from_db()
    assert p.next_due is None
    sv.review(w, sv.frank)
    p.refresh_from_db()
    assert p.next_due is not None


# --- assets and people ---------------------------------------------------------------------------------------------


def test_retiring_or_replacing_an_asset_retires_its_plans_without_moving_them(sv):
    p = plan(sv)
    paused = plans.set_state(sv.fiona, plan(sv, title="Second").pk, 1, "paused", "Later")
    new = services.replace_asset(sv.fiona, sv.asset.pk, sv.asset.row_version, "Exchanged", code="W-1B", name="New")
    for x in (p, paused):
        x.refresh_from_db()
        assert x.state == "retired" and x.asset == sv.asset
    assert not MaintenancePlan.objects.filter(asset=new).exists()
    assert tick(month(3))["evaluated"] == 0
    other = sv.register(COLUMN, "C-1")
    plan(sv, other)
    with pytest.raises(IntegrityError), transaction.atomic():  # the database refuses a retired asset with a live plan
        other.status, other.retired_at = "retired", other.updated_at
        other.save()
        with connection.cursor() as c:
            c.execute("SET CONSTRAINTS ALL IMMEDIATE")  # the check is deferred to the commit


def test_a_technician_who_leaves_is_no_longer_the_default(sv):
    p = plan(sv)
    members.change_role(sv.owner, sv.project, sv.tess.pk, "worker")
    p.refresh_from_db()
    assert p.default_assignee is None and p.events.order_by("id").last().changes["default_assignee"][1] is None
    tick(F)
    assert orders(p)[0].assignee is None


def test_an_unavailable_default_gives_an_unassigned_order_with_a_warning(sv):
    p = plan(sv)
    with connection.cursor() as c:  # as if the role changed without the service being told
        c.execute("UPDATE project_membership SET role = 'worker' WHERE user_id = %s", [sv.tess.pk])
    tick(F)
    (w,) = orders(p)
    assert w.assignee is None
    assert p.events.get(kind="generated").changes["default_assignee_unavailable"][1] is None
    assert "unassigned_or_blocked" in read.due_list(sv.project)["results"][0]["flags"]


def test_out_of_service_does_not_pause_a_plan(sv):
    services.update_asset(sv.fiona, sv.asset.pk, 1, {"status": "out_of_service"})
    p = plan(sv)
    tick(F)
    assert len(orders(p)) == 1


# --- the scheduler -------------------------------------------------------------------------------------------------


def test_one_failing_plan_does_not_stop_the_others(sv, monkeypatch):
    bad, good = plan(sv), plan(sv, sv.register(COLUMN, "C-1"))
    real = scheduler._order

    def fail(p, asset, occurrence):
        if p.pk == bad.pk:
            real(p, asset, occurrence)  # written, then rolled back
            raise RuntimeError("disk full")
        return real(p, asset, occurrence)

    monkeypatch.setattr(scheduler, "_order", fail)
    r = scheduler.tick(F)
    assert r["failures"] == [{"plan": str(bad.pk), "error": "RuntimeError"}] and r["orders_created"] == 1
    assert orders(bad) == [] and len(orders(good)) == 1
    bad.refresh_from_db()
    assert bad.next_index == 0 and kinds(bad) == ["created"]
    monkeypatch.setattr(scheduler, "_order", real)
    assert tick(F)["orders_created"] == 1  # recovered at the next tick
    assert len(orders(bad)) == 1


def test_a_dry_run_changes_nothing(sv):
    p = plan(sv)
    r = scheduler.tick(F, dry_run=True)
    assert (r["dry_run"], r["orders_created"]) == (True, 1)
    assert orders(p) == [] and not SchedulerState.objects.exists()
    p.refresh_from_db()
    assert p.next_index == 0


def test_the_state_of_the_last_tick_is_kept(sv):
    plan(sv)
    tick(F)
    s = SchedulerState.objects.get()
    assert (s.reference_date, s.source, s.result["orders_created"]) == (F, "command", 1)
    health = read.scheduler_health()
    assert health["late"] is False and health["orders_created"] == 1


def test_batches_cover_every_due_plan(sv):
    for n in range(5):
        plan(sv, title=f"Plan {n}")
    r = scheduler.tick(F, batch=2)
    assert (r["evaluated"], r["orders_created"]) == (5, 5)


def test_the_command(sv, settings, capsys):
    p = plan(sv)
    call_command("service_tick", "--dry-run", "--date", F.isoformat())
    out = capsys.readouterr().out
    assert "dry run" in out and "orders created: 1" in out
    call_command("service_tick", "--json", "--date", F.isoformat())
    assert '"orders_created": 1' in capsys.readouterr().out
    assert len(orders(p)) == 1
    with pytest.raises(CommandError):
        call_command("service_tick", "--date", "31.12.2027")


def test_the_command_refuses_a_date_on_a_live_database(monkeypatch, settings):
    from service.management.commands import service_tick

    monkeypatch.delenv("BIM_ENV", raising=False)
    monkeypatch.setitem(settings.DATABASES["default"], "NAME", "bim_platform")
    assert not service_tick.isolated_database()
    with pytest.raises(CommandError, match="isolated"):
        call_command("service_tick", "--date", "2030-01-01")


def test_the_worker_ticks_at_start_and_then_on_its_interval(sv, monkeypatch):
    calls, now = [], [0.0]
    monkeypatch.setattr(scheduler, "tick", lambda **kw: calls.append(kw) or {})
    periodic = scheduler.Periodic(seconds=900, clock=lambda: now[0])
    periodic()
    now[0] = 899
    periodic()
    now[0] = 900
    periodic()
    assert calls == [{"source": "worker"}, {"source": "worker"}]

    def broken(**kw):
        raise RuntimeError("database gone")

    monkeypatch.setattr(scheduler, "tick", broken)
    now[0] = 2000
    assert periodic() is None  # logged; the worker goes on


def test_the_worker_loop_calls_the_scheduler_between_jobs(monkeypatch):
    from bim import worker

    calls = []
    monkeypatch.setattr(worker, "requeue_stale", lambda: None)
    monkeypatch.setattr(worker, "claim", lambda: None)
    worker.work(once=True, periodic=lambda: calls.append(1))
    assert calls == [1]


# --- history -------------------------------------------------------------------------------------------------------


def test_plan_history_is_append_only_and_plans_are_never_deleted(sv):
    p = plan(sv)
    tick(F)
    e = p.events.get(kind="generated")
    with pytest.raises(IntegrityError), transaction.atomic():
        ServiceEvent.objects.filter(pk=e.pk).update(comment="changed")
    with pytest.raises(IntegrityError), transaction.atomic():
        MaintenancePlan.objects.filter(pk=p.pk).delete()
        with connection.cursor() as c:
            c.execute("SET CONSTRAINTS ALL IMMEDIATE")
    with pytest.raises(IntegrityError), transaction.atomic():
        WorkOrder.objects.filter(plan=p).update(occurrence_date=month(1))


def test_an_order_needs_both_plan_and_date_and_one_order_per_date(sv):
    p = plan(sv)
    tick(F)
    with pytest.raises(IntegrityError), transaction.atomic():
        services._create_order(None, sv.project, sv.asset, kind="inspection", title="Copy", plan=p,
                               occurrence_date=F, operation="test")  # fmt: skip
    with pytest.raises(IntegrityError), transaction.atomic():
        WorkOrder.objects.create(project=sv.project, asset=sv.asset, number=99, kind="inspection", title="x",
                                 plan=p)  # fmt: skip
    p.refresh_from_db()
    paused = plans.set_state(sv.fiona, p.pk, p.row_version, "paused", "x")
    with pytest.raises(IntegrityError), transaction.atomic():
        services._create_order(None, sv.project, sv.asset, kind="inspection", title="Paused", plan=paused,
                               occurrence_date=month(1), operation="test")  # fmt: skip

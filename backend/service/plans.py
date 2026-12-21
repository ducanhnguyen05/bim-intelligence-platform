"""Maintenance plans (v0.6.0 CP2, ADR-006): create, edit, pause, resume, retire, reschedule, and how accepted or
cancelled work moves a plan. Orders are created by scheduler.py; dates come from recurrence.py.

Rules that are not obvious from the code:
- A new plan may start up to a year back, to continue a regime that already exists. Dates before today then count as
  missed, as they would after a scheduler outage: the latest gets an order at the next tick, the earlier ones are
  recorded as skipped. The preview shows this before saving. A reschedule starts today or later. A calendar plan's
  date n is counted from its first date for ever; changing the interval or that date is a "reschedule", needs a
  reason, and never repeats a date that already has an order.
- The lead time is shorter than one interval: at most one date that has not yet come has an order.
- An edit changes future orders only. Every order already created keeps the text, checklist, review rule and
  technician it was created with.
- A completion-based plan moves on only when work is accepted (approved, or completed where no review is required),
  from the work's `performed_on`, in that transaction. Submitted, rejected and amended work does not move it. A
  cancelled order stops the plan until a manager chooses the next date.
- Pausing stops new orders; open orders stay. Resuming continues at the next date that is not in the past; the dates in
  between are recorded as skipped.
- Out of service does not pause a plan: only a person pauses or retires it.
"""

from __future__ import annotations

from datetime import date, timedelta

from django.db import transaction
from django.db.models import Max
from django.http import Http404
from django.utils import timezone

from projects import locks

from . import recurrence
from .models import MaintenancePlan, ServiceAsset, ServiceEvent, WorkOrder
from .services import (
    REVIEW_MANDATORY,
    ServiceError,
    _begin,
    _check_version,
    _refs,
    _save,
    checklist_definition,
    event,
    iso,
    person,
    technician,
)

P = MaintenancePlan.State
B = MaintenancePlan.Basis
W = WorkOrder.Status
Kind = ServiceEvent.Kind
MAX_BACKDATE_DAYS = 365  # how far back a new plan may start
MAX_SKIPPED_LISTED = 24  # dates listed in one "skipped" event; the count is always complete
EDITABLE = ("title", "instructions", "checklist", "priority", "review_required", "default_assignee", "lead_days")


def today() -> date:
    return timezone.localdate()  # UTC: the same "today" as tasks and work orders


def lock_plan(pk) -> MaintenancePlan:
    """Step 4c of projects/locks.py: after the asset (4b), before requests and orders."""
    return MaintenancePlan.objects.select_for_update(of=("self",)).select_related("asset").get(pk=pk)


def outstanding(plan: MaintenancePlan):
    return WorkOrder.objects.filter(plan=plan, status__in=WorkOrder.ACTIVE)


def skipped_changes(dates: list[date]) -> dict:
    listed = [iso(d) for d in dates[:MAX_SKIPPED_LISTED]]
    return {"skipped": [None, {"count": len(dates), "dates": listed, "more": max(0, len(dates) - len(listed))}]}


def _check_schedule(unit, count, lead_days, first: date, *, basis: str, backdate: bool = False) -> None:
    if unit not in recurrence.UNITS or type(count) is not int or not 1 <= count <= recurrence.MAX_COUNT:
        raise ServiceError(400, "invalid_interval", f"The interval is 1 to {recurrence.MAX_COUNT} days, weeks, months "
                           "or years.")  # fmt: skip
    if problem := recurrence.lead_problem(unit, count, lead_days):
        raise ServiceError(400, "invalid_lead_time", problem)
    what = "first due date" if basis == B.CALENDAR else "next due date"
    if backdate and first < today() - timedelta(days=MAX_BACKDATE_DAYS):
        raise ServiceError(400, "date_in_past", f"The {what} can be at most {MAX_BACKDATE_DAYS} days ago.")
    if not backdate and first < today():
        raise ServiceError(400, "date_in_past", f"The {what} must be today or later.")


def preview(basis: str, unit: str, count: int, lead_days: int, first: date, *, backdate: bool = False) -> dict:
    """What a plan with these settings would do: the next dates and when their orders are created, and the dates that
    would count as missed. The form shows this before saving; it is the same arithmetic as the scheduler's."""
    _check_schedule(unit, count, lead_days, first, basis=basis, backdate=backdate)
    t, skipped = today(), []
    if basis == B.CALENDAR:
        start = max(0, recurrence.index_on_or_before(first, unit, count, t))
        skipped = [recurrence.occurrence(first, unit, count, n) for n in range(start)]
        dates = [recurrence.occurrence(first, unit, count, start + n) for n in range(4)]
    else:
        dates = [first]
    return {
        "dates": [{"due": iso(d), "created_on": iso(max(d - timedelta(days=lead_days), t)), "past": d < t}
                  for d in dates],
        "skipped": skipped_changes(skipped)["skipped"][1],
    }  # fmt: skip


def create_plan(user, asset_id, *, kind, title, basis, interval_unit, interval_count, first_due, lead_days=14,
                instructions="", checklist=(), priority="normal", review_required=True, default_assignee_id=None,
                dry_run=False):  # fmt: skip
    """dry_run: validate and return the preview, write nothing."""
    with transaction.atomic():
        refs = _refs(ServiceAsset, asset_id)
        project, _ = _begin(user, refs["project_id"], "service.manage")
        asset = ServiceAsset.objects.select_for_update(of=("self",)).get(pk=asset_id)  # step 4b
        if asset.status == ServiceAsset.Status.RETIRED:
            raise ServiceError(409, "asset_retired", "This asset is retired. Plans are made for current equipment.")
        if not review_required and kind != MaintenancePlan.Kind.PREVENTIVE:
            raise ServiceError(400, "review_mandatory", REVIEW_MANDATORY)
        shown = preview(basis, interval_unit, interval_count, lead_days, first_due, backdate=True)
        assignee = technician(project, default_assignee_id)
        if dry_run:
            return None, shown
        locks.service_numbering(project.pk)
        last = MaintenancePlan.objects.filter(project=project).aggregate(n=Max("number"))["n"] or 0
        plan = MaintenancePlan.objects.create(
            project=project, asset=asset, number=last + 1, kind=kind, title=title, instructions=instructions,
            checklist=checklist_definition(checklist), priority=priority, review_required=review_required,
            default_assignee=assignee, basis=basis, interval_unit=interval_unit, interval_count=interval_count,
            first_due=first_due, lead_days=lead_days, next_due=first_due,
            next_index=0 if basis == B.CALENDAR else None, created_by=user,
        )  # fmt: skip
        event(plan, user, Kind.CREATED, {
            "title": [None, title], "kind": [None, kind], "basis": [None, basis],
            "interval": [None, f"{interval_count} {interval_unit}"], "first_due": [None, iso(first_due)],
            "lead_days": [None, lead_days], "review_required": [None, review_required],
            "default_assignee": [None, person(assignee)],
        })  # fmt: skip
    return plan, shown


def _plan(user, pk, capability="service.manage"):
    project, _ = _begin(user, _refs(MaintenancePlan, pk)["project_id"], capability)
    return project, lock_plan(pk)


def _check_open(plan: MaintenancePlan) -> None:
    if plan.state == P.RETIRED:
        raise ServiceError(409, "plan_retired", "This plan is retired. Create a new plan.", plan)


def update_plan(user, pk, row_version, fields: dict) -> MaintenancePlan:
    """Edit what future orders will contain. Orders already created keep what they were created with."""
    with transaction.atomic():
        project, plan = _plan(user, pk)
        _check_version(plan, row_version)
        _check_open(plan)
        fields = dict(fields)
        if "checklist" in fields:
            fields["checklist"] = checklist_definition(fields["checklist"])
        if "default_assignee_id" in fields:
            fields["default_assignee"] = technician(project, fields.pop("default_assignee_id"))
        review = fields.get("review_required", plan.review_required)
        if not review and plan.kind != MaintenancePlan.Kind.PREVENTIVE:
            raise ServiceError(400, "review_mandatory", REVIEW_MANDATORY)
        if "lead_days" in fields and (p := recurrence.lead_problem(plan.interval_unit, plan.interval_count,
                                                                  fields["lead_days"])):  # fmt: skip
            raise ServiceError(400, "invalid_lead_time", p)
        changes = {}
        for name in EDITABLE:
            if name in fields and fields[name] != getattr(plan, name):
                old, new = getattr(plan, name), fields[name]
                changes[name] = [person(old), person(new)] if name == "default_assignee" else [old, new]
                setattr(plan, name, new)
        if changes:
            _save(plan)
            event(plan, user, Kind.EDIT, changes)
    return plan


def _resume_point(plan: MaintenancePlan, day: date) -> tuple[list[date], dict]:
    """Moves a plan that was paused to the next date that is not in the past. Returns the dates passed over."""
    if plan.basis == B.CALENDAR:
        unit, count, first = plan.interval_unit, plan.interval_count, plan.first_due
        n = max(plan.next_index, recurrence.first_index_on_or_after(first, unit, count, day))
        passed = [recurrence.occurrence(first, unit, count, i) for i in range(plan.next_index, n)]
        old = (plan.next_index, plan.next_due)
        plan.next_index, plan.next_due = n, recurrence.occurrence(first, unit, count, n)
        return passed, {"next_due": [iso(old[1]), iso(plan.next_due)]} if passed else {}
    if plan.next_due is None or plan.next_due >= day:
        return [], {}
    passed, due = [], plan.next_due
    while due < day:  # bounded by the time paused; completion-based plans keep their rhythm from the last date
        passed.append(due)
        due = recurrence.shift(due, plan.interval_unit, plan.interval_count)
    old, plan.next_due = plan.next_due, due
    return passed, {"next_due": [iso(old), iso(due)]}


def set_state(user, pk, row_version, state: str, reason: str = "") -> MaintenancePlan:
    """Pause, resume or retire. Open orders of the plan are not touched."""
    with transaction.atomic():
        _, plan = _plan(user, pk)
        _check_version(plan, row_version)
        _check_open(plan)
        if state == plan.state:
            raise ServiceError(409, "invalid_transition", f"This plan is already {plan.state}.", plan)
        if state in (P.PAUSED, P.RETIRED) and not reason:
            raise ServiceError(400, "comment_required", "Say why the plan is paused or retired.")
        old, now = plan.state, timezone.now()
        changes = {"state": [old, state]}
        passed = []
        if state == P.ENABLED:
            passed, moved = _resume_point(plan, today())
            changes |= moved
            plan.missed_total += len(passed)
        plan.state = state
        plan.paused_at = now if state == P.PAUSED else None
        plan.retired_at = now if state == P.RETIRED else None
        _save(plan)
        event(plan, user, Kind.PLAN_STATE, changes, reason)
        if passed:
            event(plan, user, Kind.SKIPPED, skipped_changes(passed), "Dates passed while the plan was paused.")
    return plan


def reschedule(user, pk, row_version, reason: str, *, first_due: date, interval_unit=None, interval_count=None,
               dry_run=False):  # fmt: skip
    """Calendar plans: a new first date and interval; the series starts again from it. Completion-based plans: the
    next due date (also after a cancellation) and the interval. Never on or before a date that already has an order,
    and never while a completion-based plan has an order outstanding."""
    with transaction.atomic():
        _, plan = _plan(user, pk)
        _check_version(plan, row_version)
        _check_open(plan)
        unit = interval_unit or plan.interval_unit
        count = interval_count or plan.interval_count
        shown = preview(plan.basis, unit, count, plan.lead_days, first_due)
        if not reason:
            raise ServiceError(400, "comment_required", "Say why the dates change.")
        latest = plan.orders.aggregate(d=Max("occurrence_date"))["d"]
        if latest is not None and first_due <= latest:
            raise ServiceError(409, "occurrence_exists", f"This plan already has an order for {latest:%Y-%m-%d}. "
                               "Choose a later date.", plan)  # fmt: skip
        if plan.basis == B.COMPLETION and outstanding(plan).exists():
            raise ServiceError(409, "order_outstanding", "This plan has an order that is not finished. The next "
                               "date follows from it when the work is accepted, or choose one after cancelling it.",
                               plan)  # fmt: skip
        if dry_run:
            return plan, shown
        changes = {"next_due": [iso(plan.next_due), iso(first_due)]}
        if (unit, count) != (plan.interval_unit, plan.interval_count):
            changes["interval"] = [f"{plan.interval_count} {plan.interval_unit}", f"{count} {unit}"]
        if plan.needs_reset:
            changes["needs_reset"] = [True, False]
        plan.interval_unit, plan.interval_count, plan.needs_reset, plan.next_due = unit, count, False, first_due
        if plan.basis == B.CALENDAR:
            changes["first_due"] = [iso(plan.first_due), iso(first_due)]
            plan.first_due, plan.next_index = first_due, 0
        _save(plan)
        event(plan, user, Kind.SCHEDULE, changes, reason)
    return plan, shown


# --- what accepted and cancelled work does to a plan (called by services.py, inside its transaction) --------------


def work_accepted(actor, order: WorkOrder, performed_on: date) -> None:
    """A completion-based plan's next date: the work's date + one interval, but after the date this order was for
    (work done more than one interval early still moves the plan forward) and on a date without an order."""
    if order.plan_id is None:
        return
    plan = lock_plan(order.plan_id)
    if plan.basis != B.COMPLETION or plan.state == P.RETIRED:
        return
    step = (plan.interval_unit, plan.interval_count)
    due = recurrence.shift(performed_on, *step)
    if due <= order.occurrence_date:
        due = recurrence.shift(order.occurrence_date, *step)
    taken = set(plan.orders.filter(occurrence_date__gte=due).values_list("occurrence_date", flat=True))
    while due in taken:
        due = recurrence.shift(due, *step)
    old, plan.next_due = plan.next_due, due
    _save(plan)
    event(plan, actor, Kind.ADVANCED, {"next_due": [iso(old), iso(due)], "work_order": [None, order.number],
                                       "performed_on": [None, iso(performed_on)]})  # fmt: skip


def order_cancelled(actor, order: WorkOrder, reason: str) -> None:
    """Fixed calendar: the date counts as handled. Completion-based: a person chooses the next date."""
    if order.plan_id is None:
        return
    plan = lock_plan(order.plan_id)
    if plan.basis != B.COMPLETION or plan.state == P.RETIRED or outstanding(plan).exclude(pk=order.pk).exists():
        return
    plan.next_due, plan.needs_reset = None, True
    _save(plan)
    event(plan, actor, Kind.RESET_NEEDED, {"needs_reset": [False, True], "work_order": [None, order.number]}, reason)


def retire_with_asset(actor, asset: ServiceAsset, reason: str) -> int:
    """The asset was retired or replaced: its plans stop, with their history. Nothing moves to the new asset."""
    n = 0
    for plan in MaintenancePlan.objects.select_for_update().filter(asset=asset).exclude(state=P.RETIRED).order_by("pk"):
        old = plan.state
        plan.state, plan.paused_at, plan.retired_at = P.RETIRED, None, timezone.now()
        _save(plan)
        event(plan, actor, Kind.PLAN_STATE, {"state": [old, P.RETIRED.value]}, reason or "The asset was retired.")
        n += 1
    return n


def release_default_assignee(actor, project, member, reason: str) -> int:
    """A technician left the role: plans no longer name them. Nobody else is chosen in their place."""
    n = 0
    for plan in (
        MaintenancePlan.objects.select_for_update()
        .filter(project=project, default_assignee=member)
        .exclude(state=P.RETIRED)
        .order_by("pk")
    ):
        plan.default_assignee = None
        _save(plan)
        event(plan, actor, Kind.EDIT, {"default_assignee": [person(member), None]}, reason)
        n += 1
    return n


def visible_plan(user, pk) -> MaintenancePlan:
    from projects import access

    plan = MaintenancePlan.objects.select_related("project", "asset").filter(pk=pk).first()
    if plan is None or not access.visible_projects(user).filter(pk=plan.project_id).exists():
        raise Http404
    access.require(user, plan.project, "service.manage")
    return plan

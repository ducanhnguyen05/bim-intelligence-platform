"""The maintenance scheduler (v0.6.0 CP2, ADR-006): creates the work orders that enabled plans are due for.

`tick()` is the only entry point. The ingestion worker calls it at start and every SERVICE_TICK_SECONDS between jobs;
`manage.py service_tick` calls the same function by hand. Nothing else creates orders from plans, and no page load
does: a tick only acts on plans that a person created and enabled.

Per plan, in one transaction, with the locks of projects/locks.py in order: membership (1, shared), asset (4b, FOR
SHARE: an order's foreign key would otherwise wait for a retirement that waits for this plan), plan (4c, FOR UPDATE),
numbering (4f). The plan's state is read again under its lock, so two workers, a manual tick, an edit, a pause, a
review or a retirement running at the same time see each other's result; unique (plan, occurrence_date) is the
backstop. Plans are picked without SKIP LOCKED: the membership and asset locks must come before the plan's, and a plan
that another tick holds is simply found handled once its lock is free.

Calendar plans (dates from recurrence.py, never from the previous order):
- a date is due for an order when `date - lead_days <= today`;
- of the due dates that are today or earlier, only the latest gets an order; the earlier ones are recorded as skipped
  (count and dates, in a "skipped" event) and never get one later;
- a due date after today (inside the lead window) gets its own order; there is at most one, as the lead time is
  shorter than an interval. An older order that is still open is left as it is: it is another date.

Completion-based plans: one order for `next_due` once it is within the lead time, if no order of the plan is
outstanding and no reset is needed. `next_due` is then empty until the work is accepted (plans.work_accepted).

A failure in one plan is rolled back, logged without user text, reported in the result, and does not stop the others.
"""

from __future__ import annotations

import logging
import time
from contextlib import nullcontext
from datetime import date, timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.models.expressions import RawSQL
from django.utils import timezone

from projects import locks
from projects.models import ProjectMembership

from . import policy, recurrence
from .models import MaintenancePlan, SchedulerState, ServiceAsset, ServiceEvent, WorkOrder
from .plans import lock_plan, skipped_changes, today
from .services import _create_order, _save, event, iso, person

log = logging.getLogger("service.scheduler")
P = MaintenancePlan.State
B = MaintenancePlan.Basis
Kind = ServiceEvent.Kind
OPERATION = "service_tick"
BATCH = 200
MAX_BATCHES = 50  # 10 000 plans per tick; the rest follow at the next one


def due_plans(day: date):
    """Enabled plans with a date whose order is due: `next_due - lead_days <= day`. Uses idx_plan_due."""
    return (
        MaintenancePlan.objects.filter(state=P.ENABLED, next_due__isnull=False)
        .filter(next_due__lte=RawSQL("%s::date + lead_days", (day,)))
        .order_by("next_due", "id")
    )


def _assignee(plan: MaintenancePlan):
    """The plan's technician if they still are one (read under the shared membership lock); else nobody."""
    if plan.default_assignee_id is None:
        return None, {}
    if ProjectMembership.objects.filter(
        project_id=plan.project_id, user_id=plan.default_assignee_id, role=ProjectMembership.Role.TECHNICIAN
    ).exists():
        return get_user_model().objects.get(pk=plan.default_assignee_id), {}
    return None, {"default_assignee_unavailable": [person(plan.default_assignee), None]}


def _order(plan: MaintenancePlan, asset: ServiceAsset, occurrence: date) -> WorkOrder:
    assignee, warning = _assignee(plan)
    if policy.with_location(ServiceAsset.objects.filter(pk=asset.pk)).filter(policy.held_q()).exists():
        warning["location_uncertain"] = [None, True]  # the order is still created: the equipment needs its service
    order = _create_order(
        None, plan.project, asset, kind=plan.kind, title=plan.title, instructions=plan.instructions,
        checklist=[{"text": i["text"], "mandatory": i["mandatory"]} for i in plan.checklist], priority=plan.priority,
        assignee=assignee, due_date=occurrence, review_required=plan.review_required, plan=plan,
        occurrence_date=occurrence, operation=OPERATION, extra=warning,
    )  # fmt: skip
    event(plan, None, Kind.GENERATED, {"work_order": [None, order.number], "occurrence": [None, iso(occurrence)],
                                       **warning}, operation=OPERATION)  # fmt: skip
    return order


def _calendar(plan: MaintenancePlan, asset: ServiceAsset, day: date) -> tuple[list[WorkOrder], list[date]]:
    unit, count, first, lead = plan.interval_unit, plan.interval_count, plan.first_due, plan.lead_days
    last_due = recurrence.index_on_or_before(first, unit, count, day + timedelta(days=lead))
    if last_due < plan.next_index:
        return [], []
    last_past = recurrence.index_on_or_before(first, unit, count, day)
    wanted, skipped = [], []
    if last_past >= plan.next_index:
        wanted.append(last_past)
        skipped = [recurrence.occurrence(first, unit, count, n) for n in range(plan.next_index, last_past)]
    if last_due > max(last_past, plan.next_index - 1):
        wanted.append(last_due)
    orders = [_order(plan, asset, recurrence.occurrence(first, unit, count, n)) for n in wanted]
    plan.next_index = last_due + 1
    plan.next_due = recurrence.occurrence(first, unit, count, plan.next_index)
    return orders, skipped


def _completion(plan: MaintenancePlan, asset: ServiceAsset, day: date) -> list[WorkOrder]:
    if plan.needs_reset or plan.next_due is None or plan.next_due - timedelta(days=plan.lead_days) > day:
        return []
    if WorkOrder.objects.filter(plan=plan, status__in=WorkOrder.ACTIVE).exists():
        return []  # cannot happen through the services (next_due is empty then); kept as a guard
    order = _order(plan, asset, plan.next_due)
    plan.next_due = None
    return [order]


def run_plan(plan_id, day: date) -> dict:
    """One plan, one transaction. Returns what happened."""
    with transaction.atomic():
        refs = MaintenancePlan.objects.filter(pk=plan_id).values("project_id", "asset_id").first()
        if refs is None:
            return {"orders": [], "skipped": 0}
        locks.membership(refs["project_id"], shared=True)
        asset = ServiceAsset.objects.raw("SELECT * FROM service_asset WHERE id = %s FOR SHARE", [refs["asset_id"]])[0]
        plan = lock_plan(plan_id)
        if plan.state != P.ENABLED or asset.status == ServiceAsset.Status.RETIRED:
            return {"orders": [], "skipped": 0}
        old = (plan.next_index, plan.next_due)
        if plan.basis == B.CALENDAR:
            orders, skipped = _calendar(plan, asset, day)
        else:
            orders, skipped = _completion(plan, asset, day), []
        if skipped:
            plan.missed_total += len(skipped)
            event(plan, None, Kind.SKIPPED, skipped_changes(skipped), "These dates passed without an order; only the "
                  "latest one was created.", operation=OPERATION)  # fmt: skip
        if (plan.next_index, plan.next_due) != old or skipped:
            _save(plan)
        return {"orders": [o.number for o in orders], "skipped": len(skipped)}


def tick(day: date | None = None, *, source: str = "command", dry_run: bool = False, batch: int = BATCH) -> dict:
    """Creates every order that is due on `day` (default: today, UTC). With dry_run, the same work is done and then
    rolled back, so the result shows what a real tick would do now."""
    day = day or today()
    started = timezone.now()
    result = {"reference_date": iso(day), "dry_run": dry_run, "evaluated": 0, "orders_created": 0,
              "skipped_occurrences": 0, "failures": []}  # fmt: skip
    with transaction.atomic() if dry_run else nullcontext():  # a real tick commits plan by plan
        seen: set = set()
        for _ in range(MAX_BATCHES):
            ids = list(due_plans(day).exclude(pk__in=seen).values_list("pk", flat=True)[:batch])
            if not ids:
                break
            for pk in ids:
                seen.add(pk)
                result["evaluated"] += 1
                try:
                    done = run_plan(pk, day)  # its own transaction (a savepoint in a dry run)
                except Exception as exc:  # noqa: BLE001 - rolled back, reported, then the next plan
                    result["failures"].append({"plan": str(pk), "error": type(exc).__name__})
                    log.warning("service_tick: plan %s failed: %s", pk, type(exc).__name__)
                    continue
                result["orders_created"] += len(done["orders"])
                result["skipped_occurrences"] += done["skipped"]
        if dry_run:
            transaction.set_rollback(True)
    if not dry_run:
        SchedulerState.objects.update_or_create(
            id=1, defaults={"started_at": started, "finished_at": timezone.now(), "reference_date": day,
                            "source": source, "result": result},
        )  # fmt: skip
        log.info(
            "service_tick %s: %s plan(s) evaluated, %s order(s) created, %s date(s) skipped, %s failure(s)",
            day, result["evaluated"], result["orders_created"], result["skipped_occurrences"], len(result["failures"]),
        )  # fmt: skip
    return result


class Periodic:
    """For the ingestion worker: a tick at the first call, then whenever SERVICE_TICK_SECONDS have passed. A failure
    is logged by type only and retried at the next interval; it never stops the worker."""

    def __init__(self, seconds: int | None = None, clock=time.monotonic):
        self.seconds = settings.SERVICE_TICK_SECONDS if seconds is None else seconds
        self.clock = clock
        self.next_at = None

    def __call__(self) -> dict | None:
        now = self.clock()
        if self.next_at is not None and now < self.next_at:
            return None
        self.next_at = now + self.seconds
        try:
            return tick(source="worker")
        except Exception as exc:  # noqa: BLE001 - the worker must keep ingesting
            log.error("service tick failed: %s", type(exc).__name__)
            connection.close()  # a broken connection is reopened at the next query
            return None

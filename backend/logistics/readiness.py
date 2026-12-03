"""Material readiness and availability estimates (ADR-004). Deterministic and independent of task status.

Readiness of a task, over its requirements that are not cancelled (computed in SQL, so lists can filter and
paginate by it):
  1. none: "not_required" if a manager marked the task as needing no materials, else "not_defined";
  2. any requirement not approved: "awaiting_review" (reservations do not make it ready);
  3. every requirement covered by reserved + issued quantities: "ready";
  4. some requirement partly or fully covered: "partial";
  5. otherwise "not_ready".
Only reservations and issued quantities count: never project stock, never deliveries that have not arrived.
Reservations are exclusive (they are taken from available stock under a lock), so two tasks cannot both be ready
on the same unit.

Element identity is reported separately (`element_issue`): a task on a removed element, or one whose identity
needs review, may have its materials ready, but the installation location is not verified.

Availability estimate, for each requirement still missing something on an open task: an estimate, never a
commitment (only a reservation commits stock), recomputed on every read.
  - Shortages of a material form one queue: deadline (tasks without a deadline last), then priority (high,
    normal, low), then task creation time, then the requirement's UUID as the final tie-breaker.
  - Supply, in order: stock available now (not reserved), then open delivery lines expected today or later (by
    date, then line), then overdue lines (expected date passed, not fully received, not closed).
  - Supply is handed down the queue; each unit counts for one shortage only. A requirement gets the source and
    date of the last supply it needs: "stock" (today), "incoming" (the line's expected date), "overdue" (no
    date: the delivery is late and its arrival uncertain) or "none" (nothing planned covers it).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.db.models import (
    BooleanField,
    Case,
    CharField,
    Count,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce
from django.utils import timezone

from tasks.models import Task

from .models import ZERO, DeliveryLine, StockBalance, TaskMaterialRequirement
from .quantities import text

RS = TaskMaterialRequirement.Status
STATES = ("not_defined", "not_required", "awaiting_review", "not_ready", "partial", "ready")
# Open tasks in these states, with a deadline inside the risk window (or overdue), are "at risk".
RISKY = ("not_defined", "awaiting_review", "not_ready", "partial")
PRIORITY_RANK = {Task.Priority.HIGH: 0, Task.Priority.NORMAL: 1, Task.Priority.LOW: 2}


def today() -> date:
    return timezone.localdate()


def _count(qs):
    counted = qs.order_by().values("task").annotate(n=Count("pk")).values("n")[:1]
    return Coalesce(Subquery(counted, output_field=IntegerField()), 0)


def annotate(qs):
    """Annotates a Task queryset with readiness_state, materials_missing (requirements short of their quantity)
    and readiness_at_risk."""
    active = TaskMaterialRequirement.objects.filter(task=OuterRef("pk")).exclude(status=RS.CANCELLED)
    qs = qs.annotate(
        materials_total=_count(active),
        materials_unapproved=_count(active.exclude(status=RS.APPROVED)),
        materials_missing=_count(active.filter(required_quantity__gt=F("reserved_quantity") + F("issued_quantity"))),
        materials_covered=_count(active.filter(Q(reserved_quantity__gt=0) | Q(issued_quantity__gt=0))),
    ).annotate(
        readiness_state=Case(
            When(materials_total=0, materials_not_required=True, then=Value("not_required")),
            When(materials_total=0, then=Value("not_defined")),
            When(materials_unapproved__gt=0, then=Value("awaiting_review")),
            When(materials_missing=0, then=Value("ready")),
            When(materials_covered__gt=0, then=Value("partial")),
            default=Value("not_ready"),
            output_field=CharField(),
        )
    )
    horizon = today() + timedelta(days=settings.LOGISTICS_RISK_DAYS)
    return qs.annotate(
        readiness_at_risk=Case(
            When(
                ~Q(status=Task.Status.COMPLETED)
                & Q(deadline__isnull=False, deadline__lte=horizon, readiness_state__in=RISKY),
                then=Value(True),
            ),
            default=Value(False),
            output_field=BooleanField(),
        )
    )


def element_issue(obj) -> str | None:
    if obj.status == "removed":
        return "removed"
    if obj.needs_review:
        return "needs_review"
    return None


def item(task) -> dict:
    """The readiness of an annotated task (see annotate())."""
    return {
        "state": task.readiness_state,
        "missing_count": task.materials_missing,
        "at_risk": task.readiness_at_risk,
        "element_issue": element_issue(task.bim_object),
    }


def counts(qs) -> dict:
    """Readiness of the open tasks in qs: {"by_state": {state: n}, "at_risk": n}."""
    by_state = dict.fromkeys(STATES, 0)
    at_risk = 0
    for state, risk in annotate(qs.exclude(status=Task.Status.COMPLETED)).values_list(
        "readiness_state", "readiness_at_risk"
    ):
        by_state[state] += 1
        at_risk += risk
    return {"by_state": by_state, "at_risk": at_risk}


# --- estimates -----------------------------------------------------------------------------------------------------


def _queue_key(req: TaskMaterialRequirement):
    t = req.task
    return (t.deadline is None, t.deadline or date.max, PRIORITY_RANK.get(t.priority, 1), t.created_at, req.pk)


def estimates(project_id, material_ids) -> dict:
    """{requirement id: {"source", "date"}} for every requirement of these materials that is still missing
    something on an open task. Computed over the whole project, so each unit is counted once."""
    material_ids = set(material_ids)
    if not material_ids:
        return {}
    now = today()
    short = (
        TaskMaterialRequirement.objects.filter(project_id=project_id, material_id__in=material_ids)
        .exclude(status=RS.CANCELLED)
        .exclude(task__status=Task.Status.COMPLETED)
        .filter(required_quantity__gt=F("reserved_quantity") + F("issued_quantity"))
        .select_related("task")
        .only(
            "id",
            "material_id",
            "required_quantity",
            "reserved_quantity",
            "issued_quantity",
            "task__deadline",
            "task__priority",
            "task__created_at",
        )  # fmt: skip
    )
    queues = defaultdict(list)
    for req in short:
        queues[req.material_id].append(req)
    if not queues:
        return {}
    supply = defaultdict(list)  # material -> [(source, date, quantity)] in the order it is handed out
    for b in StockBalance.objects.filter(material_id__in=queues):
        if b.on_hand > b.reserved:
            supply[b.material_id].append(("stock", now, b.on_hand - b.reserved))
    lines = (
        DeliveryLine.objects.filter(material_id__in=queues, closed_at__isnull=True)
        .filter(received_quantity__lt=F("ordered_quantity"))
        .order_by("expected_date", "id")
    )
    overdue = defaultdict(list)
    for line in lines:
        chunk = line.ordered_quantity - line.received_quantity
        if line.expected_date >= now:
            supply[line.material_id].append(("incoming", line.expected_date, chunk))
        else:
            overdue[line.material_id].append(("overdue", None, chunk))
    result = {}
    for material_id, queue in queues.items():
        chunks = [list(c) for c in supply[material_id] + overdue[material_id]]
        i = 0
        for req in sorted(queue, key=_queue_key):
            need: Decimal = req.required_quantity - req.reserved_quantity - req.issued_quantity
            last = None
            while need > 0 and i < len(chunks):
                take = min(need, chunks[i][2])
                need -= take
                chunks[i][2] -= take
                last = chunks[i]
                if chunks[i][2] == 0:
                    i += 1
            if need > 0 or last is None:
                result[req.pk] = {"source": "none", "date": None}
            else:
                source, when = last[0], last[1]
                result[req.pk] = {"source": source, "date": when.isoformat() if when else None}
    return result


# --- material figures ------------------------------------------------------------------------------------------


def incoming(material_ids) -> dict:
    """{material id: {"incoming", "overdue_incoming", "next_expected"}} from open delivery lines. Incoming goods
    are never stock: they count only once received."""
    now = today()
    figures = defaultdict(lambda: {"incoming": ZERO, "overdue_incoming": ZERO, "next_expected": None})
    lines = DeliveryLine.objects.filter(material_id__in=material_ids, closed_at__isnull=True).filter(
        received_quantity__lt=F("ordered_quantity")
    )
    for line in lines.only("material_id", "ordered_quantity", "received_quantity", "expected_date"):
        f = figures[line.material_id]
        remaining = line.ordered_quantity - line.received_quantity
        f["incoming"] += remaining
        if line.expected_date < now:
            f["overdue_incoming"] += remaining
        elif f["next_expected"] is None or line.expected_date < f["next_expected"]:
            f["next_expected"] = line.expected_date
    return figures


def open_demand(material_ids) -> dict:
    """{material id: quantity still missing on approved requirements of open tasks}."""
    demand = defaultdict(lambda: ZERO)
    reqs = (
        TaskMaterialRequirement.objects.filter(material_id__in=material_ids, status=RS.APPROVED)
        .exclude(task__status=Task.Status.COMPLETED)
        .filter(required_quantity__gt=F("reserved_quantity") + F("issued_quantity"))
        .only("material_id", "required_quantity", "reserved_quantity", "issued_quantity")
    )
    for r in reqs:
        demand[r.material_id] += r.required_quantity - r.reserved_quantity - r.issued_quantity
    return demand


def stock_figures(materials) -> dict:
    """{material id: figures} for the stock view: on hand, reserved, available, incoming (separately), open
    demand and shortage (open approved demand not covered by available stock)."""
    ids = [m.pk for m in materials]
    arriving = incoming(ids)
    demand = open_demand(ids)
    out = {}
    for m in materials:
        b = m.balance
        available = b.on_hand - b.reserved
        f = arriving[m.pk]
        out[m.pk] = {
            "on_hand": text(b.on_hand),
            "reserved": text(b.reserved),
            "available": text(available),
            "incoming": text(f["incoming"]),
            "overdue_incoming": text(f["overdue_incoming"]),
            "next_expected": f["next_expected"].isoformat() if f["next_expected"] else None,
            "open_demand": text(demand[m.pk]),
            "shortage": text(max(demand[m.pk] - available, ZERO)),
        }
    return out

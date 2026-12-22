"""Service read models. Everything here works on rows already restricted by policy.py, and shapes them for the role.

Managers (owner, facility manager) get the full data. A technician gets the work they need to do, without the names
of other people: not who created, assigned or reviewed it, nor who worked on the asset before. The one name they see
is the asset's responsible person, as a contact. Explicit field lists, so a new model field is never sent by accident.
"""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db.models import Count, F, Q
from django.utils import timezone

from bim.models import BimObject, ElementSnapshot
from projects.models import Project, ProjectMembership

from . import policy, recurrence
from .models import (
    CompletionRecord,
    MaintenancePlan,
    SchedulerState,
    ServiceAsset,
    ServiceEvent,
    ServiceRequest,
    WorkOrder,
)
from .services import person

Role = ProjectMembership.Role
W = WorkOrder.Status
P = MaintenancePlan.State
SOON_DAYS = 30  # "due soon": within this many days, in the due list and the overlay
HISTORY_LIMIT = 20  # earlier completed work shown to a technician on an asset


def today():
    return timezone.localdate()


def day(value):
    return value.isoformat() if value else None


def overdue_q() -> Q:
    return Q(due_date__lt=today(), status__in=WorkOrder.ACTIVE)


# --- elements -----------------------------------------------------------------------------------------------------


def snapshots(objects) -> dict:
    """{bim_object_id: its snapshot in the current version, or in the last version it was seen in}."""
    wanted = {}
    for o in objects:
        current = o.model.current_version_id
        wanted[o.pk] = current if o.status == BimObject.Status.ACTIVE and current else o.last_seen_version_id
    if not wanted:
        return {}
    rows = ElementSnapshot.objects.filter(bim_object_id__in=wanted, version_id__in=set(wanted.values())).only(
        "bim_object_id", "version_id", "name", "storey_name", "ifc_class"
    )
    return {s.bim_object_id: s for s in rows if wanted[s.bim_object_id] == s.version_id}


def element(obj: BimObject, snap: ElementSnapshot | None) -> dict:
    """The element as the IFC file describes it: source data, shown next to what people entered."""
    return {
        "bim_object_id": str(obj.pk),
        "global_id": obj.global_id,
        "ifc_class": obj.ifc_class,
        "name": snap.name if snap else None,
        "storey": snap.storey_name if snap else None,
        "model": {"id": str(obj.model_id), "name": obj.model.name},
    }


# --- assets -------------------------------------------------------------------------------------------------------


def asset_rows(qs):
    return policy.with_location(qs).select_related("bim_object__model", "confirmed_version", "responsible")


def asset_item(a: ServiceAsset, snap, manager: bool) -> dict:
    item = {
        "id": str(a.pk),
        "code": a.code,
        "name": a.name,
        "status": a.status,
        "condition": a.condition,
        "condition_on": day(a.condition_on),
        "criticality": a.criticality,
        "element": element(a.bim_object, snap),
        "location": policy.location(a),
        "responsible": person(a.responsible),
    }
    if manager:
        item |= {
            "open_orders": getattr(a, "n_open", 0),
            "overdue_orders": getattr(a, "n_overdue", 0),
            "row_version": a.row_version,
            "updated_at": a.updated_at.isoformat(),
        }
    return item


def asset_items(assets, role: str) -> list[dict]:
    assets = list(assets)
    snaps = snapshots([a.bim_object for a in assets])
    return [asset_item(a, snaps.get(a.bim_object_id), policy.manages(role)) for a in assets]


def with_order_counts(qs):
    active = Q(work_orders__status__in=WorkOrder.ACTIVE)
    return qs.annotate(
        n_open=Count("work_orders", filter=active, distinct=True),
        n_overdue=Count("work_orders", filter=active & Q(work_orders__due_date__lt=today()), distinct=True),
    )


def asset_detail(user, a: ServiceAsset, role: str) -> dict:
    manager = policy.manages(role)
    qs = asset_rows(ServiceAsset.objects.filter(pk=a.pk))
    a = (with_order_counts(qs) if manager else qs).get()
    item = asset_items([a], role)[0] | {
        "manufacturer": a.manufacturer,
        "model_number": a.model_number,
        "serial_number": a.serial_number,
        "installed_on": day(a.installed_on),
        "commissioned_on": day(a.commissioned_on),
        "warranty_until": day(a.warranty_until),
        "notes": a.notes,
    }
    from documents.read import asset_additions  # documents depend on service, not the other way round

    item |= asset_additions(a, manager)
    accepted = CompletionRecord.objects.filter(work_order__asset=a, review__in=CompletionRecord.ACCEPTED)
    accepted = accepted.prefetch_related("amendments").order_by("-performed_on", "-submitted_at")
    if not manager:
        item["history"] = [history_item(r) for r in accepted[:HISTORY_LIMIT]]
        return item
    replaces = ServiceAsset.objects.filter(replaced_by=a).only("id", "code", "name").first()
    short = lambda x: {"id": str(x.pk), "code": x.code, "name": x.name} if x else None  # noqa: E731
    orders = WorkOrder.objects.filter(asset=a).select_related("assignee").order_by("-number")
    return item | {
        "confirmed_version": {"id": str(a.confirmed_version_id), "number": a.confirmed_version.number},
        "retired_at": a.retired_at.isoformat() if a.retired_at else None,
        "replaced_by": short(a.replaced_by),
        "replaces": short(replaces),
        "created_by": a.created_by.username if a.created_by else None,
        "created_at": a.created_at.isoformat(),
        "orders": [
            {"id": str(w.pk), "number": w.number, "kind": w.kind, "title": w.title, "status": w.status,
             "due_date": day(w.due_date), "assignee": person(w.assignee)}
            for w in orders[:100]
        ],
        "history": [record_item(r, user, role) for r in accepted[:100]],
        "events": events(a.events),
        "plans": plan_items(MaintenancePlan.objects.filter(asset=a).order_by("state", "number")),
        "location_confirmable": item["location"]["reason"] == "element_reappeared",
    }  # fmt: skip


def history_item(r: CompletionRecord) -> dict:
    """Earlier accepted work on an asset, as a technician may see it: what was done, not by whom or on which order."""
    return {
        "performed_on": day(r.performed_on),
        "kind": r.context["order"]["kind"],
        "title": r.context["order"]["title"],
        "work_done": r.work_done,
        "condition": r.condition,
        "defects": r.defects,
        "follow_up": r.follow_up,
        "amendments": [{"at": a.at.isoformat(), "text": a.text} for a in r.amendments.all()],
    }


# --- work orders --------------------------------------------------------------------------------------------------


def order_rows(qs):
    return qs.select_related("asset__bim_object__model", "assignee", "plan").order_by(
        F("due_date").asc(nulls_last=True), "-number"
    )


def order_item(w: WorkOrder, asset: ServiceAsset | None, snap, role: str) -> dict:
    """`asset` is None once a technician's access to it has ended (completed work): only its name stays."""
    item = {
        "id": str(w.pk),
        "number": w.number,
        "kind": w.kind,
        "title": w.title,
        "priority": w.priority,
        "status": w.status,
        "due_date": day(w.due_date),
        "overdue": w.due_date is not None and w.status in WorkOrder.ACTIVE and w.due_date < today(),
        "assignee": person(w.assignee),
        "review_required": w.review_required,
        "row_version": w.row_version,
        "completed_at": w.completed_at.isoformat() if w.completed_at else None,
        "asset": {"id": str(w.asset_id), "code": w.asset.code, "name": w.asset.name},
        "occurrence_date": day(w.occurrence_date),
    }
    if asset is not None:
        item["asset"] |= {
            "status": asset.status,
            "element": element(asset.bim_object, snap),
            "location": policy.location(asset),
        }
    if policy.manages(role):
        item |= {
            "created_at": w.created_at.isoformat(),
            "updated_at": w.updated_at.isoformat(),
            "plan": {"id": str(w.plan_id), "number": w.plan.number, "title": w.plan.title} if w.plan_id else None,
        }
    return item  # fmt: skip


def order_items(orders, role: str) -> list[dict]:
    orders = list(orders)
    manager = policy.manages(role)
    ids = {w.asset_id for w in orders if manager or w.status in WorkOrder.ACTIVE}
    assets = {a.pk: a for a in asset_rows(ServiceAsset.objects.filter(pk__in=ids))}
    snaps = snapshots([a.bim_object for a in assets.values()])
    done = [w.pk for w in orders if not manager and w.status == W.COMPLETED]
    accepted = CompletionRecord.objects.filter(work_order__in=done, review__in=CompletionRecord.ACCEPTED)
    as_it_was = {r.work_order_id: r.context["asset"] for r in accepted.only("work_order_id", "context")}
    out = []
    for w in orders:
        a = assets.get(w.asset_id) if manager or w.status in WorkOrder.ACTIVE else None
        item = order_item(w, a, snaps.get(a.bim_object_id) if a else None, role)
        if w.pk in as_it_was:  # completed work of a technician: the asset as it was, not as it is now
            item["asset"] = {k: as_it_was[w.pk][k] for k in ("id", "code", "name")}
        out.append(item)
    return out


def order_detail(user, w: WorkOrder, role: str) -> dict:
    manager = policy.manages(role)
    w = order_rows(WorkOrder.objects.filter(pk=w.pk)).get()
    records = w.records.prefetch_related("amendments").order_by("sequence")
    if not manager:
        records = records.filter(performed_by=user)
    item = order_items([w], role)[0] | {
        "instructions": w.instructions,
        "checklist": w.checklist,
        "started_at": w.started_at.isoformat() if w.started_at else None,
        "records": [record_item(r, user, role) for r in records],
    }
    if manager:
        item |= {
            "created_by": w.created_by.username if w.created_by else None,
            "cancelled_at": w.cancelled_at.isoformat() if w.cancelled_at else None,
            "request": {"id": str(w.request_id), "description": w.request.description,
                        "requester": w.request.requester_name} if w.request_id else None,
            "events": events(w.events),
        }  # fmt: skip
        pending = next((r for r in item["records"] if r["review"] == CompletionRecord.Review.PENDING), None)
        item["can_review"] = pending is not None and not pending["own_work"]
    else:
        item["events"] = own_events(w, user)
    return item


# --- completion records -------------------------------------------------------------------------------------------


def record_item(r: CompletionRecord, user, role: str) -> dict:
    """The record as submitted, with its review and amendments. Technicians see only their own, without names."""
    item = {
        "id": str(r.pk),
        "work_order": str(r.work_order_id),
        "sequence": r.sequence,
        "performed_on": day(r.performed_on),
        "submitted_at": r.submitted_at.isoformat(),
        "work_done": r.work_done,
        "condition": r.condition,
        "checklist": r.checklist,
        "defects": r.defects,
        "parts_text": r.parts_text,
        "minutes": r.minutes,
        "follow_up": r.follow_up,
        "context": r.context,
        "review": r.review,
        "reviewed_at": r.reviewed_at.isoformat() if r.reviewed_at else None,
        "review_note": r.review_note,
        "own_work": user.pk in (r.performed_by_id, r.submitted_by_id),
        "on_behalf": r.performed_by_name != r.submitted_by_name,
        "amendments": [
            {"id": str(a.pk), "at": a.at.isoformat(), "text": a.text, "reason": a.reason}
            for a in sorted(r.amendments.all(), key=lambda a: a.at)
        ],
    }
    if policy.manages(role):
        names = {a.pk: a.author_name for a in r.amendments.all()}
        for a in item["amendments"]:
            a["author"] = next(n for pk, n in names.items() if str(pk) == a["id"])
        item |= {"performed_by": r.performed_by_name, "submitted_by": r.submitted_by_name,
                 "reviewed_by": r.reviewed_by_name or None}  # fmt: skip
    return item


# --- requests -----------------------------------------------------------------------------------------------------


def request_item(r: ServiceRequest, user, role: str) -> dict:
    """Technicians see the asset and order as named when they sent the request, and never the resulting order."""
    item = {
        "id": str(r.pk),
        "kind": r.kind,
        "description": r.description,
        "priority": r.priority,
        "status": r.status,
        "created_at": r.created_at.isoformat(),
        "decided_at": r.decided_at.isoformat() if r.decided_at else None,
        "decision_note": r.decision_note,
        "row_version": r.row_version,
        "asset": {k: r.context["asset"][k] for k in ("id", "code", "name")},
        "source_order": {k: r.context["order"][k] for k in ("id", "number", "title")},
    }
    if policy.manages(role):
        w = getattr(r, "work_order", None)
        item |= {
            "requester": r.requester_name,
            "decided_by": r.decided_by_name or None,
            "work_order": {"id": str(w.pk), "number": w.number, "status": w.status} if w else None,
        }
    return item


def request_detail(user, r: ServiceRequest, role: str) -> dict:
    """With the conversation: questions, replies and the decision, in order."""
    r = ServiceRequest.objects.select_related("work_order").get(pk=r.pk)
    manager = policy.manages(role)
    history = []
    for e in r.events.order_by("id"):
        row = {"id": e.pk, "at": e.at.isoformat(), "kind": e.kind, "comment": e.comment, "changes": e.changes}
        row["actor"] = e.actor_name if manager or e.actor_id == user.pk else None
        history.append(row)
    return request_item(r, user, role) | {"events": history}


# --- history and people -------------------------------------------------------------------------------------------


def event_item(e: ServiceEvent) -> dict:
    """`actor` is null for the scheduler; `operation` then names what wrote the event (never an invented person)."""
    return {"id": e.pk, "at": e.at.isoformat(), "kind": e.kind, "actor": e.actor_name or None,
            "operation": e.operation or None, "on_behalf_of": e.on_behalf_of_name or None, "changes": e.changes,
            "comment": e.comment}  # fmt: skip


def events(qs) -> list[dict]:
    return [event_item(e) for e in qs.order_by("id")]


def own_events(w: WorkOrder, user) -> list[dict]:
    """A technician sees the order's history from their most recent assignment on. Other people are not named
    (`actor` is null), and neither is a previous assignee."""
    rows = list(w.events.order_by("id"))

    def assigns(e) -> bool:
        new = (e.changes.get("assignee") or [None, None])[1]
        return isinstance(new, dict) and new.get("id") == user.pk

    start = max((i for i, e in enumerate(rows) if assigns(e)), default=len(rows))
    out = []
    for e in rows[start:]:
        item = event_item(e)
        item["actor"] = e.actor_name if e.actor_id == user.pk else None
        item["on_behalf_of"] = user.username if e.on_behalf_of_name == user.username else None
        item["changes"] = {k: v for k, v in e.changes.items() if k not in ("assignee", "request")}
        out.append(item)
    return out


def people(project: Project) -> dict:
    """Who can be assigned work (with how much they have) and who can be responsible for an asset."""
    load = dict(
        WorkOrder.objects.filter(project=project, status__in=WorkOrder.ACTIVE, assignee__isnull=False)
        .values_list("assignee_id")
        .annotate(n=Count("id"))
        .order_by()
    )
    members = project.memberships.select_related("user").order_by("user__username")
    return {
        "technicians": [
            {"id": m.user_id, "username": m.user.username, "active_orders": load.get(m.user_id, 0)}
            for m in members
            if m.role == Role.TECHNICIAN
        ],
        "responsible": [
            {"id": m.user_id, "username": m.user.username}
            for m in members
            if m.role in (Role.OWNER, Role.FACILITY_MANAGER)
        ],
    }


def summary(user, project: Project, role: str) -> dict:
    """Counts for the workspace, over exactly the rows the caller's lists show."""
    orders = policy.orders(user, project, role)
    counts = dict(orders.values_list("status").annotate(n=Count("id")).order_by())
    requests = policy.requests(user, project, role)
    out = {
        "role": role,
        "orders": {s: counts.get(s, 0) for s in W.values if s != W.CANCELLED or policy.manages(role)},
        "overdue": orders.filter(overdue_q()).count(),
        "requests": {
            "submitted": requests.filter(status=ServiceRequest.Status.SUBMITTED).count(),
            "needs_clarification": requests.filter(status=ServiceRequest.Status.NEEDS_CLARIFICATION).count(),
        },
    }
    if policy.manages(role):
        assets = ServiceAsset.objects.filter(project=project).exclude(status=ServiceAsset.Status.RETIRED)
        out["unassigned"] = orders.filter(status=W.OPEN, assignee__isnull=True).count()
        out["assets"] = {
            "current": assets.count(),
            "out_of_service": assets.filter(status=ServiceAsset.Status.OUT_OF_SERVICE).count(),
            "location_held": policy.with_location(assets).filter(policy.held_q()).count(),
        }
        plans = MaintenancePlan.objects.filter(project=project)
        states = dict(plans.values_list("state").annotate(n=Count("id")).order_by())
        out["plans"] = {s: states.get(s, 0) for s in P.values} | {
            "reset_needed": plans.filter(state=P.ENABLED, needs_reset=True).count()
        }
        out["due"] = due_list(project)["counts"]
        out["scheduler"] = scheduler_health()
    return out


# --- maintenance plans (CP2) --------------------------------------------------------------------------------------
# Owners and facility managers only: a technician sees no plan, only the occurrence date of their own orders.


def plan_rows(qs):
    return qs.select_related("default_assignee")


def _active_by_plan(plan_ids) -> dict:
    rows = WorkOrder.objects.filter(plan_id__in=plan_ids, status__in=WorkOrder.ACTIVE).select_related("assignee")
    out: dict = {}
    for w in rows.order_by("occurrence_date"):
        out.setdefault(w.plan_id, []).append(w)
    return out


def _short_order(w: WorkOrder) -> dict:
    return {"id": str(w.pk), "number": w.number, "status": w.status, "due_date": day(w.due_date),
            "occurrence_date": day(w.occurrence_date), "assignee": person(w.assignee),
            "overdue": w.due_date is not None and w.due_date < today()}  # fmt: skip


def _short_asset(a: ServiceAsset) -> dict:
    return {"id": str(a.pk), "code": a.code, "name": a.name, "status": a.status, "location": policy.location(a),
            "global_id": a.bim_object.global_id, "model": str(a.bim_object.model_id)}  # fmt: skip


def plan_due(p: MaintenancePlan, active: list[WorkOrder]):
    """The date the plan's work is due next: its earliest unfinished order, or the next date it will create one for."""
    if active:
        return min((w.due_date or w.occurrence_date) for w in active)
    return p.next_due if p.state == P.ENABLED else None


def plan_flags(p: MaintenancePlan, asset: ServiceAsset, active: list[WorkOrder]) -> list[str]:
    """Every due-list group the plan belongs in (see DUE_FLAGS)."""
    t, flags = today(), []
    due = plan_due(p, active)
    if due is not None:
        flags.append("overdue" if due < t else "due_soon" if due <= t + timedelta(days=SOON_DAYS) else "upcoming")
    if any(w.status == W.AWAITING_REVIEW for w in active):
        flags.append("awaiting_review")
    if any(w.status == W.BLOCKED or (w.status == W.OPEN and w.assignee_id is None) for w in active):
        flags.append("unassigned_or_blocked")
    if p.missed_total:
        flags.append("skipped")
    if policy.location(asset)["held"]:
        flags.append("location_uncertain")
    if p.state == P.PAUSED:
        flags.append("disabled")
    if p.needs_reset:
        flags.append("reset_needed")
    return flags


DUE_FLAGS = ("overdue", "due_soon", "upcoming", "awaiting_review", "unassigned_or_blocked", "skipped",
             "location_uncertain", "disabled", "reset_needed")  # fmt: skip


def plan_item(p: MaintenancePlan, asset: ServiceAsset, active: list[WorkOrder]) -> dict:
    due = plan_due(p, active)
    return {
        "id": str(p.pk),
        "number": p.number,
        "kind": p.kind,
        "title": p.title,
        "priority": p.priority,
        "review_required": p.review_required,
        "default_assignee": person(p.default_assignee),
        "basis": p.basis,
        "interval": {"unit": p.interval_unit, "count": p.interval_count},
        "first_due": day(p.first_due),
        "lead_days": p.lead_days,
        "state": p.state,
        "next_due": day(p.next_due),
        "due": day(due),
        "needs_reset": p.needs_reset,
        "missed_total": p.missed_total,
        "asset": _short_asset(asset),
        "orders": [_short_order(w) for w in active],
        "flags": plan_flags(p, asset, active) if p.state != P.RETIRED else [],
        "row_version": p.row_version,
        "updated_at": p.updated_at.isoformat(),
    }


def plan_items(plans) -> list[dict]:
    """`plans`: a queryset, or rows fetched with plan_rows()."""
    plans = list(plan_rows(plans) if hasattr(plans, "select_related") else plans)
    assets = {a.pk: a for a in asset_rows(ServiceAsset.objects.filter(pk__in={p.asset_id for p in plans}))}
    active = _active_by_plan([p.pk for p in plans])
    return [plan_item(p, assets[p.asset_id], active.get(p.pk, [])) for p in plans]


def next_dates(p: MaintenancePlan, n: int = 4) -> list[dict]:
    """The dates the plan will create orders for next, as the scheduler computes them."""
    if p.state != P.ENABLED or p.next_due is None:
        return []
    if p.basis == MaintenancePlan.Basis.COMPLETION:
        dates = [p.next_due]
    else:
        dates = [recurrence.occurrence(p.first_due, p.interval_unit, p.interval_count, p.next_index + i)
                 for i in range(n)]  # fmt: skip
    return [{"due": day(d), "created_on": day(d - timedelta(days=p.lead_days))} for d in dates]


def plan_detail(user, p: MaintenancePlan) -> dict:
    item = plan_items(MaintenancePlan.objects.filter(pk=p.pk))[0]
    orders = WorkOrder.objects.filter(plan=p).select_related("assignee").order_by("-occurrence_date")
    return item | {
        "instructions": p.instructions,
        "checklist": p.checklist,
        "paused_at": p.paused_at.isoformat() if p.paused_at else None,
        "retired_at": p.retired_at.isoformat() if p.retired_at else None,
        "created_by": p.created_by.username if p.created_by else None,
        "created_at": p.created_at.isoformat(),
        "next_dates": next_dates(p),
        "history": [_short_order(w) | {"title": w.title} for w in orders[:100]],
        "events": events(p.events),
    }


def due_list(project: Project) -> dict:
    """Everything with a date for owners and facility managers: each plan that is not retired, and each unfinished
    work order that no plan created. Groups overlap: `counts` has every group, `flags` says which a row is in."""
    plans = MaintenancePlan.objects.filter(project=project).exclude(state=P.RETIRED)
    rows = [{"type": "plan", "plan": i, "due": i["due"], "flags": i["flags"], "asset": i["asset"]}
            for i in plan_items(plans)]  # fmt: skip
    loose = WorkOrder.objects.filter(project=project, plan__isnull=True, status__in=WorkOrder.ACTIVE)
    loose = list(loose.select_related("assignee"))
    assets = {a.pk: a for a in asset_rows(ServiceAsset.objects.filter(pk__in={w.asset_id for w in loose}))}
    t = today()
    for w in loose:
        a, flags = assets[w.asset_id], []
        if w.due_date is not None:
            soon = w.due_date <= t + timedelta(days=SOON_DAYS)
            flags.append("overdue" if w.due_date < t else "due_soon" if soon else "upcoming")
        if w.status == W.AWAITING_REVIEW:
            flags.append("awaiting_review")
        if w.status == W.BLOCKED or (w.status == W.OPEN and w.assignee_id is None):
            flags.append("unassigned_or_blocked")
        if policy.location(a)["held"]:
            flags.append("location_uncertain")
        order = _short_order(w) | {"title": w.title, "kind": w.kind}
        rows.append({"type": "order", "order": order, "due": day(w.due_date), "flags": flags, "asset": _short_asset(a)})
    rows.sort(key=lambda r: (r["due"] is None, r["due"] or "", r["asset"]["code"]))
    return {
        "today": day(t),
        "soon_days": SOON_DAYS,
        "counts": {f: sum(f in r["flags"] for r in rows) for f in DUE_FLAGS},
        "results": rows,
    }


# --- service overlay ----------------------------------------------------------------------------------------------
# One colour per element, the first state that applies. Location uncertain is listed and never coloured; retired and
# unregistered elements keep their own colours.

OVERLAY_STATES = ("out_of_service", "overdue", "in_progress", "due_soon", "up_to_date", "no_plan")
STARTED = (W.IN_PROGRESS, W.BLOCKED, W.AWAITING_REVIEW)


def asset_state(a: ServiceAsset, orders: list[WorkOrder], plans: list[MaintenancePlan]) -> str:
    """`orders` are the unfinished orders the caller may see, `plans` the asset's enabled plans (none for a
    technician). An open order (assigned or not) counts by its due date; one without a date counts as due soon."""
    t = today()
    if a.status == ServiceAsset.Status.OUT_OF_SERVICE:
        return "out_of_service"
    dates = [w.due_date for w in orders if w.due_date is not None]
    dates += [p.next_due for p in plans if p.next_due is not None]
    if any(d < t for d in dates):
        return "overdue"
    if any(w.status in STARTED for w in orders):
        return "in_progress"
    soon = t + timedelta(days=SOON_DAYS)
    if any(d <= soon for d in dates) or any(w.due_date is None for w in orders) or any(p.needs_reset for p in plans):
        return "due_soon"
    return "up_to_date" if orders or plans else "no_plan"


def overlay(user, project: Project, role: str, version) -> dict:
    """Service colours for the current version of one model. Managers: every current asset. A technician: only the
    assets of their unfinished orders, from those orders alone."""
    manager = policy.manages(role)
    qs = policy.assets(user, project, role).filter(bim_object__model_id=version.model_id)
    assets = list(asset_rows(qs.exclude(status=ServiceAsset.Status.RETIRED)))
    orders = WorkOrder.objects.filter(asset__in=assets, status__in=WorkOrder.ACTIVE)
    if not manager:
        orders = orders.filter(assignee=user)
    by_asset: dict = {}
    for w in orders:
        by_asset.setdefault(w.asset_id, []).append(w)
    plans: dict = {}
    if manager:
        for p in MaintenancePlan.objects.filter(asset__in=assets, state=P.ENABLED):
            plans.setdefault(p.asset_id, []).append(p)
    present = set(
        ElementSnapshot.objects.filter(version=version, bim_object__in=[a.bim_object_id for a in assets]).values_list(
            "bim_object_id", flat=True
        )
    )
    elements, uncertain = [], []
    for a in assets:
        where = policy.location(a)
        short = {"asset_id": str(a.pk), "code": a.code, "name": a.name, "global_id": a.bim_object.global_id}
        if where["held"] or a.bim_object_id not in present:
            uncertain.append(short | {"reason": where["reason"] or "element_removed"})
            continue
        elements.append(short | {"state": asset_state(a, by_asset.get(a.pk, []), plans.get(a.pk, []))})
    key = lambda e: e["code"]  # noqa: E731
    return {
        "available": True,
        "scope": "project" if manager else "mine",
        "version": str(version.pk),
        "soon_days": SOON_DAYS,
        "states": list(OVERLAY_STATES),
        "counts": {s: sum(e["state"] == s for e in elements) for s in OVERLAY_STATES},
        "elements": sorted(elements, key=key),
        "uncertain": sorted(uncertain, key=key),
    }


def scheduler_health() -> dict | None:
    """When the scheduler last ran. `late` once three ticks have been missed."""
    s = SchedulerState.objects.filter(pk=1).first()
    if s is None:
        return {"last_tick": None, "late": True}
    finished = s.finished_at or s.started_at
    late = timezone.now() - finished > timedelta(seconds=3 * settings.SERVICE_TICK_SECONDS)
    r = s.result
    return {"last_tick": finished.isoformat(), "reference_date": day(s.reference_date), "source": s.source,
            "late": late, "orders_created": r.get("orders_created", 0),
            "skipped_occurrences": r.get("skipped_occurrences", 0), "failures": len(r.get("failures", []))}  # fmt: skip

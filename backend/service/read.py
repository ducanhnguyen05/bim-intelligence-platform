"""Service read models. Everything here works on rows already restricted by policy.py, and shapes them for the role.

Managers (owner, facility manager) get the full data. A technician gets the work they need to do, without the names
of other people: not who created, assigned or reviewed it, nor who worked on the asset before. The one name they see
is the asset's responsible person, as a contact. Explicit field lists, so a new model field is never sent by accident.
"""

from __future__ import annotations

from django.db.models import Count, F, Q
from django.utils import timezone

from bim.models import BimObject, ElementSnapshot
from projects.models import Project, ProjectMembership

from . import policy
from .models import CompletionRecord, ServiceAsset, ServiceEvent, ServiceRequest, WorkOrder
from .services import person

Role = ProjectMembership.Role
W = WorkOrder.Status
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
    return qs.select_related("asset__bim_object__model", "assignee").order_by(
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
    }
    if asset is not None:
        item["asset"] |= {
            "status": asset.status,
            "element": element(asset.bim_object, snap),
            "location": policy.location(asset),
        }
    if policy.manages(role):
        item |= {"created_at": w.created_at.isoformat(), "updated_at": w.updated_at.isoformat()}
    return item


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
    return {"id": e.pk, "at": e.at.isoformat(), "kind": e.kind, "actor": e.actor_name,
            "on_behalf_of": e.on_behalf_of_name or None, "changes": e.changes, "comment": e.comment}  # fmt: skip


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
    return out

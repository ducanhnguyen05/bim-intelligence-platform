"""Task read models: list items, history (with the worker privacy rule), summaries and the 3D overlay.

Everything here works on querysets already restricted to what the caller may see (see api.py).
"""

from __future__ import annotations

from collections import defaultdict

from django.db.models import Count, Q
from django.utils import timezone

from bim.models import BimObject, ElementSnapshot

from .models import Task, TaskEvent


def readiness_item(task):
    from logistics.readiness import item

    return item(task)


def readiness_counts(qs):
    from logistics.readiness import counts

    return counts(qs)


S = Task.Status
# 3D colour precedence when several tasks share an element: anything blocked shows as blocked, and so on.
# An element is "completed" only when all its tasks are.
PRECEDENCE = (S.BLOCKED, S.IN_PROGRESS, S.NOT_STARTED, S.COMPLETED)


def today():
    return timezone.localdate()


def is_overdue(task: Task) -> bool:
    return task.deadline is not None and task.status != S.COMPLETED and task.deadline < today()


def element_snapshots(tasks) -> dict:
    """{bim_object_id: snapshot} from the model's current version, or the last version an element was seen in."""
    wanted = {}
    for t in tasks:
        obj = t.bim_object
        current = obj.model.current_version_id
        wanted[obj.pk] = current if obj.status == BimObject.Status.ACTIVE and current else obj.last_seen_version_id
    if not wanted:
        return {}
    snaps = ElementSnapshot.objects.filter(bim_object_id__in=wanted, version_id__in=set(wanted.values())).only(
        "bim_object_id", "version_id", "name", "storey_name", "ifc_class"
    )
    return {s.bim_object_id: s for s in snaps if wanted[s.bim_object_id] == s.version_id}


def task_item(task: Task, snap: ElementSnapshot | None) -> dict:
    obj = task.bim_object
    return {
        "id": str(task.pk),
        "title": task.title,
        "status": task.status,
        "priority": task.priority,
        "deadline": task.deadline.isoformat() if task.deadline else None,
        "overdue": is_overdue(task),
        "assignee": {"id": task.assignee_id, "username": task.assignee.username} if task.assignee else None,
        "model": {"id": str(obj.model_id), "name": obj.model.name},
        "element": {
            "bim_object_id": str(obj.pk),
            "global_id": obj.global_id,
            "ifc_class": obj.ifc_class,
            "name": snap.name if snap else None,
            "storey": snap.storey_name if snap else None,
            "status": obj.status,
            "needs_review": obj.needs_review,
        },
        "created_on_version": str(task.created_on_version_id),
        "row_version": task.row_version,
        "created_at": task.created_at.isoformat(),
        "updated_at": task.updated_at.isoformat(),
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
        "materials_not_required": task.materials_not_required,
        # material readiness (ADR-004), present when the queryset was annotated by logistics.readiness
        "readiness": readiness_item(task) if hasattr(task, "readiness_state") else None,
    }


def task_items(tasks) -> list[dict]:
    tasks = list(tasks)
    snaps = element_snapshots(tasks)
    return [task_item(t, snaps.get(t.bim_object_id)) for t in tasks]


def event_item(e: TaskEvent) -> dict:
    return {"id": e.pk, "at": e.at.isoformat(), "kind": e.kind, "actor": e.actor_name, "changes": e.changes,
            "comment": e.comment, "via_assistant": e.ai_proposal is not None}  # fmt: skip


def assigns_to(e: TaskEvent, user_id) -> bool:
    if e.kind not in (TaskEvent.Kind.CREATED, TaskEvent.Kind.ASSIGNMENT):
        return False
    new = (e.changes.get("assignee") or [None, None])[1]
    return isinstance(new, dict) and new.get("id") == user_id


def history(task: Task, user, full: bool) -> tuple[list[dict], int]:
    """(events, earlier_events). Owners and managers see everything.

    A worker sees the events from their most recent assignment on. The assignment event does not name the
    previous assignee, and earlier events are only counted.
    """
    events = list(task.events.order_by("id"))
    if full:
        return [event_item(e) for e in events], 0
    start = max((i for i, e in enumerate(events) if assigns_to(e, user.pk)), default=len(events))
    visible = [event_item(e) for e in events[start:]]
    if visible:
        first = visible[0]
        if first["kind"] == TaskEvent.Kind.ASSIGNMENT and first["changes"]["assignee"][0] is not None:
            first["changes"] = {**first["changes"], "assignee": [{"redacted": True}, first["changes"]["assignee"][1]]}
    return visible, start


def unverified() -> Q:
    """Tasks whose element is not in the current version or whose identity needs review."""
    return Q(bim_object__status=BimObject.Status.REMOVED) | Q(bim_object__needs_review=True)


def by_status(qs) -> dict:
    counts = dict(qs.values_list("status").annotate(n=Count("id")).order_by())
    return {s: counts.get(s, 0) for s in S.values}


def pct(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def overdue_q() -> Q:
    return Q(deadline__lt=today()) & ~Q(status=S.COMPLETED)


def project_summary(qs) -> dict:
    """Administrative progress (every reported status) next to verified progress.

    `completion_pct` counts all tasks. `verified_completion_pct` leaves out tasks on removed elements and on
    elements whose identity needs review: their status was reported, but where the work is cannot be verified.
    """
    counts = by_status(qs)
    total = sum(counts.values())
    flagged = qs.filter(unverified())
    unverified_total = flagged.count()
    unverified_completed = flagged.filter(status=S.COMPLETED).count()
    verified_total = total - unverified_total
    verified_completed = counts[S.COMPLETED] - unverified_completed
    return {
        "total": total,
        "by_status": counts,
        "completion_pct": pct(counts[S.COMPLETED], total),
        "verified_completion_pct": pct(verified_completed, verified_total),
        "unverified_completed": unverified_completed,
        "unverified_open": unverified_total - unverified_completed,
        "overdue": qs.filter(overdue_q()).count(),
        "blocked": counts[S.BLOCKED],
        "unassigned": qs.filter(assignee__isnull=True).exclude(status=S.COMPLETED).count(),
        "needs_attention": {
            "removed_elements": qs.filter(bim_object__status=BimObject.Status.REMOVED).count(),
            "needs_review": qs.filter(bim_object__needs_review=True).count(),
        },
        "readiness": readiness_counts(qs),  # open tasks only
    }


def my_summary(qs) -> dict:
    counts = by_status(qs)
    upcoming = qs.exclude(status=S.COMPLETED).filter(deadline__isnull=False).order_by("deadline", "created_at")[:5]
    return {
        "total": sum(counts.values()),
        "by_status": counts,
        "overdue": qs.filter(overdue_q()).count(),
        "readiness": readiness_counts(qs),  # open tasks only
        "next_deadlines": [
            {"id": str(t.pk), "title": t.title, "deadline": t.deadline.isoformat(), "status": t.status}
            for t in upcoming
        ],
    }


def aggregate(statuses) -> str:
    present = set(statuses)
    return next(s for s in PRECEDENCE if s in present)


def overlay(qs) -> dict:
    """Colours for the model's current version, computed over the tasks in qs (already scoped to the caller).

    Elements whose identity needs review get no colour (`suppressed`); removed elements are not in the current
    geometry and are only listed.
    """
    per_object = defaultdict(list)
    objects = {}
    for t in qs.select_related("bim_object").only(
        "id", "status", "bim_object__id", "bim_object__global_id", "bim_object__status", "bim_object__needs_review"
    ):
        per_object[t.bim_object_id].append(t)
        objects[t.bim_object_id] = t.bim_object
    elements, suppressed, removed = [], [], []
    for pk, tasks in per_object.items():
        obj = objects[pk]
        ids = sorted(str(t.pk) for t in tasks)
        if obj.status == BimObject.Status.REMOVED:
            removed.append({"global_id": obj.global_id, "task_ids": ids})
        elif obj.needs_review:
            suppressed.append({"global_id": obj.global_id, "reason": "needs_review", "task_ids": ids})
        else:
            statuses = [t.status for t in tasks]
            elements.append(
                {
                    "global_id": obj.global_id,
                    "status": aggregate(statuses),
                    "counts": {s: statuses.count(s) for s in S.values if s in statuses},
                    "task_ids": ids,
                }
            )
    key = lambda e: e["global_id"]  # noqa: E731
    return {
        "available": True,
        "elements": sorted(elements, key=key),
        "suppressed": sorted(suppressed, key=key),
        "removed": sorted(removed, key=key),
    }

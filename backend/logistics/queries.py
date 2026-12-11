"""Authorized, deterministic read functions for logistics (ADR-004).

Every function takes the acting user, checks the capability itself (404 for non-members, 403 for members without
it) and returns plain data shaped for that user's role, from explicit field allowlists. They do not depend on HTTP:
the API views are thin wrappers over them, and future AI tools are meant to call them too, never SQL.

Audiences:
- owners and logistics: everything, including suppliers, delivery references, prices, notes and the ledger;
- managers: the catalog (code, name, unit, category), stock figures, requirements, readiness and estimates;
- workers: requirements, readiness and estimates of the tasks assigned to them, nothing project-wide;
- viewers: nothing.
"""

from __future__ import annotations

from django.conf import settings
from django.db.models import Exists, F, OuterRef, Q
from django.http import Http404

from projects import access
from projects.models import Project
from tasks.models import Task
from tasks.read import element_snapshots, is_overdue

from . import readiness
from .errors import LogisticsError
from .models import Delivery, DeliveryLine, InventoryTxn, Material, MaterialImport, Supplier, TaskMaterialRequirement
from .quantities import money, text
from .services import require_for_task, task_role

RS = TaskMaterialRequirement.Status
FULL = (access.OWNER, access.LOGISTICS)  # roles that see commercial and private logistics data


def _project_role(user, project: Project, capability: str) -> str:
    return access.require(user, project, capability)


# --- catalog and stock -------------------------------------------------------------------------------------------


def material_item(m: Material, figures: dict, full: bool) -> dict:
    item = {
        "id": str(m.pk),
        "code": m.code,
        "name": m.name,
        "unit": m.unit,
        "category": m.category,
        "archived": m.archived_at is not None,
        **figures,
    }
    if full:
        item |= {
            "description": m.description,
            "manufacturer": m.manufacturer,
            "manufacturer_code": m.manufacturer_code,
            "issued": text(m.balance.issued),
            "row_version": m.row_version,
            "created_at": m.created_at.isoformat(),
            "updated_at": m.updated_at.isoformat(),
        }
    return item


def materials(user, project: Project, *, q=None, category=None, shortage=False, include_archived=False) -> list:
    """The catalog with stock figures. Managers get the restricted fields; owners and logistics everything."""
    role = _project_role(user, project, "materials.search")
    _project_role(user, project, "inventory.view")
    qs = Material.objects.filter(project=project).select_related("balance").order_by("code")
    if not include_archived:
        qs = qs.filter(archived_at__isnull=True)
    if q:
        qs = qs.filter(Q(code__icontains=q) | Q(name__icontains=q))
    if category:
        qs = qs.filter(category=category)
    rows = list(qs)
    figures = readiness.stock_figures(rows)
    items = [material_item(m, figures[m.pk], role in FULL) for m in rows]
    if shortage:
        items = [i for i in items if i["shortage"] != "0"]
    return items


def _material(user, material_id) -> tuple[Material, str]:
    m = (
        Material.objects.select_related("balance", "project")
        .filter(pk=material_id, project__in=access.visible_projects(user))
        .first()
    )
    if m is None:
        raise Http404
    return m, access.require(user, m.project, "materials.search")


def material_detail(user, material_id) -> dict:
    m, role = _material(user, material_id)
    access.require(user, m.project, "inventory.view")
    item = material_item(m, readiness.stock_figures([m])[m.pk], role in FULL)
    if role in FULL:
        lines = DeliveryLine.objects.filter(material=m, closed_at__isnull=True).select_related("delivery__supplier")
        item["incoming_lines"] = [line_item(line) | {"delivery": delivery_brief(line.delivery)} for line in lines
                                  if line.remaining > 0]  # fmt: skip
    return item


def material_for_change(user, material_id) -> Material:
    """The material for an edit (404 outside the caller's projects)."""
    m, _ = _material(user, material_id)
    return m


# --- the ledger --------------------------------------------------------------------------------------------------


def transactions(user, project: Project, *, material=None, requirement=None, delivery_line=None, kind=None):
    """The stock ledger, newest first (owners and logistics). A queryset: paginate, then call transaction_item."""
    _project_role(user, project, "inventory.history")
    qs = InventoryTxn.objects.filter(project=project).select_related(
        "material", "requirement__task", "delivery_line__delivery"
    )
    if material:
        qs = qs.filter(material_id=material)
    if requirement:
        qs = qs.filter(requirement_id=requirement)
    if delivery_line:
        qs = qs.filter(delivery_line_id=delivery_line)
    if kind:
        qs = qs.filter(kind=kind)
    return qs.order_by("-id")


def transaction_item(t: InventoryTxn) -> dict:
    return {
        "id": t.pk,
        "at": t.at.isoformat(),
        "kind": t.kind,
        "material": {"id": str(t.material_id), "code": t.material.code, "unit": t.material.unit},
        "on_hand_delta": text(t.on_hand_delta),
        "reserved_delta": text(t.reserved_delta),
        "issued_delta": text(t.issued_delta),
        "requirement": (
            {"id": str(t.requirement_id), "task": {"id": str(t.requirement.task_id), "title": t.requirement.task.title}}
            if t.requirement_id
            else None
        ),
        "delivery_line": (
            {"id": str(t.delivery_line_id), "delivery_reference": t.delivery_line.delivery.reference}
            if t.delivery_line_id
            else None
        ),
        "reason": t.reason,
        "actor": t.actor_name,
        "via_assistant": t.ai_proposal is not None,
    }


# --- suppliers and deliveries (owners and logistics only) ---------------------------------------------------------


def suppliers(user, project: Project) -> list:
    _project_role(user, project, "commercial.view")
    return [
        {"id": str(s.pk), "name": s.name, "created_at": s.created_at.isoformat()}
        for s in Supplier.objects.filter(project=project).order_by("name")
    ]


def line_status(line: DeliveryLine) -> str:
    if line.received_quantity >= line.ordered_quantity:
        return "received"
    if line.closed_at is not None:
        return "closed"
    return "partially_received" if line.received_quantity > 0 else "open"


def line_overdue(line: DeliveryLine) -> bool:
    return line.remaining > 0 and line.expected_date < readiness.today()


def line_item(line: DeliveryLine) -> dict:
    return {
        "id": str(line.pk),
        "material": {"id": str(line.material_id), "code": line.material.code, "name": line.material.name,
                     "unit": line.material.unit},
        "ordered": text(line.ordered_quantity),
        "received": text(line.received_quantity),
        "remaining": text(line.remaining),
        "expected_date": line.expected_date.isoformat(),
        "overdue": line_overdue(line),
        "status": line_status(line),
        "unit_price": money(line.unit_price),
        "currency": settings.LOGISTICS_CURRENCY,
        "closed_at": line.closed_at.isoformat() if line.closed_at else None,
        "close_reason": line.close_reason,
        "last_received_at": line.last_received_at.isoformat() if line.last_received_at else None,
        "row_version": line.row_version,
    }  # fmt: skip


def delivery_brief(d: Delivery) -> dict:
    return {"id": str(d.pk), "reference": d.reference, "supplier": {"id": str(d.supplier_id), "name": d.supplier.name}}


def delivery_item(d: Delivery) -> dict:
    lines = list(d.lines.all())
    priced = [ln for ln in lines if ln.unit_price is not None]
    statuses = {line_status(ln) for ln in lines}
    if statuses <= {"received"}:
        status = "received"
    elif statuses <= {"received", "closed"}:
        status = "closed"
    elif statuses & {"received", "partially_received", "closed"}:
        status = "partially_received"
    else:
        status = "open"
    return delivery_brief(d) | {
        "note": d.note,
        "created_at": d.created_at.isoformat(),
        "status": status,
        "overdue": any(line_overdue(ln) for ln in lines),
        "value": money(sum((ln.unit_price * ln.ordered_quantity for ln in priced), start=0)) if priced else None,
        "currency": settings.LOGISTICS_CURRENCY,
        "lines": [line_item(ln) for ln in lines],
    }


def deliveries(user, project: Project, *, open_only=False, overdue_only=False) -> list:
    _project_role(user, project, "commercial.view")
    qs = (
        Delivery.objects.filter(project=project)
        .select_related("supplier")
        .prefetch_related("lines__material")
        .order_by("-created_at")
    )
    items = [delivery_item(d) for d in qs]
    if open_only:
        items = [i for i in items if i["status"] in ("open", "partially_received")]
    if overdue_only:
        items = [i for i in items if i["overdue"]]
    return items


def delivery_detail(user, delivery_id) -> dict:
    d = (
        Delivery.objects.select_related("supplier", "project")
        .prefetch_related("lines__material")
        .filter(pk=delivery_id, project__in=access.visible_projects(user))
        .first()
    )
    if d is None:
        raise Http404
    access.require(user, d.project, "commercial.view")
    return delivery_item(d)


def line_for_change(user, line_id) -> DeliveryLine:
    """The delivery line for an edit (404 outside the caller's projects)."""
    line = (
        DeliveryLine.objects.select_related("project")
        .filter(pk=line_id, project__in=access.visible_projects(user))
        .first()
    )
    if line is None:
        raise Http404
    return line


# --- requirements and readiness ----------------------------------------------------------------------------------


def task_brief(task: Task, snap) -> dict:
    """What anyone allowed to see a task's materials sees of the task: no instructions, no history."""
    obj = task.bim_object
    return {
        "id": str(task.pk),
        "title": task.title,
        "status": task.status,
        "priority": task.priority,
        "deadline": task.deadline.isoformat() if task.deadline else None,
        "overdue": is_overdue(task),
        "assignee": task.assignee.username if task.assignee else None,
        "element": {
            "model": {"id": str(obj.model_id), "name": obj.model.name},
            "global_id": obj.global_id,
            "ifc_class": obj.ifc_class,
            "name": snap.name if snap else None,
            "storey": snap.storey_name if snap else None,
            "status": obj.status,
            "needs_review": obj.needs_review,
        },
    }


def requirement_item(r: TaskMaterialRequirement, estimate, figures, worker: bool) -> dict:
    m = r.material
    item = {
        "id": str(r.pk),
        "material": {"code": m.code, "name": m.name, "unit": m.unit},
        "required": text(r.required_quantity),
        "reserved": text(r.reserved_quantity),
        "issued": text(r.issued_quantity),
        "missing": text(r.missing),
        "status": r.status,
        "note": r.note,
        "review_comment": r.review_comment,  # shared operational note
        # An estimate, never a commitment: only a reservation commits stock.
        "estimate": estimate,
    }
    if not worker:
        item["material"] |= {"id": str(m.pk), "archived": m.archived_at is not None}
        item |= {
            "available": figures[m.pk]["available"] if figures else None,
            "reviewed_by": r.reviewed_by.username if r.reviewed_by else None,
            "reviewed_at": r.reviewed_at.isoformat() if r.reviewed_at else None,
            "row_version": r.row_version,
            "created_at": r.created_at.isoformat(),
            "updated_at": r.updated_at.isoformat(),
        }
    return item


def _materials_of(tasks, worker: bool) -> list[dict]:
    """[{task, readiness, materials_not_required, requirements}] for annotated tasks."""
    tasks = list(tasks)
    reqs = (
        TaskMaterialRequirement.objects.filter(task__in=tasks)
        .exclude(status=RS.CANCELLED)
        .select_related("material__balance", "reviewed_by")
        .order_by("created_at", "id")
    )
    by_task = {}
    for r in reqs:
        by_task.setdefault(r.task_id, []).append(r)
    material_ids = {r.material_id for rs in by_task.values() for r in rs}
    estimates = readiness.estimates(tasks[0].project_id, material_ids) if tasks and material_ids else {}
    figures = None
    if not worker and material_ids:
        mats = {r.material_id: r.material for rs in by_task.values() for r in rs}
        figures = readiness.stock_figures(list(mats.values()))
    snaps = element_snapshots(tasks)
    return [
        {
            "task": task_brief(t, snaps.get(t.bim_object_id)),
            "readiness": readiness.item(t),
            "materials_not_required": t.materials_not_required,
            "requirements": [requirement_item(r, estimates.get(r.pk), figures, worker) for r in by_task.get(t.pk, [])],
        }
        for t in tasks
    ]


def _tasks():
    return Task.objects.select_related("project", "bim_object__model", "assignee")


def task_materials(user, task_id) -> dict:
    """A task's requirements and readiness: owners, managers and logistics for any task of the project, a worker
    for a task assigned to them (others: 404), viewers: 403."""
    task = _tasks().filter(pk=task_id).first() if task_id else None
    if task is None:
        raise Http404
    role = task_role(user, task)
    if role != access.WORKER:
        require_for_task(user, task, "requirements.view_all")
    task = readiness.annotate(_tasks().filter(pk=task.pk)).get()
    return _materials_of([task], worker=role == access.WORKER)[0]


QUEUE_PAGE = 50


def requirement_queue(user, project: Project, *, review=None, states=None, material=None, bim_object=None,
                      missing=False, at_risk=False, reserved_on_completed=False):  # fmt: skip
    """Tasks with material requirements (owners, managers, logistics), as an annotated queryset of tasks: filter,
    paginate, then call queue_items. Open tasks only, except with reserved_on_completed (reservations still held
    by completed tasks, for Logistics to release)."""
    _project_role(user, project, "requirements.view_all")
    active = TaskMaterialRequirement.objects.filter(task=OuterRef("pk")).exclude(status=RS.CANCELLED)
    if review:
        active = active.filter(status__in=review)
    if material:
        active = active.filter(material_id=material)
    if missing:
        active = active.filter(required_quantity__gt=F("reserved_quantity") + F("issued_quantity"))
    if reserved_on_completed:
        qs = (
            _tasks()
            .filter(project=project, status=Task.Status.COMPLETED)
            .filter(Exists(active.filter(reserved_quantity__gt=0)))
        )
    else:
        qs = _tasks().filter(project=project).exclude(status=Task.Status.COMPLETED).filter(Exists(active))
    if bim_object:
        qs = qs.filter(bim_object_id=bim_object)
    qs = readiness.annotate(qs)
    if states:
        qs = qs.filter(readiness_state__in=states)
    if at_risk:
        qs = qs.filter(readiness_at_risk=True)
    return qs.order_by("deadline", "created_at", "id")


def queue_items(tasks) -> list:
    return _materials_of(tasks, worker=False)


def logistics_summary(user, project: Project) -> dict:
    """The Logistics overview (owners and logistics)."""
    _project_role(user, project, "commercial.view")
    mats = list(Material.objects.filter(project=project, archived_at__isnull=True).select_related("balance"))
    figures = readiness.stock_figures(mats)
    reqs = TaskMaterialRequirement.objects.filter(project=project).exclude(status=RS.CANCELLED)
    open_reqs = reqs.exclude(task__status=Task.Status.COMPLETED)
    lines = DeliveryLine.objects.filter(project=project, closed_at__isnull=True).select_related("material")
    open_lines = [ln for ln in lines if ln.remaining > 0]
    # Exists, not a join + distinct(): counts() selects (state, at_risk), which DISTINCT would collapse.
    with_requirements = Exists(TaskMaterialRequirement.objects.filter(task=OuterRef("pk")))
    tasks = readiness.counts(Task.objects.filter(project=project).filter(with_requirements))
    return {
        "materials": len(mats),
        "shortages": sum(1 for f in figures.values() if f["shortage"] != "0"),
        "pending_reviews": open_reqs.filter(status=RS.PENDING_REVIEW).count(),
        "changes_requested": open_reqs.filter(status=RS.CHANGES_REQUESTED).count(),
        "incoming_lines": len(open_lines),
        "overdue_lines": sum(1 for ln in open_lines if line_overdue(ln)),
        "tasks": tasks,
        "reservations_on_completed_tasks": reqs.filter(
            task__status=Task.Status.COMPLETED, reserved_quantity__gt=0
        ).count(),
    }


def ensure_kind(value):
    if value and value not in InventoryTxn.Kind.values:
        raise LogisticsError(400, "invalid_kind", f"kind: one of {', '.join(InventoryTxn.Kind.values)}.")
    return value


# --- Excel imports (owners and logistics only) ----------------------------------------------------------------------


def import_item(imp: MaterialImport, detail: bool = False) -> dict:
    from .importer import effective_status

    item = {
        "id": str(imp.pk),
        "file_name": imp.file_name,
        "size_bytes": imp.size_bytes,
        "status": effective_status(imp),
        "summary": imp.summary,
        "created_by": imp.created_by_name,
        "created_at": imp.created_at.isoformat(),
        "expires_at": imp.expires_at.isoformat(),
        "applied_by": imp.applied_by.username if imp.applied_by else None,
        "applied_at": imp.applied_at.isoformat() if imp.applied_at else None,
        # What a confirmation must name: the server applies its own stored rows, never rows from the client.
        "digest": imp.digest,
    }
    if detail:
        item |= {"errors": imp.errors, "warnings": imp.warnings, "rows": imp.rows,
                 "currency": settings.LOGISTICS_CURRENCY}  # fmt: skip
    return item


def imports(user, project: Project):
    """Import history, newest first. A queryset: paginate, then call import_item."""
    _project_role(user, project, "imports.manage")
    return MaterialImport.objects.filter(project=project).select_related("applied_by").order_by("-created_at", "id")


def import_detail(user, import_id) -> dict:
    imp = (
        MaterialImport.objects.select_related("project", "applied_by")
        .filter(pk=import_id, project__in=access.visible_projects(user))
        .first()
    )
    if imp is None:
        raise Http404
    access.require(user, imp.project, "imports.manage")
    return import_item(imp, detail=True)

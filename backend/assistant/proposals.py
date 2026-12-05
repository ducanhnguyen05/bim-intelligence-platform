"""Operations the assistant prepares and the user confirms (v0.5.0 CP3, ADR-005 §9).

Three kinds, each validated here against the platform's own rules and executed only by the platform's own service:

  kind              tool                    roles (capability)                       service on confirmation
  create_task       propose_create_task     owner, manager (tasks.manage)            tasks.services.create_task
  update_task       propose_update_task     owner, manager: fields and status;       tasks.services.update_task,
                                            worker: status (+comment), own tasks     tasks.services.change_status
  reserve_material  propose_reservation     owner, logistics (inventory.manage)      logistics.services.post_transaction

Separation of duties:
- the model may only *prepare*: a propose_* tool validates the arguments, computes the preview on the server and
  stores a pending AiProposal. Nothing else changes. There is no tool that confirms or executes;
- the user confirms one proposal with one click (POST .../confirm/): only the requesting user, only while pending
  and unexpired, never by chat text. Confirmation calls no model;
- confirm() runs in one transaction: membership lock (shared), the proposal row (FOR UPDATE), then the service's
  own locks in the documented order (projects/locks.py, step 1a). It re-checks the role, the expected row versions,
  the model version and element identity, the stock, and every business rule (the services re-check them again
  under their locks). Exactly once: the proposal row lock serializes confirmations and the decision is final
  (trigger), and a reservation also carries the proposal id as its ledger request_id.

Proposal arguments use database ids resolved by the server from conversation handles; ids from the model are never
accepted. Missing or ambiguous information is returned to the model as "needs_clarification" and no proposal is
stored, so a draft can never be confirmed.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.http import Http404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from bim.models import BimObject
from logistics import quantities, readiness
from logistics import services as logistics_services
from logistics.errors import LogisticsError
from logistics.models import Material, StockBalance, TaskMaterialRequirement
from projects import access, audit, locks
from projects.models import Project, ProjectMembership
from tasks import services as task_services
from tasks.api import scope_for
from tasks.models import Task

from . import policy
from .models import AiProposal
from .tools import Result, RunContext, clean

log = logging.getLogger(__name__)
Role = ProjectMembership.Role
Kind = AiProposal.Kind
State = AiProposal.State
RS = TaskMaterialRequirement.Status

MAX_PER_RUN = 3
LIMIT_NAMESPACE = 0x1A2  # pg_advisory_xact_lock(namespace, hashtext(user:project)) around the pending-limit check
CAPABILITY = {Kind.CREATE_TASK: "tasks.manage", Kind.RESERVE_MATERIAL: "inventory.manage"}
STALE_CODES = {"stale", "not_current_version", "element_removed", "element_needs_review", "element_changed",
               "requirement_changed", "assignment_changed", "status_changed", "access_changed"}  # fmt: skip
NOT_DONE = ("Nothing has changed yet: the user must confirm this proposal with the Confirm button on its card. "
            "Never say that it is done; say that it is waiting for their confirmation.")  # fmt: skip


def lifetime() -> timedelta:
    return timedelta(minutes=settings.AI_PROPOSAL_MINUTES)


def can_propose(role: str, kind: str) -> bool:
    if kind == Kind.UPDATE_TASK:
        return role in (Role.OWNER, Role.MANAGER, Role.WORKER)
    return access.can(role, CAPABILITY[kind])


# --- shared validation ------------------------------------------------------------------------------------------


def _element_card(obj: BimObject, version) -> dict:
    snap = obj.snapshots.filter(version=version).first() if version else None
    return {"name": snap.name if snap else None, "ifc_class": obj.ifc_class, "global_id": obj.global_id,
            "storey": snap.storey_name if snap else None, "model": obj.model.name,
            "version": version.number if version else None}  # fmt: skip


def _usable_target(obj: BimObject) -> tuple[object, object] | Result:
    """(current version, snapshot) for an element new work may be directed at, or a Result saying why not."""
    version = obj.model.current_version
    if version is None or not version.is_usable:
        return Result("refused", {"reason": "element_unavailable", "detail": "The element's model has no usable "
                                                                             "current version."})  # fmt: skip
    snap = obj.snapshots.filter(version=version).first()
    if snap is None or obj.status == BimObject.Status.REMOVED:
        return Result("refused", {"reason": "element_removed",
                                  "detail": "The element is not in the model's current version."})  # fmt: skip
    if obj.needs_review or snap.duplicate_count > 1:
        return Result("refused", {"reason": "element_needs_review", "detail": "The element's identity needs "
                                  "review: no task can be directed at it until a manager confirms it."})  # fmt: skip
    return version, snap


def _worker(ctx: RunContext, username) -> object | Result | None:
    """The worker named by username ("unassigned" or missing: None)."""
    if username in (None, "", "unassigned"):
        return None
    workers = get_user_model().objects.filter(project_memberships__project=ctx.project,
                                              project_memberships__role=Role.WORKER)  # fmt: skip
    user = workers.filter(username=username).first()
    if user is None:
        why = f"$.assignee: {clean(username, 60)!r} is not a worker of this project (only workers can be assigned)"
        return Result("invalid", {"errors": [why]})
    return user


def _date(value, path) -> date | None | Result:
    if value in (None, "", "none"):
        return None
    try:
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError
        return date.fromisoformat(value)
    except ValueError:
        return Result("invalid", {"errors": [f"{path}: a date like 2026-12-31, or none"]})


def _missing(fields: list[str], detail: str) -> Result:
    return Result("needs_clarification", {"missing": fields, "detail": detail})


# --- create_task ------------------------------------------------------------------------------------------------


def prepare_create_task(ctx: RunContext, args: dict) -> Result:
    access.require(ctx.user, ctx.project, "tasks.manage")
    pk = ctx.handles.resolve(args.get("element"), "E")
    if pk is None:
        return Result("not_found", {"detail": "Unknown element handle: find the element first."})
    obj = BimObject.objects.select_related("model__current_version").filter(pk=pk, model__project=ctx.project).first()
    if obj is None:
        return Result("not_found", {"detail": "No such element in this project."})
    target = _usable_target(obj)
    if isinstance(target, Result):
        return target
    version, snap = target
    title = clean(args.get("title"), 201) or ""
    if not title.strip():
        return _missing(["title"], "Ask the user what the task is (its title).")
    if len(title) > 200:
        return Result("invalid", {"errors": ["$.title: at most 200 characters"]})
    instructions = clean(args.get("instructions"), 10_001) or ""
    if len(instructions) > 10_000:
        return Result("invalid", {"errors": ["$.instructions: at most 10000 characters"]})
    assignee = _worker(ctx, args.get("assignee"))
    if isinstance(assignee, Result):
        return assignee
    deadline = _date(args.get("deadline"), "$.deadline")
    if isinstance(deadline, Result):
        return deadline
    priority = args.get("priority") or Task.Priority.NORMAL

    existing = list(Task.objects.filter(project=ctx.project, bim_object=obj).exclude(status=Task.Status.COMPLETED)
                    .order_by("created_at")[:5])  # fmt: skip
    if existing and not args.get("additional_task"):
        return Result("needs_clarification", {
            "missing": ["additional_task"],
            "existing_tasks": [{"task": ctx.handles.handle("T", t.pk), "title": clean(t.title, 200),
                                "status": t.status} for t in existing],
            "detail": "This element already has open tasks. Ask the user whether they want an additional task or "
                      "to update one of these. Set additional_task only after they say so.",
        })  # fmt: skip
    warnings = []
    if existing:
        warnings.append({"code": "element_has_tasks", "tasks": [t.title for t in existing]})
    if deadline and deadline < ctx.today:
        warnings.append({"code": "deadline_in_past"})
    preview = {
        "title": title,
        "element": _element_card(obj, version),
        "assignee": assignee.username if assignee else None,
        "deadline": deadline.isoformat() if deadline else None,
        "priority": priority,
        "initial_status": Task.Status.NOT_STARTED,
        "instructions": instructions or None,
        "warnings": warnings,
    }
    stored = {"version_id": str(version.pk), "global_id": snap.global_id, "bim_object_id": str(obj.pk),
              "title": title, "instructions": instructions, "assignee_id": assignee.pk if assignee else None,
              "deadline": deadline.isoformat() if deadline else None, "priority": priority}  # fmt: skip
    expected = {"model_id": str(obj.model_id), "version_id": str(version.pk), "bim_object_id": str(obj.pk)}
    return _record(ctx, Kind.CREATE_TASK, stored, preview, expected)


# --- update_task ------------------------------------------------------------------------------------------------

FIELDS = ("title", "instructions", "priority", "deadline", "assignee")


def task_by_title(ctx: RunContext, title, scope) -> tuple[str | None, Result | None]:
    """The one task in `scope` (an authorized queryset) whose title is exactly `title` (case-insensitive).

    Lets the model name the task the user named instead of searching for its handle first (CP3 demo: three searches
    used the call budget before the third proposal). Exact match only, never a search; two tasks with that title
    are ambiguous: the user is asked."""
    title = (clean(title, 200) or "").strip()
    if not title:
        return None, Result("not_found", {"detail": "Give the task: its T handle, or its exact title."})
    found = list(scope.filter(title__iexact=title).order_by("created_at").values_list("pk", flat=True)[:6])
    if not found:
        return None, Result("not_found", {"detail": f"No task titled {title!r} is visible to you. Search for it, or "
                                          "ask the user which task they mean."})  # fmt: skip
    if len(found) > 1:
        return None, Result("ambiguous", {"detail": "Several tasks have this title: ask the user which one.",
                                          "tasks": [ctx.handles.handle("T", pk) for pk in found]})  # fmt: skip
    ctx.handles.handle("T", found[0])
    return found[0], None


def prepare_update_task(ctx: RunContext, args: dict) -> Result:
    pk = ctx.handles.resolve(args.get("task"), "T")
    if pk is None and args.get("task_title"):
        try:
            _, scope = scope_for(ctx.user, ctx.project)  # a worker: own tasks only
        except PermissionDenied:
            return Result("refused", {"reason": "not_permitted", "detail": "Your role does not include tasks."})
        pk, problem = task_by_title(ctx, args["task_title"], scope)
        if problem:
            return problem
    if pk is None:
        return Result("not_found", {"detail": "Unknown task handle: find the task first, or give its exact title."})
    try:
        task, role = task_services.visible_task(ctx.user, pk)  # a worker: own tasks only (404 otherwise)
    except Http404:
        return Result("not_found", {"detail": "No such task is visible to you."})
    except PermissionDenied:
        return Result("refused", {"reason": "not_permitted", "detail": "Your role does not include tasks."})
    asked = [f for f in FIELDS if f in args]
    if role == Role.WORKER and asked:
        return Result("refused", {"reason": "not_permitted", "detail": "Workers can change only the status of their "
                                  "own tasks (with a comment where needed); title, instructions, priority, deadline "
                                  "and assignee are changed by managers."})  # fmt: skip
    fields, changes = {}, []
    if "title" in args:
        title = clean(args["title"], 201) or ""
        if not title.strip() or len(title) > 200:
            return Result("invalid", {"errors": ["$.title: 1-200 characters"]})
        fields["title"] = title
    if "instructions" in args:
        fields["instructions"] = clean(args["instructions"], 10_000) or ""
    if "priority" in args:
        fields["priority"] = args["priority"]
    if "deadline" in args:
        d = _date(args["deadline"], "$.deadline")
        if isinstance(d, Result):
            return d
        fields["deadline"] = d
    if "assignee" in args:
        who = _worker(ctx, args["assignee"])
        if isinstance(who, Result):
            return who
        fields["assignee_id"] = who.pk if who else None
        new_name = who.username if who else None
    for name, value in fields.items():
        if name == "assignee_id":
            if value != task.assignee_id:
                changes.append({"field": "assignee", "from": task.assignee.username if task.assignee else None,
                                "to": new_name})  # fmt: skip
        elif value != getattr(task, name):
            old = getattr(task, name)
            changes.append({"field": name, "from": old.isoformat() if isinstance(old, date) else old,
                            "to": value.isoformat() if isinstance(value, date) else value})  # fmt: skip
    fields = {k: v for k, v in fields.items() if any(c["field"] == ("assignee" if k == "assignee_id" else k)
                                                       for c in changes)}  # fmt: skip
    status, comment = args.get("status"), (clean(args.get("comment"), 2000) or "").strip()
    if status is not None and status != task.status:
        if status not in task_services.TRANSITIONS.get(task.status, ()):
            return Result("invalid", {"errors": [f"$.status: a {task.status} task cannot become {status}"]})
        if (status == Task.Status.BLOCKED or task.status == Task.Status.COMPLETED) and not comment:
            why = "what is blocking the task" if status == Task.Status.BLOCKED else "why the task is reopened"
            return _missing(["comment"], f"This status change needs a comment: ask the user {why}. Do not write "
                                         "the comment yourself.")  # fmt: skip
        changes.append({"field": "status", "from": task.status, "to": status})
    else:
        status = None
    if fields and role not in (Role.OWNER, Role.MANAGER):
        return Result("refused", {"reason": "not_permitted", "detail": "Your role cannot change these fields."})
    if not changes:
        return Result("invalid", {"errors": ["no_change: the task already has these values; nothing to propose"]})
    if "assignee_id" in fields and fields["assignee_id"] is not None:
        target = _usable_target(BimObject.objects.select_related("model__current_version").get(pk=task.bim_object_id))
        if isinstance(target, Result):
            return target
    preview = {
        "task": {"title": task.title, "status": task.status, "element": task.bim_object.global_id,
                 "element_name": _element_card(task.bim_object, task.bim_object.model.current_version)["name"]},
        "changes": changes,
        "comment": comment or None,
        "warnings": [],
    }  # fmt: skip
    stored = {"task_id": str(task.pk),
              "fields": {k: (v.isoformat() if isinstance(v, date) else v) for k, v in fields.items()},
              "status": status, "comment": comment}  # fmt: skip
    expected = {"task_row_version": task.row_version, "assignee_id": task.assignee_id, "status": task.status}
    return _record(ctx, Kind.UPDATE_TASK, stored, preview, expected)


# --- reserve_material -------------------------------------------------------------------------------------------


def _readiness_after(task_id, requirement_id, add: Decimal) -> str:
    """The task's material readiness if this reservation commits (the rules of logistics.readiness.annotate)."""
    reqs = list(TaskMaterialRequirement.objects.filter(task_id=task_id).exclude(status=RS.CANCELLED))
    if not reqs:
        return "not_defined"
    if any(r.status != RS.APPROVED for r in reqs):
        return "awaiting_review"
    covered = {r.pk: r.reserved_quantity + r.issued_quantity + (add if r.pk == requirement_id else 0) for r in reqs}
    if all(covered[r.pk] >= r.required_quantity for r in reqs):
        return "ready"
    return "partial" if any(covered[r.pk] > 0 for r in reqs) else "not_ready"


def prepare_reservation(ctx: RunContext, args: dict) -> Result:
    access.require(ctx.user, ctx.project, "inventory.manage")
    task_pk = ctx.handles.resolve(args.get("task"), "T")
    if task_pk is None and args.get("task_title"):
        # The tasks Logistics works with: those with an active material requirement (as in get_material_risks).
        with_requirements = Task.objects.filter(
            project=ctx.project,
            pk__in=TaskMaterialRequirement.objects.exclude(status=RS.CANCELLED).values("task_id"),
        )
        task_pk, problem = task_by_title(ctx, args["task_title"], with_requirements)
        if problem:
            return problem
    if task_pk is None:
        return Result("not_found", {"detail": "Unknown task handle: find the task first (get_material_risks), or "
                                    "give its exact title."})  # fmt: skip
    tasks = Task.objects.select_related("bim_object__model__current_version")
    task = tasks.filter(pk=task_pk, project=ctx.project).first()
    if task is None:
        return Result("not_found", {"detail": "No such task in this project."})
    reqs = TaskMaterialRequirement.objects.filter(task=task).exclude(status=RS.CANCELLED).select_related("material")
    material_pk = ctx.handles.resolve(args["material"], "M") if args.get("material") else None
    if args.get("material") and material_pk is None:
        return Result("not_found", {"detail": "Unknown material handle."})
    if material_pk is None and (code := (args.get("material_code") or "").strip().upper()):
        material_pk = Material.objects.filter(project=ctx.project, code=code).values_list("pk", flat=True).first()
        if material_pk is None:
            return Result("not_found", {"detail": f"No material with code {clean(code, 64)} in this project."})
    candidates = [r for r in reqs if material_pk is None or str(r.material_id) == str(material_pk)]
    listing = [{"material": ctx.handles.handle("M", r.material_id), "code": r.material.code,
                "missing": quantities.text(r.required_quantity - r.reserved_quantity - r.issued_quantity),
                "unit": r.material.unit, "review_status": r.status} for r in reqs]  # fmt: skip
    if not candidates:
        return Result("not_found", {"detail": "The task has no active requirement for this material.",
                                    "requirements": listing})  # fmt: skip
    if len(candidates) > 1:
        detail = "The task needs several materials: ask the user which one."
        return Result("needs_clarification", {"missing": ["material"], "requirements": listing, "detail": detail})
    req = candidates[0]
    if "quantity" not in args or args["quantity"] in (None, ""):
        return _missing(["quantity"], "Ask the user how much to reserve. Do not choose the quantity yourself.")
    material = req.material
    try:
        q = quantities.quantity(str(args["quantity"]), material.unit)
    except LogisticsError as e:
        return Result("invalid", {"errors": [f"$.quantity: {e.detail}"]})
    if req.status != RS.APPROVED:
        return Result("refused", {"reason": "not_approved", "detail": "Only an approved requirement can have stock "
                                  f"reserved; this one is {req.status}."})  # fmt: skip
    if task.status == Task.Status.COMPLETED:
        return Result("refused", {"reason": "task_completed", "detail": "The task is completed."})
    if problem := task_services.element_problem(task.bim_object):
        return Result("refused", {"reason": problem.code, "detail": problem.detail})
    missing = req.required_quantity - req.reserved_quantity - req.issued_quantity
    balance = StockBalance.objects.get(material=material)
    if q > missing:
        return Result("invalid", {"errors": [f"$.quantity: only {quantities.text(missing)} {material.unit} are still "
                                             "missing for this requirement"]})  # fmt: skip
    if q > balance.available:
        return Result("refused", {"reason": "insufficient_stock", "available": quantities.text(balance.available),
                                  "unit": material.unit, "detail": "Not enough available stock. Tell the user how much "
                                  "is available and ask whether to reserve that instead."})  # fmt: skip
    t = quantities.text
    state_now = readiness.annotate(Task.objects.filter(pk=task.pk)).values_list("readiness_state", flat=True).get()
    preview = {
        "task": {"title": task.title, "status": task.status},
        "requirement": {"code": material.code, "name": material.name, "unit": material.unit,
                        "required": t(req.required_quantity), "reserved": [t(req.reserved_quantity),
                                                                          t(req.reserved_quantity + q)],
                        "issued": t(req.issued_quantity), "missing": [t(missing), t(missing - q)]},
        "quantity": t(q),
        "stock": {"on_hand": [t(balance.on_hand), t(balance.on_hand)],
                  "reserved": [t(balance.reserved), t(balance.reserved + q)],
                  "available": [t(balance.available), t(balance.available - q)]},
        "readiness": [state_now, _readiness_after(task.pk, req.pk, q)],
        "note": "subject_to_final_checks",
        "warnings": [],
    }  # fmt: skip
    stored = {"requirement_id": str(req.pk), "task_id": str(task.pk), "material_id": str(material.pk),
              "quantity": t(q)}  # fmt: skip
    expected = {"requirement_row_version": req.row_version}
    return _record(ctx, Kind.RESERVE_MATERIAL, stored, preview, expected)


# --- recording --------------------------------------------------------------------------------------------------


def _summary(kind: str, preview: dict) -> dict:
    """What the model is told about the stored proposal (it already chose these values)."""
    if kind == Kind.CREATE_TASK:
        return {k: preview[k] for k in ("title", "assignee", "deadline", "priority")} | {
            "element": preview["element"]["name"], "warnings": [w["code"] for w in preview["warnings"]]}  # fmt: skip
    if kind == Kind.UPDATE_TASK:
        return {"task": preview["task"]["title"], "changes": preview["changes"]}
    return {"task": preview["task"]["title"], "material": preview["requirement"]["code"],
            "quantity": preview["quantity"], "unit": preview["requirement"]["unit"]}  # fmt: skip


def _record(ctx: RunContext, kind: str, stored: dict, preview: dict, expected: dict) -> Result:
    if ctx.run_id is None:  # only inside an assistant run
        return Result("refused", {"detail": "Proposals are made only while answering a question."})
    if len(ctx.proposals) >= MAX_PER_RUN:
        return Result("refused", {"reason": "proposal_limit", "detail": f"At most {MAX_PER_RUN} proposals per "
                                  "question. Tell the user which ones you prepared and ask them to send the rest in "
                                  "another message."})  # fmt: skip
    if ctx.provenance:  # CP3.1: where each value came from, shown on the card and kept with the proposal
        preview = {**preview, "provenance": dict(ctx.provenance)}
    now = timezone.now()
    with transaction.atomic():
        with connection.cursor() as c:  # serializes the limit check of one user in one project
            c.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))",
                      [LIMIT_NAMESPACE, f"{ctx.user.pk}:{ctx.project.pk}"])  # fmt: skip
        pending = AiProposal.objects.filter(project=ctx.project, user=ctx.user, state=State.PENDING, expires_at__gt=now)
        same = pending.filter(kind=kind, args=stored).first()
        if same is not None:  # an identical proposal is already waiting: never a second one
            if same.pk not in ctx.proposals:
                ctx.proposals.append(same.pk)
            return Result("proposed", {"proposal": same.sequence, "already_pending": True,
                                       "summary": _summary(kind, same.preview), "note": NOT_DONE})  # fmt: skip
        if pending.count() >= settings.AI_MAX_PENDING_PROPOSALS:
            return Result("refused", {"reason": "pending_limit", "detail": "Too many proposals are waiting for the "
                                      "user's decision. Ask them to confirm or reject those first."})  # fmt: skip
        p = AiProposal.objects.create(
            project=ctx.project, user=ctx.user, role=ctx.role, kind=kind, args=stored, preview=preview,
            expected=expected, run_id=ctx.run_id, run_ref=ctx.run_id, sequence=len(ctx.proposals) + 1,
            provider=ctx.provider.name if ctx.provider else "", model=ctx.provider.model if ctx.provider else "",
            created_at=now, expires_at=now + lifetime(),
        )  # fmt: skip
    ctx.proposals.append(p.pk)
    return Result("proposed", {"proposal": p.sequence, "summary": _summary(kind, preview), "note": NOT_DONE})


def abandon_run(run_id, code: str = "run_incomplete") -> None:
    """Proposals that are never shown, so they can never be confirmed: the run failed after making them
    (`run_incomplete`), or its answer refused the request (`answer_refused`; a card must not contradict the answer)."""
    now = timezone.now()
    for p in AiProposal.objects.filter(run_ref=run_id, state=State.PENDING):
        AiProposal.objects.filter(pk=p.pk, state=State.PENDING).update(state=State.FAILED, decided_at=now,
                                                                       failure_code=code)  # fmt: skip


# --- cards ------------------------------------------------------------------------------------------------------


def card(p: AiProposal, now=None) -> dict:
    now = now or timezone.now()
    state = p.state
    if state == State.PENDING and p.expires_at <= now:
        state = State.EXPIRED
    return {
        "id": str(p.pk),
        "kind": p.kind,
        "state": state,
        "sequence": p.sequence,
        "created_at": p.created_at.isoformat(),
        "expires_at": p.expires_at.isoformat(),
        "seconds_left": max(0, int((p.expires_at - now).total_seconds())) if state == State.PENDING else 0,
        "preview": p.preview,
        "result": p.result or None,
        "failure_code": p.failure_code or None,
        "stale": p.failure_code in STALE_CODES,
        "decided_at": p.decided_at.isoformat() if p.decided_at else None,
    }


def has_pending(user, project: Project) -> bool:
    """Whether the user has a proposal here waiting for a decision (routing a chat "yes", CP3.1)."""
    return AiProposal.objects.filter(project=project, user=user, state=State.PENDING,
                                     expires_at__gt=timezone.now()).exists()  # fmt: skip


def cards_for_run(user, run_id) -> list[dict]:
    return [card(p) for p in AiProposal.objects.filter(run_ref=run_id, user=user).order_by("sequence")]


# --- the user's decisions ---------------------------------------------------------------------------------------


class ProposalError(Exception):
    def __init__(self, status: int, code: str, detail: str, proposal: AiProposal | None = None):
        super().__init__(code)
        self.status, self.code, self.detail, self.proposal = status, code, detail, proposal

    def body(self) -> dict:
        out = {"code": self.code, "detail": self.detail}
        if self.proposal is not None:
            out["proposal"] = card(self.proposal)
        return out


def _own(user, proposal_id) -> AiProposal:
    """The caller's own proposal in a project they are a member of; anything else is 404 (never reveal it)."""
    p = AiProposal.objects.filter(pk=proposal_id, user=user).select_related("project").first()
    if p is None or access.role_in(user, p.project) is None:
        raise Http404
    return p


def _decide(p: AiProposal, state: str, user, *, result=None, code="") -> AiProposal:
    """Record a decision on a pending proposal whose row the caller has locked."""
    p.state, p.decided_at, p.decided_by = state, timezone.now(), user
    p.result, p.failure_code = result or {}, code
    p.save(update_fields=["state", "decided_at", "decided_by", "result", "failure_code"])
    return p


def pending_for(user, project: Project) -> list[dict]:
    """The caller's pending proposals in this project that their current role may still decide (page reload)."""
    role = access.role_in(user, project)
    if role is None:
        raise Http404
    now = timezone.now()
    out = []
    for p in AiProposal.objects.filter(project=project, user=user, state=State.PENDING).order_by("created_at"):
        if p.expires_at <= now:
            _expire(p.pk)
            continue
        if p.role != role or not can_propose(role, p.kind):
            continue  # the role changed: not shown, and confirmation will refuse it
        out.append(card(p, now))
    return out


def _expire(pk) -> None:
    with transaction.atomic():
        p = AiProposal.objects.select_for_update().filter(pk=pk).first()
        if p is not None and p.state == State.PENDING and p.expires_at <= timezone.now():
            _decide(p, State.EXPIRED, None)


def detail(user, proposal_id) -> dict:
    p = _own(user, proposal_id)
    if p.state == State.PENDING and p.expires_at <= timezone.now():
        _expire(p.pk)
        p.refresh_from_db()
    return card(p)


def reject(user, proposal_id) -> dict:
    p = _own(user, proposal_id)
    with transaction.atomic():
        p = AiProposal.objects.select_for_update().get(pk=p.pk)
        if p.state == State.PENDING and p.expires_at <= timezone.now():
            _decide(p, State.EXPIRED, None)
        elif p.state == State.PENDING:
            _decide(p, State.REJECTED, user)
            return card(p)
    if p.state == State.REJECTED:
        return card(p)  # repeated: the same decision
    raise ProposalError(409, f"proposal_{p.state}", f"This proposal is already {p.state}.", p)


def confirm(user, proposal_id) -> tuple[dict, bool]:
    """Execute one pending proposal for its requesting user. Returns (card, executed now). Raises ProposalError."""
    p = _own(user, proposal_id)
    project = p.project
    outcome: ProposalError | None = None
    with transaction.atomic():
        locks.membership(project.pk, shared=True)  # 1: a role change or removal waits for, or precedes, this
        p = AiProposal.objects.select_for_update().get(pk=p.pk)  # 1a: one decision per proposal
        if p.state == State.CONFIRMED:
            return card(p), False  # a repeated confirmation: the committed result, never a second execution
        if p.state != State.PENDING:
            raise ProposalError(409, f"proposal_{p.state}", f"This proposal is {p.state}; ask again.", p)
        if p.expires_at <= timezone.now():
            _decide(p, State.EXPIRED, None)
            outcome = ProposalError(409, "proposal_expired", "This proposal expired; ask again.", p)
        else:
            role = access.role_in(user, project)
            if role is None:
                _decide(p, State.FAILED, user, code="access_changed")
                outcome = ProposalError(404, "not_found", "Not found.")
            elif role != p.role or not can_propose(role, p.kind):
                _decide(p, State.FAILED, user, code="access_changed")
                outcome = ProposalError(403, "access_changed", "Your role in this project changed since the "
                                        "proposal was made. Ask again.", p)  # fmt: skip
            elif not policy.decide(project).enabled:
                outcome = ProposalError(409, "ai_disabled", "The assistant was disabled for this project.", p)
            else:
                try:
                    with transaction.atomic(), audit.from_proposal(p.pk):  # a savepoint: a refusal rolls back fully
                        result = EXECUTE[p.kind](user, project, p)
                except (task_services.TaskError, LogisticsError) as e:
                    _decide(p, State.FAILED, user, code=e.code)
                    status = 409 if e.code in STALE_CODES else e.status
                    outcome = ProposalError(status, e.code, e.detail, p)
                except PermissionDenied as e:
                    _decide(p, State.FAILED, user, code="not_permitted")
                    outcome = ProposalError(403, "not_permitted", str(e.detail), p)
                except Http404:
                    _decide(p, State.FAILED, user, code="not_found")
                    outcome = ProposalError(409, "target_not_found", "The target is no longer available.", p)
                else:
                    _decide(p, State.CONFIRMED, user, result=result)
    if outcome is not None:
        raise outcome
    return card(p), True


# --- execution: the platform's own services ---------------------------------------------------------------------


def _task_result(task: Task, proposal_id) -> dict:
    fresh = readiness.annotate(Task.objects.select_related("assignee")).get(pk=task.pk)
    return {"task": {"id": str(fresh.pk), "title": fresh.title, "status": fresh.status, "priority": fresh.priority,
                     "deadline": fresh.deadline.isoformat() if fresh.deadline else None,
                     "assignee": fresh.assignee.username if fresh.assignee else None,
                     "row_version": fresh.row_version, "material_readiness": fresh.readiness_state},
            "events": list(fresh.events.filter(ai_proposal=proposal_id).order_by("id")
                           .values_list("id", flat=True))}  # fmt: skip


def _exec_create(user, project, p: AiProposal) -> dict:
    a, e = p.args, p.expected
    task = task_services.create_task(
        user, project, version_id=a["version_id"], global_id=a["global_id"], title=a["title"],
        instructions=a["instructions"], assignee_id=a["assignee_id"],
        deadline=date.fromisoformat(a["deadline"]) if a["deadline"] else None, priority=a["priority"],
    )  # fmt: skip
    if str(task.bim_object_id) != e["bim_object_id"]:  # the GlobalId now names another element: never on a guess
        raise task_services.TaskError(409, "element_changed", "The element's identity changed. Ask again.")
    return _task_result(task, p.pk)


def _exec_update(user, project, p: AiProposal) -> dict:
    a, e = p.args, p.expected
    task = Task.objects.filter(pk=a["task_id"], project=project).first()
    if task is None:
        raise Http404
    if task.row_version != e["task_row_version"]:
        raise task_services.TaskError(409, "stale", "The task was changed after the proposal was made. Ask again.")
    fields = dict(a["fields"])
    if "deadline" in fields:
        fields["deadline"] = date.fromisoformat(fields["deadline"]) if fields["deadline"] else None
    if fields:
        task = task_services.update_task(user, task.pk, e["task_row_version"], fields)
    if a["status"]:
        task = task_services.change_status(user, task.pk, task.row_version, a["status"], a["comment"])
    return _task_result(task, p.pk)


def _exec_reserve(user, project, p: AiProposal) -> dict:
    a, e = p.args, p.expected
    txn, replayed = logistics_services.post_transaction(
        user, project, kind="reserve", quantity=a["quantity"], request_id=str(p.pk),
        requirement_id=a["requirement_id"], row_version=e["requirement_row_version"],
        reason="Reserved from a confirmed assistant proposal",
    )  # fmt: skip
    req = TaskMaterialRequirement.objects.select_related("material").get(pk=a["requirement_id"])
    bal = StockBalance.objects.get(material_id=req.material_id)
    state = readiness.annotate(Task.objects.filter(pk=req.task_id)).values_list("readiness_state", flat=True).get()
    t = quantities.text
    return {"txn": str(txn.pk), "replayed": replayed,
            "requirement": {"reserved": t(req.reserved_quantity), "issued": t(req.issued_quantity),
                            "missing": t(req.required_quantity - req.reserved_quantity - req.issued_quantity),
                            "row_version": req.row_version},
            "stock": {"on_hand": t(bal.on_hand), "reserved": t(bal.reserved), "available": t(bal.available)},
            "readiness": state, "task_id": a["task_id"]}  # fmt: skip


EXECUTE = {Kind.CREATE_TASK: _exec_create, Kind.UPDATE_TASK: _exec_update, Kind.RESERVE_MATERIAL: _exec_reserve}


# --- retention ---------------------------------------------------------------------------------------------------


def purge(now=None) -> dict:
    """Retention (ADR-005 §9): expire overdue pending proposals; delete rejected and expired ones after
    AI_PROPOSAL_CLOSED_RETENTION_DAYS (7) and failed ones after AI_RUN_RETENTION_DAYS (90). Confirmed proposals are
    kept: they are the audit counterpart of the task history and the ledger."""
    now = now or timezone.now()
    expired = 0
    for pk in AiProposal.objects.filter(state=State.PENDING, expires_at__lte=now).values_list("pk", flat=True):
        _expire(pk)
        expired += 1
    closed = now - timedelta(days=settings.AI_PROPOSAL_CLOSED_RETENTION_DAYS)
    failed = now - timedelta(days=settings.AI_RUN_RETENTION_DAYS)
    n_closed, _ = AiProposal.objects.filter(state__in=[State.REJECTED, State.EXPIRED], decided_at__lt=closed).delete()
    n_failed, _ = AiProposal.objects.filter(state=State.FAILED, decided_at__lt=failed).delete()
    return {"expired": expired, "deleted_closed": n_closed, "deleted_failed": n_failed}

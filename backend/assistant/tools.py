"""The assistant's read tools and the role registry (ADR-005).

Every tool:
- takes no user, role or project argument: those come from the authenticated session and the URL;
- runs through the platform's existing scoped queries (tasks.api.scope_for/apply_filters, logistics.readiness,
  logistics.queries.task_materials, tasks.read), so it can see exactly what the same user sees in the interface;
- filters and aggregates in the database, never by asking the model to filter long lists;
- returns an allowlisted, size-capped result with accurate totals and truncation metadata;
- refers to objects by conversation handles (T task, E element, B model), never by database ids.

Role registry (a role never even sees the schema of a tool it cannot use; the approved matrix of ADR-005):
  tool                      owner  manager  logistics  worker     viewer
  search_elements             x      x         x          x          x
  get_element                 x      x         x          x          x     linked tasks: owner/manager all,
                                                                           worker own, others none
  search_tasks                x      x         -          own        -
  get_task                    x      x       brief+mat    own        -
  get_project_summary         x      x         x          own        models
  search_materials            x      x         x          -          -
  get_material_risks          x      x         x          -          -
  get_incoming_deliveries     x      -         x          -          -     (suppliers, delivery references)
  list_assignable_workers     x      x         -          -          -
Facility managers and technicians (v0.6.0) have the viewer's tools: IFC data only, no tasks, logistics or service data.
Prices and delivery values are never returned by any tool, for any role.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from django.db.models import Count, Q
from django.http import Http404
from rest_framework.exceptions import ParseError, PermissionDenied

from bim.models import BimObject, ElementSnapshot
from logistics import queries as logistics_queries
from logistics import readiness
from logistics.models import Material
from projects import access
from projects.models import IfcModel, ModelVersion, Project, ProjectMembership
from tasks import read as task_read
from tasks import services as task_services
from tasks.api import apply_filters, scope_for
from tasks.models import Task

from . import terms
from .handles import HandleLimit, Handles, pattern_for
from .schema import relax, validate

log = logging.getLogger(__name__)
Role = ProjectMembership.Role
SERVICE_ROLES = (Role.FACILITY_MANAGER, Role.TECHNICIAN)

MAX_RESULT_BYTES = 6000  # per tool result, serialized
DEFAULT_LIMIT, MAX_LIMIT, MAX_PAGE = 20, 50, 10
READINESS_NOTE = (
    "material_readiness covers reserved and issued materials only; physical installation readiness "
    "(site conditions, preceding work) is not tracked by the platform."
)
# What each material readiness state means (CP3: CP2 read not_defined as "not waiting for materials"). Results
# carry the meanings of the states they contain, so the model reads them next to the data.
READINESS_MEANING = {
    "not_defined": "no material requirements recorded yet: whether materials are missing is UNKNOWN (never say the "
    "task is not waiting for materials)",
    "not_required": "a manager recorded that the task needs no materials",
    "awaiting_review": "requirements recorded, waiting for logistics review: not yet approved",
    "not_ready": "approved requirements, none of them reserved or issued yet: materials are missing",
    "partial": "some required quantities are reserved or issued, others are still missing",
    "ready": "every approved requirement is fully reserved or issued",
}


def readiness_legend(states) -> dict:
    """The meanings of the given readiness states, plus the installation-readiness note."""
    present = [s for s in readiness.STATES if s in set(states)]
    return {"meaning": {s: READINESS_MEANING[s] for s in present}, "note": READINESS_NOTE}


def _states(rows: list[dict]) -> list[str]:
    return [r["material_readiness"]["state"] for r in rows if r.get("material_readiness")]


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean(text, limit: int) -> str | None:
    """User-entered text as data: control characters removed, length capped."""
    if text is None:
        return None
    text = _CONTROL.sub(" ", str(text)).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass
class RunContext:
    user: object
    project: Project
    role: str
    handles: Handles
    today: date
    _vocab: dict | None = field(default=None, repr=False)
    # CP3: set by the orchestrator for one run
    run_id: object = None
    provider: object = None  # providers.Info of the run's provider
    # CP3.1: True only inside the operational workflow (operations.py), which calls the proposal tools itself with
    # server-verified arguments. The model is never offered a proposal tool.
    operations: bool = False
    proposals: list = field(default_factory=list)  # ids of the proposals this run made
    provenance: dict | None = None  # the source of each value of the proposal being prepared (provenance.py)

    def usable_versions(self) -> list[ModelVersion]:
        models = IfcModel.objects.filter(project=self.project).select_related("current_version").order_by("name")
        return [m.current_version for m in models if m.current_version and m.current_version.is_usable]

    def vocabulary(self) -> dict:
        """IFC classes, storeys and assignable workers that exist in this project (enums for the schemas)."""
        if self._vocab is None:
            snaps = ElementSnapshot.objects.filter(
                version__in=self.usable_versions(), is_spatial=False, is_opening=False
            )
            classes = sorted(set(snaps.values_list("ifc_class", flat=True)))
            storeys = sorted({s for s in snaps.values_list("storey_name", flat=True) if s})
            workers = sorted(
                ProjectMembership.objects.filter(project=self.project, role=Role.WORKER).values_list(
                    "user__username", flat=True
                )
            )
            categories = sorted(
                {c for c in Material.objects.filter(project=self.project).values_list("category", flat=True) if c}
            )
            self._vocab = {"classes": classes[:200], "storeys": storeys[:100], "workers": workers[:200],
                           "categories": categories[:100]}  # fmt: skip
        return self._vocab


@dataclass
class Result:
    status: str  # ok, empty, truncated, not_found, ambiguous, invalid, refused, error
    data: dict
    records: int = 0

    def payload(self) -> dict:
        """What the model sees. The outcome is under "result", never "status": records have a status of their own
        (a task's status), which must not be confused with, or overwrite, the outcome of the call."""
        assert "result" not in self.data
        return {"result": self.status, **self.data}


def _enum_or_string(values: list[str], limit: int = 100) -> dict:
    return {"type": "string", "enum": values} if values else {"type": "string", "maxLength": limit}


def _paging() -> dict:
    return {
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "description": f"default {DEFAULT_LIMIT}"},
        "page": {"type": "integer", "minimum": 1, "maximum": MAX_PAGE},
    }


def _object(props: dict, required=()) -> dict:
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


def _page(args) -> tuple[int, int]:
    return args.get("limit") or DEFAULT_LIMIT, args.get("page") or 1


def _bounded(items: list[dict], total: int, offset: int, extra: dict | None = None) -> Result:
    """Fit the items into MAX_RESULT_BYTES. A shortened list says so: it is never presented as complete."""
    base = dict(extra or {})
    kept = list(items)
    while True:
        returned = len(kept)
        complete = offset + returned >= total and returned == len(items)
        data = {**base, "total": total, "returned": returned, "items": kept}
        if not complete:
            data["first_item"] = offset + 1 if returned else None
            data["note"] = (
                f"Only {returned} of {total} matching records are included. Do not describe them as all of them; "
                "use narrower filters or the next page."
            )
        if len(json.dumps(data, ensure_ascii=False).encode()) <= MAX_RESULT_BYTES or not kept:
            break
        kept.pop()
    if total == 0:
        return Result("empty", data, 0)
    return Result("ok" if complete else "truncated", data, returned)


# --- shaping -------------------------------------------------------------------------------------------------


def _identity(obj_status: str, needs_review: bool) -> str:
    if obj_status == "removed":
        return "removed_from_current_version"
    return "needs_review" if needs_review else "verified"


def _element_ref(ctx: RunContext, el: dict) -> dict:
    return {
        "element": ctx.handles.handle("E", el["bim_object_id"]),
        "global_id": el["global_id"],
        "ifc_class": el["ifc_class"],
        "name": clean(el["name"], 120),
        "storey": clean(el["storey"], 80),
        "identity": _identity(el["status"], el["needs_review"]),
    }


def _task_row(ctx: RunContext, item: dict) -> dict:
    r = item.get("readiness") or {}
    row = {
        "task": ctx.handles.handle("T", item["id"]),
        "title": clean(item["title"], 200),
        "status": item["status"],
        "priority": item["priority"],
        "deadline": item["deadline"],
        "overdue": item["overdue"],
        "assignee": (item.get("assignee") or {}).get("username"),
        "material_readiness": {
            "state": r.get("state"),
            "missing_requirements": r.get("missing_count"),
            "at_risk": r.get("at_risk"),
        },  # fmt: skip
        "element": _element_ref(ctx, item["element"]),
    }
    return row


# --- tools ---------------------------------------------------------------------------------------------------


def search_elements_schema(ctx: RunContext) -> dict:
    v = ctx.vocabulary()
    return _object({
        "query": {"type": "string", "maxLength": 100, "description": "Part of the element name, or an exact GlobalId."},
        "ifc_class": {**_enum_or_string(v["classes"]), "description": "IFC class, e.g. IFCDOOR."},
        "storey": {**_enum_or_string(v["storeys"]), "description": "Storey name exactly as in the model."},
        "model": {"type": "string", "pattern": pattern_for("B"), "description": "A B handle."},
        **_paging(),
    })  # fmt: skip


def search_elements(ctx: RunContext, args: dict) -> Result:
    versions = ctx.usable_versions()
    if args.get("model"):
        model_id = ctx.handles.resolve(args["model"], "B")
        if model_id is None:
            return Result("not_found", {"detail": "Unknown model handle."})
        versions = [v for v in versions if str(v.model_id) == model_id]
    if not versions:
        return Result("empty", {"total": 0, "returned": 0, "items": [], "detail": "No processed model is available."})
    qs = ElementSnapshot.objects.filter(version__in=versions, is_spatial=False, is_opening=False).select_related(
        "bim_object", "version__model"
    )
    if args.get("ifc_class"):
        qs = qs.filter(ifc_class=args["ifc_class"].upper())
    if args.get("storey"):
        qs = qs.filter(storey_name=args["storey"])
    read_as = None
    if q := (args.get("query") or "").strip():
        groups = terms.word_groups(q)
        read_as = terms.interpreted(groups)
        qs = qs.filter(terms.q_filter(groups, "name") | Q(global_id=q))
    qs = qs.order_by("version__model__name", "name", "global_id")
    limit, page = _page(args)
    total = qs.count()
    offset = (page - 1) * limit
    items = []
    for s in qs[offset : offset + limit]:
        obj = s.bim_object
        items.append({
            "element": ctx.handles.handle("E", obj.pk),
            "global_id": s.global_id,
            "ifc_class": s.ifc_class,
            "name": clean(s.name, 120),
            "storey": clean(s.storey_name, 80),
            "model": ctx.handles.handle("B", s.version.model_id),
            "model_name": clean(s.version.model.name, 120),
            "has_geometry": s.has_body,
            "identity": _identity(obj.status, obj.needs_review),
        })  # fmt: skip
    return _bounded(items, total, offset, {"query_read_as": read_as} if read_as else None)


def search_tasks_schema(ctx: RunContext) -> dict:
    v = ctx.vocabulary()
    handle_list = lambda p: {"type": "array", "maxItems": 50, "uniqueItems": True,  # noqa: E731
                             "items": {"type": "string", "pattern": pattern_for(p)}}  # fmt: skip
    props = {
        "status": {"type": "array", "maxItems": 4, "uniqueItems": True,
                   "items": {"type": "string", "enum": list(Task.Status.values)}},
        "open": {"type": "boolean", "description": "true: not completed (not_started, in_progress or blocked)."},
        "overdue": {"type": "boolean", "description": "true: deadline passed and not completed."},
        "deadline_before": {"type": "string", "format": "date", "description": "Deadline on or before (YYYY-MM-DD)."},
        "deadline_after": {"type": "string", "format": "date", "description": "Deadline on or after (YYYY-MM-DD)."},
        "priority": {"type": "string", "enum": list(Task.Priority.values)},
        "ifc_class": {**_enum_or_string(v["classes"]), "description": "IFC class of the task's element."},
        "storey": {**_enum_or_string(v["storeys"]), "description": "Storey of the task's element."},
        "material_readiness": {"type": "array", "maxItems": 6, "uniqueItems": True,
                               "items": {"type": "string", "enum": list(readiness.STATES)}},
        "at_risk": {"type": "boolean", "description": "true: materials not ready and the deadline is near or passed."},
        "tasks": {**handle_list("T"), "description": "Only these tasks (T handles from earlier results)."},
        "elements": {**handle_list("E"), "description": "Only tasks on these elements (E handles)."},
        "text": {"type": "string", "maxLength": 100, "description": "Words in the task title."},
        **_paging(),
    }  # fmt: skip
    if ctx.role in (Role.OWNER, Role.MANAGER):
        props["assignee"] = {**_enum_or_string([*v["workers"], "unassigned"]), "description": "Worker username."}
    elif ctx.role == Role.WORKER:  # free text: a worker's schema does not list the other members
        props["assignee"] = {"type": "string", "maxLength": 150,
                             "description": "Worker username. Only your own tasks are visible to you."}  # fmt: skip
    return _object(props)


def search_tasks(ctx: RunContext, args: dict) -> Result:
    role, qs = scope_for(ctx.user, ctx.project)
    if role == Role.WORKER and args.get("assignee") not in (None, "", ctx.user.get_username()):
        # Another person's tasks: say that the role cannot see them, never "none found".
        return Result("refused", {"reason": "not_permitted", "detail": WORKER_OTHERS})
    params: dict[str, str] = {}
    if args.get("status"):
        params["status"] = ",".join(args["status"])
    if args.get("priority"):
        params["priority"] = args["priority"]
    if args.get("storey"):
        params["storey"] = args["storey"]
    for key in ("deadline_before", "deadline_after"):
        if args.get(key):
            params[key] = args[key]
    if args.get("overdue") is True:
        params["overdue"] = "true"
    if args.get("material_readiness"):
        params["readiness"] = ",".join(args["material_readiness"])
    if args.get("at_risk") is True:
        params["at_risk"] = "true"
    qs = apply_filters(readiness.annotate(qs), params, role)
    if args.get("overdue") is False:
        qs = qs.exclude(task_read.overdue_q())
    if args.get("open") is True:
        qs = qs.exclude(status=Task.Status.COMPLETED)
    elif args.get("open") is False:
        qs = qs.filter(status=Task.Status.COMPLETED)
    if args.get("at_risk") is False:
        qs = qs.filter(readiness_at_risk=False)
    if (who := args.get("assignee")) and role in (Role.OWNER, Role.MANAGER):
        if who == "unassigned":
            qs = qs.filter(assignee__isnull=True)
        else:
            qs = qs.filter(assignee__username=who, assignee__project_memberships__project=ctx.project)
    if args.get("ifc_class"):
        qs = qs.filter(bim_object__ifc_class=args["ifc_class"].upper())
    for key, prefix, column in (("tasks", "T", "pk__in"), ("elements", "E", "bim_object_id__in")):
        if args.get(key):
            ids = [ctx.handles.resolve(h, prefix) for h in args[key]]
            if None in ids:
                return Result("invalid", {"errors": [f"$.{key}: unknown handle"]})
            qs = qs.filter(**{column: ids})
    read_as = None
    if text := (args.get("text") or "").strip():
        groups = terms.word_groups(text)
        read_as = terms.interpreted(groups)
        qs = qs.filter(terms.q_filter(groups, "title"))
    qs = qs.select_related("bim_object__model", "assignee").order_by("deadline", "-created_at", "id").distinct()
    limit, page = _page(args)
    total = qs.count()
    offset = (page - 1) * limit
    items = [_task_row(ctx, i) for i in task_read.task_items(qs[offset : offset + limit])]
    scope = WORKER_TASK_SCOPE if role == Role.WORKER else "all tasks of the project"
    extra = {"scope": scope, "today": ctx.today.isoformat(), "readiness": readiness_legend(_states(items))}
    if read_as:
        extra["text_read_as"] = read_as
    return _bounded(items, total, offset, extra)


WORKER_OTHERS = (
    "Tasks assigned to other people are not visible to your role. They may exist: do not say whether this person "
    "has any tasks."
)
WORKER_TASK_SCOPE = (
    "your own assigned tasks only: tasks of other people exist but are never in these results, "
    "so these results say nothing about them"
)


MAX_GET_TASKS = 5


def get_task_schema(ctx: RunContext) -> dict:
    return _object({
        "task": {"type": "string", "pattern": pattern_for("T"), "description": "One T handle."},
        "tasks": {"type": "array", "minItems": 1, "maxItems": MAX_GET_TASKS, "uniqueItems": True,
                  "items": {"type": "string", "pattern": pattern_for("T")},
                  "description": f"Or up to {MAX_GET_TASKS} T handles at once (instead of one call per task)."},
    })  # fmt: skip


def _history(task: Task, ctx: RunContext) -> list[dict]:
    events, _ = task_read.history(task, ctx.user, full=ctx.role != Role.WORKER)
    out = []
    for e in events[-10:]:
        changes = {}
        for name, pair in (e.get("changes") or {}).items():
            if not isinstance(pair, list | tuple) or len(pair) != 2:
                continue
            changes[name] = [
                ("(earlier assignee)" if v.get("redacted") else v.get("username")) if isinstance(v, dict) else v
                for v in pair
            ]
        out.append({"date": e["at"][:10], "kind": e["kind"], "actor": e["actor"], "changes": changes,
                    "comment": clean(e["comment"], 200) or None})  # fmt: skip
    return out


def _requirements(data: dict) -> list[dict]:
    rows = []
    for r in data.get("requirements") or []:
        m = r["material"]
        rows.append({
            "material_code": m["code"],
            "material_name": clean(m["name"], 120),
            "unit": m["unit"],
            "required": r["required"],
            "reserved": r["reserved"],
            "issued": r["issued"],
            "missing": r["missing"],
            "review_status": r["status"],
            "availability_estimate": r.get("estimate"),  # {source, date}: an estimate, never a commitment
            "note": clean(r.get("note"), 200) or None,
        })  # fmt: skip
    return rows


def get_task(ctx: RunContext, args: dict) -> Result:
    if bool(args.get("task")) == bool(args.get("tasks")):
        return Result("invalid", {"errors": ["$: give either task or tasks"]})
    if args.get("task"):
        return _get_one_task(ctx, args["task"])
    items, missing = [], []
    for h in args["tasks"]:
        r = _get_one_task(ctx, h)
        if r.status == "ok":
            r.data.pop("note_readiness", None)
            items.append(r.data)
        else:
            missing.append(h)
    data = {"total": len(items), "returned": len(items), "items": items,
            "readiness": readiness_legend(_states(items))}  # fmt: skip
    if missing:
        data["not_found"] = missing
    for _ in range(len(items)):  # shorten long history and requirement lists until the result fits
        if len(json.dumps(data, ensure_ascii=False).encode()) <= MAX_RESULT_BYTES:
            break
        for it in items:
            if it.get("history"):
                it["history"] = it["history"][-2:]
                it["history_shortened"] = True
    while len(json.dumps(data, ensure_ascii=False).encode()) > MAX_RESULT_BYTES and len(items) > 1:
        data["not_included"] = [*data.get("not_included", []), items.pop()["task"]]
        data["returned"] = len(items)
    if not items:
        return Result("not_found", {"detail": "None of these tasks is visible to you."})
    return Result("ok" if not data.get("not_included") else "truncated", data, len(items))


def _get_one_task(ctx: RunContext, handle) -> Result:
    pk = ctx.handles.resolve(handle, "T")
    if pk is None:
        return Result("not_found", {"detail": "Unknown task handle."})
    not_found = Result("not_found", {"detail": "No such task is visible to you."})
    try:
        materials = logistics_queries.task_materials(ctx.user, pk)
        if ctx.role == Role.LOGISTICS:  # the requirement view: the task brief, no instructions or history
            brief = materials["task"]
            out = {
                "task": ctx.handles.handle("T", pk),
                "title": clean(brief["title"], 200),
                "status": brief["status"],
                "priority": brief["priority"],
                "deadline": brief["deadline"],
                "overdue": brief["overdue"],
                "assignee": brief["assignee"],
                "element": _element_ref(ctx, {**brief["element"], "bim_object_id": _object_id(pk)}),
            }
        else:
            task, _ = task_services.visible_task(ctx.user, pk)
            fresh = readiness.annotate(Task.objects.select_related("bim_object__model", "assignee")).get(pk=task.pk)
            out = _task_row(ctx, task_read.task_items([fresh])[0])
            out.pop("material_readiness")
            out["instructions"] = clean(task.instructions, 500) or None
            out["history"] = _history(task, ctx)
    except (Http404, PermissionDenied):
        return not_found
    r = materials["readiness"]
    out["material_readiness"] = {
        "state": r["state"],
        "missing_requirements": r["missing_count"],
        "at_risk": r["at_risk"],
    }
    out["materials_not_required"] = materials["materials_not_required"]
    out["requirements"] = _requirements(materials)
    out["readiness"] = readiness_legend([r["state"]])
    return _single(out)


def _object_id(task_pk) -> str:
    return str(Task.objects.filter(pk=task_pk).values_list("bim_object_id", flat=True).get())


def _single(out: dict) -> Result:
    """One record; long lists inside it are shortened to fit, and say so."""
    for key in ("history", "requirements"):
        while len(json.dumps(out, ensure_ascii=False).encode()) > MAX_RESULT_BYTES and out.get(key):
            out[key] = out[key][1:] if key == "history" else out[key][:-1]
            out[f"{key}_shortened"] = True
    return Result("ok", out, 1)


def get_project_summary_schema(ctx: RunContext) -> dict:
    return _object({})


def get_project_summary(ctx: RunContext, args: dict) -> Result:
    models = []
    for m in IfcModel.objects.filter(project=ctx.project).select_related("current_version").order_by("name"):
        v = m.current_version
        models.append({
            "model": ctx.handles.handle("B", m.pk),
            "name": clean(m.name, 120),
            "current_version": v.number if v else None,
            "version_status": v.status if v else None,
            "elements": ElementSnapshot.objects.filter(version=v, is_spatial=False, is_opening=False).count()
            if v and v.is_usable else 0,
        })  # fmt: skip
    out: dict = {"project": clean(ctx.project.name, 120), "today": ctx.today.isoformat(), "your_role": ctx.role,
                 "models": models}  # fmt: skip
    tasks = Task.objects.filter(project=ctx.project)
    if ctx.role in (Role.OWNER, Role.MANAGER):
        s = task_read.project_summary(tasks)
        out["tasks"] = {k: s[k] for k in ("total", "by_status", "completion_pct", "verified_completion_pct", "overdue",
                                          "blocked", "unassigned", "needs_attention")}  # fmt: skip
        out["material_readiness_of_open_tasks"] = s["readiness"]
    if ctx.role == Role.WORKER:
        s = task_read.my_summary(tasks.filter(assignee=ctx.user))
        out["my_tasks"] = {
            "total": s["total"],
            "by_status": s["by_status"],
            "overdue": s["overdue"],
            "material_readiness_of_open_tasks": s["readiness"],
            "next_deadlines": [
                {"task": ctx.handles.handle("T", t["id"]), "title": clean(t["title"], 200), "deadline": t["deadline"],
                 "status": t["status"]}
                for t in s["next_deadlines"]
            ],
        }  # fmt: skip
    if ctx.role in (Role.OWNER, Role.LOGISTICS):
        s = logistics_queries.logistics_summary(ctx.user, ctx.project)
        out["logistics"] = {k: s[k] for k in ("materials", "shortages", "pending_reviews", "changes_requested",
                                              "incoming_lines", "overdue_lines", "tasks")}  # fmt: skip
    if ctx.role == Role.VIEWER:
        out["note"] = "Your role (viewer) includes the 3D models and their element data, not tasks or logistics."
    if ctx.role in SERVICE_ROLES:
        out["note"] = ("Your role includes the 3D models and their element data here. Service assets, work orders and "
                       "records are on the project's Service page; the assistant cannot read them.")  # fmt: skip
    if ctx.role in (Role.OWNER, Role.MANAGER, Role.WORKER, Role.LOGISTICS):
        out["readiness"] = readiness_legend(readiness.STATES)
    return _single(out)


# --- element detail ------------------------------------------------------------------------------------------

GLOBAL_ID = r"^[0-9A-Za-z_$]{22}$"
MAX_PROPERTIES = 40
_ELEMENT_TASKS = {Role.OWNER: "all", Role.MANAGER: "all", Role.WORKER: "own"}  # other roles: no tasks


def get_element_schema(ctx: RunContext) -> dict:
    return _object({"element": {"type": "string", "maxLength": 22,
                                "description": "An E handle from an earlier result, or an exact IFC GlobalId."}},
                   ["element"])  # fmt: skip


def _properties(snap: ElementSnapshot) -> tuple[list[dict], int]:
    """Property and quantity values, instance before type, as "Set.Name": value (IFC data: untrusted text)."""
    rows = []
    for source, sets in (("instance", snap.psets), ("instance", snap.qtos), ("type", snap.type_psets),
                         ("type", snap.type_qtos)):  # fmt: skip
        for set_name, props in (sets or {}).items():
            for name, value in (props or {}).items():
                if isinstance(value, dict | list):
                    continue
                rows.append({"name": clean(f"{set_name}.{name}", 120), "value": clean(value, 200)
                             if isinstance(value, str) else value, "source": source})  # fmt: skip
    return rows[:MAX_PROPERTIES], len(rows)


def get_element(ctx: RunContext, args: dict) -> Result:
    ref = args["element"]
    objects = BimObject.objects.filter(model__project=ctx.project).select_related("model__current_version")
    if ref[:1] == "E" and (pk := ctx.handles.resolve(ref, "E")):
        found = list(objects.filter(pk=pk))
    elif re.match(GLOBAL_ID, ref):
        found = list(objects.filter(global_id=ref))
    else:
        return Result("not_found", {"detail": "Unknown element handle."})
    if not found:
        return Result("not_found", {"detail": "No such element in this project's models."})
    if len(found) > 1:  # the same GlobalId in two models: never guess which one is meant
        candidates = [{"element": ctx.handles.handle("E", o.pk), "model": ctx.handles.handle("B", o.model_id)}
                      for o in found[:5]]  # fmt: skip
        return Result("ambiguous", {"detail": "This GlobalId exists in several models; use an E handle.",
                                    "candidates": candidates})  # fmt: skip
    obj = found[0]
    current = obj.model.current_version
    snap = None
    if current is not None and current.is_usable:
        snap = obj.snapshots.filter(version=current).first()
    snap = snap or obj.snapshots.filter(version_id=obj.last_seen_version_id).first()
    props, total = _properties(snap) if snap else ([], 0)
    out = {
        "element": ctx.handles.handle("E", obj.pk),
        "global_id": obj.global_id,
        "ifc_class": obj.ifc_class,
        "identity": _identity(obj.status, obj.needs_review),
        "model": ctx.handles.handle("B", obj.model_id),
        "in_current_version": bool(snap and current and snap.version_id == current.pk),
        "name": clean(snap.name, 120) if snap else None,
        "description": clean(snap.description, 200) if snap else None,
        "predefined_type": clean(snap.predefined_type, 60) if snap else None,
        "type_name": clean(snap.type_name, 120) if snap else None,
        "storey": clean(snap.storey_name, 80) if snap else None,
        "has_geometry": snap.has_body if snap else None,
        "materials": [
            clean(m, 80)
            for m in ((snap.materials or {}).get("instance") or []) + ((snap.materials or {}).get("type") or [])
        ][:10]
        if snap
        else [],  # fmt: skip
        "properties": props,
        "properties_total": total,
    }
    if total > len(props):
        out["properties_note"] = f"Only the first {len(props)} of {total} properties are included."
    scope = _ELEMENT_TASKS.get(ctx.role)
    if scope is None:
        out["tasks"] = None
        out["tasks_note"] = "Tasks on elements are not visible to your role (not_permitted)."
    else:
        _, qs = scope_for(ctx.user, ctx.project)
        qs = readiness.annotate(qs.filter(bim_object=obj)).select_related("bim_object__model", "assignee")
        total_tasks = qs.count()
        rows = [_task_row(ctx, i) for i in task_read.task_items(qs.order_by("deadline", "id")[:10])]
        for r in rows:
            r.pop("element")
        out["tasks"] = rows
        out["tasks_total"] = total_tasks
        if rows:
            out["readiness"] = readiness_legend(_states(rows))
        out["tasks_scope"] = "your own assigned tasks only" if scope == "own" else "all tasks of the project"
    return _single(out)


# --- materials and logistics ---------------------------------------------------------------------------------

STOCK_FIELDS = ("on_hand", "reserved", "available", "incoming", "overdue_incoming", "next_expected", "open_demand",
                "shortage")  # fmt: skip


def _material_ref(ctx: RunContext, m) -> dict:
    """Material identity as the model sees it (code, name and unit only: no manufacturer or commercial data)."""
    return {"material": ctx.handles.handle("M", m["id"]), "code": m["code"], "name": clean(m["name"], 120),
            "unit": m["unit"]}  # fmt: skip


def search_materials_schema(ctx: RunContext) -> dict:
    v = ctx.vocabulary()
    return _object({
        "query": {"type": "string", "maxLength": 100, "description": "Part of the material code or name."},
        "category": {**_enum_or_string(v["categories"]), "description": "Material category."},
        "shortage_only": {"type": "boolean", "description": "true: only materials whose approved open demand "
                          "exceeds the stock available now."},
        **_paging(),
    })  # fmt: skip


def search_materials(ctx: RunContext, args: dict) -> Result:
    query = (args.get("query") or "").strip() or None
    rows = logistics_queries.materials(ctx.user, ctx.project, category=args.get("category"),
                                       shortage=bool(args.get("shortage_only")))  # fmt: skip
    read_as = None
    if query:  # words in any order, Finnish aliases (terms.py); only narrows the authorized list
        groups = terms.word_groups(query)
        read_as = terms.interpreted(groups)
        rows = [m for m in rows if terms.matches(groups, m["code"], m["name"], m["category"])]
    limit, page = _page(args)
    offset = (page - 1) * limit
    items = [{**_material_ref(ctx, m), "category": clean(m["category"], 100) or None,
              **{k: m[k] for k in STOCK_FIELDS}} for m in rows[offset : offset + limit]]  # fmt: skip
    extra = {"note_stock": "available = on hand - reserved. incoming goods are not stock until received; "
                           "shortage = approved open demand not covered by available stock."}  # fmt: skip
    if read_as:
        extra["query_read_as"] = read_as
    return _bounded(items, len(rows), offset, extra)


REVIEW_STATES = ["pending_review", "approved", "changes_requested"]


def get_material_risks_schema(ctx: RunContext) -> dict:
    return _object({
        "material": {"type": "string", "pattern": pattern_for("M"), "description": "Only this material (M handle)."},
        "material_code": {"type": "string", "maxLength": 64, "description": "Only this material code, e.g. SOCKET-2G."},
        "material_readiness": {"type": "array", "maxItems": 6, "uniqueItems": True,
                               "items": {"type": "string", "enum": list(readiness.STATES)}},
        "review_status": {"type": "array", "maxItems": 3, "uniqueItems": True,
                          "items": {"type": "string", "enum": REVIEW_STATES}},
        "missing_only": {"type": "boolean", "description": "true: requirements still missing quantity."},
        "at_risk_only": {"type": "boolean", "description": "true: materials not ready and deadline near or passed."},
        **_paging(),
    })  # fmt: skip


def _requirement_rows(ctx: RunContext, reqs: list[dict]) -> list[dict]:
    rows = []
    for r in reqs:
        m = r["material"]
        rows.append({**_material_ref(ctx, {**m, "id": m.get("id") or _material_id(ctx, m["code"])}),
                     **{k: r[k] for k in ("required", "reserved", "issued", "missing")},
                     "review_status": r["status"], "availability_estimate": r.get("estimate")})  # fmt: skip
    return rows


def _material_id(ctx: RunContext, code: str) -> str:
    return str(Material.objects.filter(project=ctx.project, code=code).values_list("pk", flat=True).get())


def get_material_risks(ctx: RunContext, args: dict) -> Result:
    material = None
    if args.get("material"):
        material = ctx.handles.resolve(args["material"], "M")
        if material is None:
            return Result("not_found", {"detail": "Unknown material handle."})
    elif code := (args.get("material_code") or "").strip():
        material = Material.objects.filter(project=ctx.project, code=code.upper()).values_list("pk", flat=True).first()
        if material is None:
            return Result("empty", {"total": 0, "returned": 0, "items": [],
                                    "detail": f"No material with code {clean(code, 64)} in this project."})  # fmt: skip
    qs = logistics_queries.requirement_queue(
        ctx.user, ctx.project, review=args.get("review_status") or None, states=args.get("material_readiness") or None,
        material=material, missing=bool(args.get("missing_only")), at_risk=bool(args.get("at_risk_only")),
    )  # fmt: skip
    limit, page = _page(args)
    total = qs.count()
    offset = (page - 1) * limit
    items = []
    for entry in logistics_queries.queue_items(qs[offset : offset + limit]):
        t, r = entry["task"], entry["readiness"]
        items.append({
            "task": ctx.handles.handle("T", t["id"]),
            "title": clean(t["title"], 200),
            "status": t["status"],
            "deadline": t["deadline"],
            "overdue": t["overdue"],
            "material_readiness": {"state": r["state"], "missing_requirements": r["missing_count"],
                                   "at_risk": r["at_risk"]},
            "element": ctx.handles.handle("E", _object_id(t["id"])),
            "requirements": _requirement_rows(ctx, entry["requirements"]),
        })  # fmt: skip
    return _bounded(items, total, offset, {"scope": "open tasks with material requirements",
                                           "readiness": readiness_legend(_states(items))})  # fmt: skip


def get_incoming_deliveries_schema(ctx: RunContext) -> dict:
    return _object({
        "material": {"type": "string", "pattern": pattern_for("M"), "description": "Only this material (M handle)."},
        "material_code": {"type": "string", "maxLength": 64, "description": "Only this material code."},
        "overdue_only": {"type": "boolean", "description": "true: only lines whose expected date has passed."},
        **_paging(),
    })  # fmt: skip


def get_incoming_deliveries(ctx: RunContext, args: dict) -> Result:
    access.require(ctx.user, ctx.project, "commercial.view")
    material = ctx.handles.resolve(args["material"], "M") if args.get("material") else None
    if args.get("material") and material is None:
        return Result("not_found", {"detail": "Unknown material handle."})
    lines = []
    for d in logistics_queries.deliveries(ctx.user, ctx.project, open_only=True):
        for ln in d["lines"]:
            if ln["status"] in ("open", "partially_received"):
                lines.append({**ln, "delivery": d})
    if args.get("overdue_only"):
        lines = [ln for ln in lines if ln["overdue"]]
    if material:
        lines = [ln for ln in lines if ln["material"]["id"] == material]
    if code := (args.get("material_code") or "").strip().upper():
        lines = [ln for ln in lines if ln["material"]["code"] == code]
    lines.sort(key=lambda ln: (ln["expected_date"], ln["delivery"]["reference"], ln["material"]["code"]))
    limit, page = _page(args)
    offset = (page - 1) * limit
    items = [{"delivery_line": ctx.handles.handle("D", ln["id"]),
              "reference": clean(ln["delivery"]["reference"], 64),
              "supplier": clean(ln["delivery"]["supplier"]["name"], 120),
              **_material_ref(ctx, ln["material"]),
              **{k: ln[k] for k in ("ordered", "received", "remaining", "expected_date", "overdue", "status")}}
             for ln in lines[offset : offset + limit]]  # fmt: skip
    return _bounded(items, len(lines), offset, {
        "scope": "open delivery lines (not fully received, not closed)",
        "note": "Incoming quantities are not stock until received. Prices are not included."})  # fmt: skip


def list_assignable_workers_schema(ctx: RunContext) -> dict:
    return _object({})


def list_assignable_workers(ctx: RunContext, args: dict) -> Result:
    access.require(ctx.user, ctx.project, "tasks.view_all")
    workers = ctx.vocabulary()["workers"]
    open_tasks = dict(
        Task.objects.filter(project=ctx.project, assignee__username__in=workers)
        .exclude(status=Task.Status.COMPLETED)
        .values_list("assignee__username")
        .annotate(n=Count("id"))
    )
    items = [{"username": w, "open_tasks": open_tasks.get(w, 0)} for w in workers]
    return _bounded(items, len(items), 0, {"scope": "members with the worker role (only workers can be assigned)"})


# --- proposals (CP3): prepare only; the user confirms in the interface ---------------------------------------
# The executors are in proposals.py (imported lazily: it imports this module). None of these tools changes business
# data: each validates, computes a preview and stores a pending proposal, or asks for what is missing.

DATE_OR_NONE = r"^([0-9]{4}-[0-9]{2}-[0-9]{2}|none)$"


def propose_create_task_schema(ctx: RunContext) -> dict:
    v = ctx.vocabulary()
    return _object({
        "element": {"type": "string", "pattern": pattern_for("E"),
                    "description": "The element (E handle), e.g. the selected element or a search result."},
        "title": {"type": "string", "minLength": 1, "maxLength": 200, "description": "What the task is, in the "
                  "user's words."},
        "instructions": {"type": "string", "maxLength": 2000, "description": "Only if the user gave any."},
        "assignee": {**_enum_or_string([*v["workers"], "unassigned"]),
                     "description": "Only if the user named a worker; omit otherwise (unassigned)."},
        "deadline": {"type": "string", "format": "date", "description": "YYYY-MM-DD, only if the user gave one."},
        "priority": {"type": "string", "enum": list(Task.Priority.values), "description": "Default normal."},
        "additional_task": {"type": "boolean", "description": "true only when the user wants another task on an "
                            "element that already has tasks."},
    }, ["element", "title"])  # fmt: skip


TASK_TITLE = {"type": "string", "maxLength": 200, "description": "Instead of task: the task's exact title as the user "
              "wrote it (no search needed)."}  # fmt: skip


def propose_update_task_schema(ctx: RunContext) -> dict:
    props = {
        "task": {"type": "string", "pattern": pattern_for("T"), "description": "The task (T handle)."},
        "task_title": TASK_TITLE,
        "status": {"type": "string", "enum": list(Task.Status.values)},
        "comment": {"type": "string", "maxLength": 2000, "description": "Required for blocked (what blocks it) and "
                    "for reopening a completed task; the user's words, never invented."},
    }  # fmt: skip
    if ctx.role in (Role.OWNER, Role.MANAGER):
        v = ctx.vocabulary()
        props |= {
            "title": {"type": "string", "minLength": 1, "maxLength": 200},
            "instructions": {"type": "string", "maxLength": 2000},
            "priority": {"type": "string", "enum": list(Task.Priority.values)},
            "deadline": {"type": "string", "maxLength": 10, "pattern": DATE_OR_NONE,
                         "description": "YYYY-MM-DD, or none to remove the deadline."},
            "assignee": {**_enum_or_string([*v["workers"], "unassigned"]), "description": "A worker, or unassigned."},
        }  # fmt: skip
    return _object(props, [])


def propose_reservation_schema(ctx: RunContext) -> dict:
    return _object({
        "task": {"type": "string", "pattern": pattern_for("T"), "description": "The task whose approved material "
                 "requirement is reserved (T handle from get_material_risks)."},
        "task_title": TASK_TITLE,
        "material": {"type": "string", "pattern": pattern_for("M"), "description": "The material (M handle)."},
        "material_code": {"type": "string", "maxLength": 64, "description": "Or the material code."},
        "quantity": {"type": "number", "minimum": 0.001, "maximum": 1000000,
                     "description": "The quantity the user asked for, in the material's unit."},
    }, [])  # fmt: skip


def _propose(name: str) -> Callable[[RunContext, dict], Result]:
    def run(ctx: RunContext, args: dict) -> Result:
        from . import proposals

        return getattr(proposals, name)(ctx, args)

    return run


PROPOSAL_NOTE = (" Prepares a proposal only: nothing changes until the user confirms it with the button on its card. "
                 "Use only values the user gave; if something required is missing, ask.")  # fmt: skip

# --- registry ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: Callable[[RunContext], dict]
    run: Callable[[RunContext, dict], Result]


TOOLS = {
    t.name: t
    for t in (
        Tool(
            "search_elements",
            "Find elements of the project's BIM models by name, GlobalId, IFC class, storey "
            "or model. Returns E handles.",
            search_elements_schema,
            search_elements,
        ),  # fmt: skip
        Tool(
            "search_tasks",
            "Find construction tasks with filters (open, status, overdue, deadlines, priority, assignee, "
            "element class or storey, material readiness, risk, handles, title words). Filtering happens on the "
            "server: use filters instead of reading long lists. Rows already give status, deadline, assignee and "
            "material readiness. Returns T and E handles.",
            search_tasks_schema,
            search_tasks,
        ),  # fmt: skip
        Tool(
            "get_task",
            "Task detail: instructions, recent history, material requirements per material and readiness. Use only "
            "when the search rows are not enough; give several T handles in one call with tasks.",
            get_task_schema,
            get_task,
        ),  # fmt: skip
        Tool(
            "get_project_summary",
            "Counts and overview for your role: models, task status and overdue counts, "
            "material readiness, logistics figures.",
            get_project_summary_schema,
            get_project_summary,
        ),  # fmt: skip
        Tool(
            "get_element",
            "One BIM element in detail: identity, storey, type, materials, IFC properties and quantities, and the "
            "tasks on it that you may see (no separate task search needed). Use for 'explain this element'.",
            get_element_schema,
            get_element,
        ),  # fmt: skip
        Tool(
            "search_materials",
            "The project's material catalog with stock figures (on hand, reserved, available, incoming, shortage). "
            "Returns M handles.",
            search_materials_schema,
            search_materials,
        ),  # fmt: skip
        Tool(
            "get_material_risks",
            "Open tasks with material requirements: what is required, reserved, issued and missing per material, "
            "review status, availability estimate and readiness. Filter by material, readiness, risk.",
            get_material_risks_schema,
            get_material_risks,
        ),  # fmt: skip
        Tool(
            "get_incoming_deliveries",
            "Open delivery lines: delivery reference, supplier, material, ordered, received, remaining, expected "
            "date, overdue. Returns D and M handles. No prices.",
            get_incoming_deliveries_schema,
            get_incoming_deliveries,
        ),  # fmt: skip
        Tool(
            "list_assignable_workers",
            "The project's workers (the only members tasks can be assigned to) and their open task counts.",
            list_assignable_workers_schema,
            list_assignable_workers,
        ),  # fmt: skip
        Tool(
            "propose_create_task",
            "Propose a new task on one BIM element." + PROPOSAL_NOTE,
            propose_create_task_schema,
            _propose("prepare_create_task"),
        ),  # fmt: skip
        Tool(
            "propose_update_task",
            "Propose changes to one task: status (with a comment where required), or for managers also title, "
            "instructions, priority, deadline, assignee." + PROPOSAL_NOTE,
            propose_update_task_schema,
            _propose("prepare_update_task"),
        ),  # fmt: skip
        Tool(
            "propose_reservation",
            "Propose reserving stock for one approved material requirement of a task." + PROPOSAL_NOTE,
            propose_reservation_schema,
            _propose("prepare_reservation"),
        ),  # fmt: skip
    )
}
ROLE_TOOLS = {
    Role.OWNER: ("search_elements", "get_element", "search_tasks", "get_task", "get_project_summary",
                 "search_materials", "get_material_risks", "get_incoming_deliveries", "list_assignable_workers"),
    Role.MANAGER: ("search_elements", "get_element", "search_tasks", "get_task", "get_project_summary",
                   "search_materials", "get_material_risks", "list_assignable_workers"),
    Role.WORKER: ("search_elements", "get_element", "search_tasks", "get_task", "get_project_summary"),
    Role.LOGISTICS: ("search_elements", "get_element", "get_task", "get_project_summary", "search_materials",
                     "get_material_risks", "get_incoming_deliveries"),
    Role.VIEWER: ("search_elements", "get_element", "get_project_summary"),
    # Service roles (v0.6.0): the IFC data every member may read. The assistant has no service tools yet.
    Role.FACILITY_MANAGER: ("search_elements", "get_element", "get_project_summary"),
    Role.TECHNICIAN: ("search_elements", "get_element", "get_project_summary"),
}  # fmt: skip


PROPOSAL_TOOLS = {
    Role.OWNER: ("propose_create_task", "propose_update_task", "propose_reservation"),
    Role.MANAGER: ("propose_create_task", "propose_update_task"),
    Role.LOGISTICS: ("propose_reservation",),
    Role.WORKER: ("propose_update_task",),
    Role.VIEWER: (),
    Role.FACILITY_MANAGER: (),
    Role.TECHNICIAN: (),
}  # fmt: skip


def registry(role: str, operations: bool = False) -> list[str]:
    """The role's read tools, plus its proposal tools when the operation-intent gate is open (intent.py)."""
    return list(ROLE_TOOLS.get(role, ())) + (list(PROPOSAL_TOOLS.get(role, ())) if operations else [])


def specs(ctx: RunContext, final_answer_schema: dict) -> list[dict]:
    """Strict function definitions for this role (CP0: strict schemas keep arguments valid). The model gets the
    relaxed schemas (schema.relax); execute() and answer.check() enforce the full ones."""
    out = []
    for name in registry(ctx.role, ctx.operations):
        tool = TOOLS[name]
        desc = tool.description
        if name == "search_tasks" and ctx.role == Role.WORKER:
            desc += " For you, only your own assigned tasks."
        params = relax(tool.schema(ctx))
        out.append({"type": "function", "function": {"name": name, "description": desc, "parameters": params,
                                                      "strict": True}})  # fmt: skip
    out.append({"type": "function", "function": {
        "name": "final_answer", "description": "Your answer to the user. Call it exactly once, at the end.",
        "parameters": relax(final_answer_schema), "strict": True}})  # fmt: skip
    return out


def execute(ctx: RunContext, name: str, args: dict) -> tuple[Result, float]:
    """Validate against this role's schema and run. Unknown or unpermitted tools are never executed."""
    started = time.monotonic()
    if name not in registry(ctx.role, ctx.operations):
        return Result("refused", {"detail": f"There is no tool named {name[:60]!r} available to you."}), 0.0
    errors = validate(TOOLS[name].schema(ctx), args)
    if errors:
        return Result("invalid", {"errors": errors}), 0.0
    try:
        result = TOOLS[name].run(ctx, args)
    except ParseError as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {"$": exc.detail}
        result = Result("invalid", {"errors": [f"$.{k}: {str(v)[:120]}" for k, v in detail.items()]})
    except (Http404, PermissionDenied):
        result = Result("not_found", {"detail": "Not available to you."})
    except HandleLimit:
        result = Result("truncated", {"detail": "Too many references in this conversation; clear it and ask again."})
    except Exception:
        log.exception("assistant tool %s failed", name)
        result = Result("error", {"detail": "The tool failed."})
    return result, (time.monotonic() - started) * 1000

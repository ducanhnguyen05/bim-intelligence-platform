"""The assistant's read tools and the role registry (ADR-005).

Every tool:
- takes no user, role or project argument: those come from the authenticated session and the URL;
- runs through the platform's existing scoped queries (tasks.api.scope_for/apply_filters, logistics.readiness,
  logistics.queries.task_materials, tasks.read), so it can see exactly what the same user sees in the interface;
- filters and aggregates in the database, never by asking the model to filter long lists;
- returns an allowlisted, size-capped result with accurate totals and truncation metadata;
- refers to objects by conversation handles (T task, E element, B model), never by database ids.

Role registry (a role never even sees the schema of a tool it cannot use):
  owner, manager, worker  search_elements, search_tasks, get_task, get_project_summary
  logistics               search_elements, get_task (task brief + materials), get_project_summary
  viewer                  search_elements, get_project_summary (models only)
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from django.http import Http404
from rest_framework.exceptions import ParseError, PermissionDenied

from bim.models import ElementSnapshot
from logistics import queries as logistics_queries
from logistics import readiness
from projects.models import IfcModel, ModelVersion, Project, ProjectMembership
from tasks import read as task_read
from tasks import services as task_services
from tasks.api import apply_filters, scope_for
from tasks.models import Task

from .handles import PATTERN as HANDLE_PATTERN
from .handles import HandleLimit, Handles
from .schema import relax, validate

log = logging.getLogger(__name__)
Role = ProjectMembership.Role

MAX_RESULT_BYTES = 6000  # per tool result, serialized
DEFAULT_LIMIT, MAX_LIMIT, MAX_PAGE = 20, 50, 10
READINESS_NOTE = (
    "material_readiness covers reserved and issued materials only; physical installation readiness "
    "(site conditions, preceding work) is not tracked by the platform."
)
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
            self._vocab = {"classes": classes[:200], "storeys": storeys[:100], "workers": workers[:200]}
        return self._vocab


@dataclass
class Result:
    status: str  # ok, empty, truncated, not_found, invalid, refused, error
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
        "model": {"type": "string", "pattern": HANDLE_PATTERN.replace("[TEB]", "B"), "description": "A B handle."},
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
    if q := (args.get("query") or "").strip():
        qs = qs.filter(name__icontains=q) | qs.filter(global_id=q)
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
    return _bounded(items, total, offset)


def search_tasks_schema(ctx: RunContext) -> dict:
    v = ctx.vocabulary()
    handle_list = lambda p: {"type": "array", "maxItems": 50, "uniqueItems": True,  # noqa: E731
                             "items": {"type": "string", "pattern": HANDLE_PATTERN.replace("[TEB]", p)}}  # fmt: skip
    props = {
        "status": {"type": "array", "maxItems": 4, "uniqueItems": True,
                   "items": {"type": "string", "enum": list(Task.Status.values)}},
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
    return _object(props)


def search_tasks(ctx: RunContext, args: dict) -> Result:
    role, qs = scope_for(ctx.user, ctx.project)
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
    if text := (args.get("text") or "").strip():
        qs = qs.filter(title__icontains=text)
    qs = qs.select_related("bim_object__model", "assignee").order_by("deadline", "-created_at", "id").distinct()
    limit, page = _page(args)
    total = qs.count()
    offset = (page - 1) * limit
    items = [_task_row(ctx, i) for i in task_read.task_items(qs[offset : offset + limit])]
    scope = "your own assigned tasks" if role == Role.WORKER else "all tasks of the project"
    return _bounded(
        items, total, offset, {"scope": scope, "today": ctx.today.isoformat(), "note_readiness": READINESS_NOTE}
    )


def get_task_schema(ctx: RunContext) -> dict:
    return _object({"task": {"type": "string", "pattern": HANDLE_PATTERN.replace("[TEB]", "T")}}, ["task"])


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
    pk = ctx.handles.resolve(args.get("task"), "T")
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
    out["note_readiness"] = READINESS_NOTE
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
    out["note_readiness"] = READINESS_NOTE if ctx.role != Role.VIEWER else None
    return _single(out)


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
            "Find construction tasks with filters (status, overdue, deadlines, priority, assignee, "
            "element class or storey, material readiness, risk, handles, title words). Filtering happens on the "
            "server: use filters instead of reading long lists. Returns T and E handles.",
            search_tasks_schema,
            search_tasks,
        ),  # fmt: skip
        Tool(
            "get_task",
            "One task in detail: instructions, recent history, material requirements and readiness.",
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
    )
}
ROLE_TOOLS = {
    Role.OWNER: ("search_elements", "search_tasks", "get_task", "get_project_summary"),
    Role.MANAGER: ("search_elements", "search_tasks", "get_task", "get_project_summary"),
    Role.WORKER: ("search_elements", "search_tasks", "get_task", "get_project_summary"),
    Role.LOGISTICS: ("search_elements", "get_task", "get_project_summary"),
    Role.VIEWER: ("search_elements", "get_project_summary"),
}


def registry(role: str) -> list[str]:
    return list(ROLE_TOOLS.get(role, ()))


def specs(ctx: RunContext, final_answer_schema: dict) -> list[dict]:
    """Strict function definitions for this role (CP0: strict schemas keep arguments valid). The model gets the
    relaxed schemas (schema.relax); execute() and answer.check() enforce the full ones."""
    out = []
    for name in registry(ctx.role):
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
    if name not in registry(ctx.role):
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

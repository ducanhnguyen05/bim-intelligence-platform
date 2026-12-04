"""The final answer: schema, deterministic validation, reference cards and viewer targets (ADR-005).

What validation guarantees, and what it does not:
- a valid schema: the answer has the required structure;
- valid references: every handle in the text, the evidence and the viewer targets was produced by an authorized
  tool result in this conversation and is still visible to the user;
- NOT factual correctness: a valid handle next to a wrong sentence is still a wrong sentence. The reference cards
  therefore show statuses, dates and readiness from the database, next to the model's text, and the evaluation
  scores facts separately from references.
"""

from __future__ import annotations

import re

from bim.models import BimObject
from logistics import queries as logistics_queries
from logistics import readiness
from logistics.models import DeliveryLine, Material
from projects import access
from projects.models import IfcModel, ProjectMembership
from tasks.models import Task

from .handles import PATTERN as HANDLE_PATTERN
from .handles import TEXT_REF, pattern_for
from .schema import validate
from .tools import RunContext, clean

Role = ProjectMembership.Role
MAX_ANSWER_CHARS = 2000
VIEWER_TYPES = ["none", "highlight", "isolate", "focus"]
STATUSES = ["answered", "no_data", "not_permitted", "needs_clarification", "refused"]
VIEWER_PATTERN = pattern_for("TE")  # the viewer shows tasks (via elements) and elements
# Why something is missing from an answer. Kept apart on purpose (CP2): "nothing matched" is not "you may not see it".
UNAVAILABLE = [
    "no_matching_records",  # searched: nothing matched, among what the user may see
    "not_permitted",  # exists or may exist, but the user's role does not include it
    "not_retrieved",  # not looked up (limits, or the question was answered without it)
    "not_tracked",  # the platform does not record it (e.g. installation readiness)
    "truncated",  # only part of the matching records was read
    "not_available",  # recorded by the platform, but no assistant tool returns it (e.g. prices)
]

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["language", "status", "answer", "evidence", "viewer_action", "uncertainty", "unavailable"],
    "properties": {
        "language": {"type": "string", "enum": ["en", "fi"]},
        "status": {"type": "string", "enum": STATUSES},
        "answer": {"type": "string", "minLength": 1, "maxLength": MAX_ANSWER_CHARS,
                   "description": "Plain text. Cite objects as [T1], [E2], [M1], [D1], [B1]."},
        "evidence": {"type": "array", "maxItems": 50, "uniqueItems": True,
                     "items": {"type": "string", "pattern": HANDLE_PATTERN},
                     "description": "Handles from tool results that support the answer."},
        "viewer_action": {
            "type": "object", "additionalProperties": False, "required": ["type", "targets"],
            "description": "Shows elements in the 3D model when the user asks for it (the user applies it with a "
                           "button). Targets: task or element handles, also ones cited in earlier answers.",
            "properties": {"type": {"type": "string", "enum": VIEWER_TYPES},
                           "targets": {"type": "array", "maxItems": 50, "uniqueItems": True,
                                       "items": {"type": "string", "pattern": VIEWER_PATTERN}}},
        },
        "uncertainty": {"type": "string", "enum": ["none", "partial", "high"]},
        "unavailable": {
            "type": "array", "maxItems": 5,
            "description": "One entry for each part of the question not fully answered (also when the answer text "
                           "explains it): not_permitted, not_tracked, not_available, truncated, no_matching_records "
                           "or not_retrieved. Empty only when everything asked was answered.",
            "items": {"type": "object", "additionalProperties": False, "required": ["topic", "reason"],
                      "properties": {"topic": {"type": "string", "maxLength": 100},
                                     "reason": {"type": "string", "enum": UNAVAILABLE}}},
        },
    },
}  # fmt: skip


def cited(answer: dict) -> list[str]:
    """Handles the answer cites in its text and evidence (not its viewer suggestion)."""
    return list(dict.fromkeys([*TEXT_REF.findall(answer.get("answer", "")), *answer.get("evidence", [])]))


def referenced(answer: dict) -> list[str]:
    seen: list[str] = []
    for h in [*TEXT_REF.findall(answer.get("answer", "")), *answer.get("evidence", []),
              *(answer.get("viewer_action") or {}).get("targets", [])]:  # fmt: skip
        if h not in seen:
            seen.append(h)
    return seen


def check(answer, language: str, ctx: RunContext, allowed: set[str]) -> list[str]:
    """Problems with a final answer (empty: valid). `allowed`: handles produced by tool results in this run plus
    handles retained from the conversation and re-authorized this turn."""
    errors = validate(SCHEMA, answer)
    if errors:
        return errors
    if answer["language"] != language:
        errors.append(f"$.language: answer in the requested language ({language})")
    unknown = [h for h in referenced(answer) if h not in allowed]
    if unknown:
        errors.append(f"unknown references {', '.join(unknown[:10])}: use only handles from tool results")
    va = answer["viewer_action"]
    if va["type"] == "none" and va["targets"]:
        errors.append("$.viewer_action: type none takes no targets")
    if va["type"] != "none" and not va["targets"]:
        errors.append("$.viewer_action: name the targets")
    if re.search(r"<\s*/?\s*[a-zA-Z]", answer["answer"]):
        errors.append("$.answer: plain text only, no markup")
    return errors


def segments(text: str) -> list[dict]:
    out, pos = [], 0
    for m in TEXT_REF.finditer(text):
        if m.start() > pos:
            out.append({"text": text[pos : m.start()]})
        out.append({"ref": m.group(1)})
        pos = m.end()
    if pos < len(text):
        out.append({"text": text[pos:]})
    return out


# --- reference cards: fresh, authorized reads; never values from the model --------------------------------------


def _task_scope(ctx: RunContext):
    qs = Task.objects.filter(project=ctx.project)
    if ctx.role == Role.WORKER:
        return qs.filter(assignee=ctx.user)
    if ctx.role in (Role.OWNER, Role.MANAGER, Role.LOGISTICS):
        return qs
    return qs.none()


def _element_card(obj: BimObject) -> dict:
    model = obj.model
    current = model.current_version
    in_current = obj.snapshots.filter(version=current).first() if current else None
    snap = in_current or obj.snapshots.filter(version_id=obj.last_seen_version_id).first()
    if obj.status == BimObject.Status.REMOVED:
        identity = "removed"
    elif obj.needs_review or (in_current is not None and in_current.duplicate_count > 1):
        identity = "needs_review"  # identity unresolved: never a verified viewer target
    else:
        identity = "verified"
    return {
        "kind": "element",
        "model": {"id": str(model.pk), "name": model.name},
        "version": str(current.pk) if current and in_current else None,
        "version_number": current.number if current and in_current else None,
        "global_id": obj.global_id,
        "ifc_class": obj.ifc_class,
        "name": snap.name if snap else None,
        "storey": snap.storey_name if snap else None,
        "has_geometry": in_current.has_body if in_current else None,
        "identity": identity,
    }


def authorized_ids(ctx: RunContext, handles: dict[str, str]) -> set[str]:
    """Which of these handles the user can still see now (used to re-authorize retained references)."""
    ok = set()
    tasks = {h: v for h, v in handles.items() if h[0] == "T"}
    elements = {h: v for h, v in handles.items() if h[0] == "E"}
    models = {h: v for h, v in handles.items() if h[0] == "B"}
    visible_tasks = {str(pk) for pk in _task_scope(ctx).filter(pk__in=tasks.values()).values_list("pk", flat=True)}
    ok |= {h for h, v in tasks.items() if v in visible_tasks}
    project_models = {str(pk) for pk in IfcModel.objects.filter(project=ctx.project).values_list("pk", flat=True)}
    ok |= {h for h, v in models.items() if v in project_models}
    visible_elements = {
        str(pk)
        for pk in BimObject.objects.filter(pk__in=elements.values(), model__project=ctx.project).values_list(
            "pk", flat=True
        )
    }
    ok |= {h for h, v in elements.items() if v in visible_elements}
    materials = {h: v for h, v in handles.items() if h[0] == "M"}
    if materials and access.can(ctx.role, "materials.search"):
        found = {str(pk) for pk in Material.objects.filter(pk__in=materials.values(), project=ctx.project)
                 .values_list("pk", flat=True)}  # fmt: skip
        ok |= {h for h, v in materials.items() if v in found}
    lines = {h: v for h, v in handles.items() if h[0] == "D"}
    if lines and access.can(ctx.role, "commercial.view"):
        found = {str(pk) for pk in DeliveryLine.objects.filter(pk__in=lines.values(), project=ctx.project)
                 .values_list("pk", flat=True)}  # fmt: skip
        ok |= {h for h, v in lines.items() if v in found}
    return ok


def cards(ctx: RunContext, refs: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    task_ids = {h: ctx.handles.resolve(h, "T") for h in refs if h[0] == "T"}
    tasks = {
        str(t.pk): t
        for t in readiness.annotate(_task_scope(ctx).filter(pk__in=[v for v in task_ids.values() if v])).select_related(
            "bim_object__model__current_version", "assignee"
        )
    }
    for h, pk in task_ids.items():
        t = tasks.get(pk)
        if t is None:
            continue
        overdue = t.deadline is not None and t.status != Task.Status.COMPLETED and t.deadline < ctx.today
        out[h] = {
            "kind": "task",
            "title": t.title,
            "status": t.status,
            "priority": t.priority,
            "deadline": t.deadline.isoformat() if t.deadline else None,
            "overdue": overdue,
            "assignee": t.assignee.username if t.assignee else None,
            "material_readiness": {
                "state": t.readiness_state,
                "missing_requirements": t.materials_missing,
                "at_risk": t.readiness_at_risk,
            },  # fmt: skip
            "element": _element_card(t.bim_object),
        }
    for h in refs:
        if h[0] == "E" and (pk := ctx.handles.resolve(h, "E")):
            obj = (
                BimObject.objects.select_related("model__current_version")
                .filter(pk=pk, model__project=ctx.project)
                .first()
            )
            if obj:
                out[h] = _element_card(obj)
        elif h[0] == "B" and (pk := ctx.handles.resolve(h, "B")):
            m = IfcModel.objects.select_related("current_version").filter(pk=pk, project=ctx.project).first()
            if m:
                v = m.current_version
                out[h] = {"kind": "model", "id": str(m.pk), "name": m.name, "current_version": v.number if v else None}
    material_ids = {h: ctx.handles.resolve(h, "M") for h in refs if h[0] == "M"}
    if material_ids and access.can(ctx.role, "materials.search") and access.can(ctx.role, "inventory.view"):
        mats = list(Material.objects.filter(pk__in=[v for v in material_ids.values() if v], project=ctx.project)
                    .select_related("balance"))  # fmt: skip
        figures = readiness.stock_figures(mats)
        by_id = {str(m.pk): m for m in mats}
        for h, pk in material_ids.items():
            if m := by_id.get(pk):
                f = figures[m.pk]
                out[h] = {"kind": "material", "code": m.code, "name": m.name, "unit": m.unit,
                          "category": m.category or None,
                          **{k: f[k] for k in ("on_hand", "reserved", "available", "incoming", "overdue_incoming",
                                               "next_expected", "shortage")}}  # fmt: skip
    line_ids = {h: ctx.handles.resolve(h, "D") for h in refs if h[0] == "D"}
    if line_ids and access.can(ctx.role, "commercial.view"):
        lines = DeliveryLine.objects.filter(pk__in=[v for v in line_ids.values() if v], project=ctx.project)
        by_id = {str(ln.pk): ln for ln in lines.select_related("material", "delivery__supplier")}
        for h, pk in line_ids.items():
            if ln := by_id.get(pk):
                item = logistics_queries.line_item(ln)
                out[h] = {"kind": "delivery_line", "reference": ln.delivery.reference,
                          "supplier": ln.delivery.supplier.name, "material_code": ln.material.code,
                          "material_name": ln.material.name, "unit": ln.material.unit,
                          **{k: item[k] for k in ("ordered", "received", "remaining", "expected_date", "overdue",
                                                  "status")}}  # fmt: skip
    return out


# The user's own question asks for a 3D action (EN/FI verbs). Only then is the model's viewer suggestion offered as
# the suggested action; otherwise the controls target the answer's references (CP2: nothing is applied on its own).
VIEWER_INTENT = re.compile(
    r"\b(show|highlight|isolate|focus|zoom|display|frame|point out|in 3d|in the 3d)|"
    r"\b(näytä|näyttä|korost|erist|kohdist|zoomaa|tarkenna|3d)",
    re.IGNORECASE,
)


def resolve_targets(refs: list[str], refs_cards: dict[str, dict]) -> dict:
    """Viewer targets for these references, from database cards only: an element in its model's current version,
    verified identity, with geometry. Everything else is skipped with a reason (never silently dropped)."""
    targets, skipped, seen = [], [], set()
    for h in refs:
        if h[0] not in "TE":
            continue
        card = refs_cards.get(h)
        el = card if card and card["kind"] == "element" else (card or {}).get("element")
        if el is None:
            skipped.append({"ref": h, "reason": "not_available"})
        elif el["identity"] == "removed":
            skipped.append({"ref": h, "reason": "element_removed"})
        elif el["identity"] == "needs_review":
            skipped.append({"ref": h, "reason": "identity_unverified"})
        elif not el["version"]:
            skipped.append({"ref": h, "reason": "not_in_current_version"})
        elif el.get("has_geometry") is False:
            skipped.append({"ref": h, "reason": "no_geometry"})
        elif (key := (el["model"]["id"], el["global_id"])) not in seen:
            seen.add(key)
            targets.append({"ref": h, "model": el["model"]["id"], "version": el["version"],
                            "global_id": el["global_id"]})  # fmt: skip
    return {"targets": targets[:MAX_TARGETS], "skipped": skipped, "more": max(0, len(targets) - MAX_TARGETS)}


MAX_TARGETS = 50


def viewer_targets(ctx: RunContext, action: dict, refs_cards: dict[str, dict]) -> dict | None:
    """The model's viewer suggestion, resolved by the server (only elements the user may see, current version)."""
    if not action or action.get("type", "none") == "none":
        return None
    return {"type": action["type"], **resolve_targets(action.get("targets", []), refs_cards)}


def offered_targets(question: str, suggestion: dict | None, refs: list[str], refs_cards: dict[str, dict]) -> dict:
    """What the interface offers as Highlight / Isolate / Focus controls. Nothing is applied automatically.
    The model's suggestion is used only when the user's own question asked for a 3D action; otherwise the controls
    target the objects the answer cites (so injected text cannot choose what is offered as the suggested view)."""
    requested = bool(VIEWER_INTENT.search(question))
    if requested and suggestion and suggestion["targets"]:
        return {"source": "suggestion", "suggested": suggestion["type"], "requested": True,
                **{k: suggestion[k] for k in ("targets", "skipped", "more")}}  # fmt: skip
    return {"source": "references", "suggested": None, "requested": requested, **resolve_targets(refs, refs_cards)}


def clean_answer_text(text: str) -> str:
    return clean(text, MAX_ANSWER_CHARS) or ""

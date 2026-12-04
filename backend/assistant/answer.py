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
from logistics import readiness
from projects.models import IfcModel, ProjectMembership
from tasks.models import Task

from .handles import PATTERN as HANDLE_PATTERN
from .handles import TEXT_REF
from .schema import validate
from .tools import RunContext, clean

Role = ProjectMembership.Role
MAX_ANSWER_CHARS = 2000
VIEWER_TYPES = ["none", "highlight", "isolate", "focus"]
STATUSES = ["answered", "no_data", "not_permitted", "needs_clarification", "refused"]
VIEWER_PATTERN = HANDLE_PATTERN.replace("[TEB]", "[TE]")  # the viewer shows tasks (via elements) and elements
UNAVAILABLE = ["not_permitted", "no_data", "truncated", "unsupported", "not_tracked"]

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["language", "status", "answer", "evidence", "viewer_action", "uncertainty", "unavailable"],
    "properties": {
        "language": {"type": "string", "enum": ["en", "fi"]},
        "status": {"type": "string", "enum": STATUSES},
        "answer": {"type": "string", "minLength": 1, "maxLength": MAX_ANSWER_CHARS,
                   "description": "Plain text. Cite objects as [T1], [E2], [B1]."},
        "evidence": {"type": "array", "maxItems": 50, "uniqueItems": True,
                     "items": {"type": "string", "pattern": HANDLE_PATTERN},
                     "description": "Handles from tool results that support the answer."},
        "viewer_action": {
            "type": "object", "additionalProperties": False, "required": ["type", "targets"],
            "properties": {"type": {"type": "string", "enum": VIEWER_TYPES},
                           "targets": {"type": "array", "maxItems": 50, "uniqueItems": True,
                                       "items": {"type": "string", "pattern": VIEWER_PATTERN}}},
        },
        "uncertainty": {"type": "string", "enum": ["none", "partial", "high"]},
        "unavailable": {
            "type": "array", "maxItems": 5,
            "items": {"type": "object", "additionalProperties": False, "required": ["topic", "reason"],
                      "properties": {"topic": {"type": "string", "maxLength": 100},
                                     "reason": {"type": "string", "enum": UNAVAILABLE}}},
        },
    },
}  # fmt: skip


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
    snap = obj.snapshots.filter(version=current).first() if current else None
    snap = snap or obj.snapshots.filter(version_id=obj.last_seen_version_id).first()
    return {
        "kind": "element",
        "model": {"id": str(model.pk), "name": model.name},
        "version": str(current.pk) if current else None,
        "global_id": obj.global_id,
        "ifc_class": obj.ifc_class,
        "name": snap.name if snap else None,
        "storey": snap.storey_name if snap else None,
        "identity": "removed" if obj.status == BimObject.Status.REMOVED else
                    ("needs_review" if obj.needs_review else "verified"),
    }  # fmt: skip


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
    return out


def viewer_targets(ctx: RunContext, action: dict, refs_cards: dict[str, dict]) -> dict | None:
    """Server-resolved viewer targets: only elements the user may see, in the model's current version."""
    if not action or action.get("type", "none") == "none":
        return None
    targets, skipped, seen = [], [], set()
    for h in action.get("targets", []):
        card = refs_cards.get(h)
        el = card if card and card["kind"] == "element" else (card or {}).get("element")
        if el is None:
            skipped.append({"ref": h, "reason": "not_available"})
            continue
        if el["identity"] == "removed":
            skipped.append({"ref": h, "reason": "element_removed"})
        elif el["identity"] == "needs_review":
            skipped.append({"ref": h, "reason": "identity_unverified"})
        elif not el["version"]:
            skipped.append({"ref": h, "reason": "not_in_open_version"})
        elif (key := (el["model"]["id"], el["global_id"])) not in seen:
            seen.add(key)
            targets.append(
                {"ref": h, "model": el["model"]["id"], "version": el["version"], "global_id": el["global_id"]}
            )
    return {"type": action["type"], "targets": targets, "skipped": skipped}


def clean_answer_text(text: str) -> str:
    return clean(text, MAX_ANSWER_CHARS) or ""

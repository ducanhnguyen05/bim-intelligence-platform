"""The operational workflow: from an extracted request to proposals, drafts and outcomes (v0.5.0 CP3.1, ADR-005 §10).

For each operation the extraction found (at most 3 per message; more is refused as a whole and the user is asked
which first), in order:

1. kind: unsupported kinds and "all tasks" requests are refused; a role that may not propose this kind is refused;
2. fields: a field the role may not change (a worker's priority, deadline, assignee, title or instructions) gets
   its own "not permitted" outcome; it is never replaced by another change (CP3 demo: a worker asking for a
   priority change was offered a status change);
3. values: each value must come from the user's own words (provenance.py, lexicon.py), an accepted suggestion, an
   edited field, the selection, a record or a documented default. Words the server cannot verify count as missing;
4. target: resolved by the server in the user's scope (resolve.py): one match, a bounded choice, or not found;
5. completeness: create_task needs a title; update_task needs at least one change (and a comment for blocked or
   reopened); reserve_material needs a quantity and a material requirement. Anything missing is asked for, with an
   AI suggestion where one was offered; the operation becomes a draft (drafts.py), never a proposal;
6. preparation: the existing proposal service (proposals.prepare_*) validates everything again and stores the
   pending proposal; its result decides the outcome.

Operations are independent: one needing information or refused does not stop the others. Nothing here executes a
change, and no model call happens here: the confirmation is a separate click on each card.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, timedelta

from django.conf import settings

from bim.models import ElementSnapshot
from logistics.models import TaskMaterialRequirement
from projects.models import ProjectMembership
from tasks.models import Task

from . import drafts as D
from . import lexicon, proposals, tools
from . import outcome as O
from . import provenance as P
from . import resolve as R
from .extraction import Extraction, Requested
from .models import AiProposal
from .policy import AssistantError
from .tools import RunContext, clean

Role = ProjectMembership.Role
KINDS = ("create_task", "update_task", "reserve_material")
TOOL = {"create_task": "propose_create_task", "update_task": "propose_update_task",
        "reserve_material": "propose_reservation"}  # fmt: skip
ALLOWED = {
    "create_task": {"title", "instructions", "priority", "deadline", "assignee", "additional_task"},
    "update_task": {"status", "comment", "priority", "deadline", "assignee", "title", "instructions"},
    "reserve_material": {"quantity", "material"},
}
UPDATE_FIELDS = ("status", "priority", "deadline", "assignee", "title", "instructions")
WORKER_FIELDS = {"status", "comment"}
BULK = re.compile(r"\b(all|every|each|kaikki|kaikkien|kaikille|jokainen|jokaisen)\b")
TASK_WORD = re.compile(r"\b(task|tasks|tehtäv\w*)\b")
MAX_PER_MESSAGE = proposals.MAX_PER_RUN


@dataclass
class Turn:
    ctx: RunContext
    message: str  # the user's message ("" for a structured draft action)
    viewer: dict | None
    refs: list[str]  # handles cited in the previous answer
    drafts: list[D.Draft]  # open drafts; updated in place
    last_draft: int = 0  # the highest draft id issued in the conversation; updated here


# --- entry points -------------------------------------------------------------------------------------------------


def handle(t: Turn, ext: Extraction) -> list[O.Outcome]:
    ops = ext.operations
    if ext.too_many or len(ops) > MAX_PER_MESSAGE:  # never prepare a part silently: the user chooses which first
        return [O.Outcome(1, "other", O.TOO_MANY, detail={"count": ext.too_many or len(ops)})]
    if not ops or all(_names_nothing(t, op) for op in ops):
        reply = _reply(t, ext)
        if reply is not None:
            ops = [reply]
        elif not ops:
            return [O.Outcome(1, "other", O.UNCLEAR)]
    out: list[O.Outcome] = []
    for op in ops:
        if _unanchored(t, op):
            continue  # nothing of it is in the user's message: the model's own addition, dropped unseen
        if op.target and t.message and not named_by_user(t, op.target):
            op = replace(op, target="")  # not the user's words (evaluate drops it too): no target of its own
        if len(ops) == 1:
            op = _anchored(t.message, op)
        draft = _draft_for(op, t.drafts, len(ops))
        out += evaluate(t, op, draft)
    if not out:
        return [O.Outcome(1, "other", O.UNCLEAR)]
    for i, o in enumerate(out, 1):
        o.n = i
    return out


# The only open draft waits for exactly one of these values; the server can take it from the whole message.
REPLY_FIELDS = ("quantity", "deadline", "priority", "status", "additional_task", "comment", "title", "instructions")
_NOT_TEXT = {"it", "that", "this", "ok", "okay", "please", "thanks", "thank", "you", "se", "sen", "sitä", "tämä",
             "selvä", "kiitos"}  # fmt: skip


def _reply(t: Turn, ext: Extraction) -> Requested | None:
    """A reply the extraction did not read as an answer ("Neljä kappaletta.", "Ikkunan karmi on vaurioitunut."),
    while one draft is open and waits for exactly one value: the message answers that draft (brief §8: "resolve the
    answer against the active draft"). The value is then verified like any other (a single quantity, date, status or
    priority word, yes or no; for a title, comment or instructions the whole message is the user's text), so a
    message that does not state it leaves the draft waiting. Never for a question, a choice between candidates, or
    a bare yes, no or cancel as text.

    The extraction may also call such a statement a question ("Ikkunan karmi on vaurioitunut kuljetuksessa."): a
    message that is not phrased as a question or a request to read something (ASKS) is still taken as the reply."""
    if len(t.drafts) != 1 or not t.message.strip() or ext.too_many:
        return None
    d = t.drafts[0]
    if d.choice or len(d.missing) != 1 or d.missing[0] not in REPLY_FIELDS:
        return None
    name, msg = d.missing[0], t.message.strip()
    if ASKS.search(msg):
        return None
    if name in P.TEXT_FIELDS:
        rest = [w for w in lexicon.tokens(msg) if not lexicon.find(lexicon.YES_NO, w) and w not in _NOT_TEXT]
        if not rest:
            return None
    return Requested(kind=d.kind, draft=d.id, fields={name: {"words": msg, "value": None}})


# A question or a request to read something: a question mark, a question word or a reading verb first, or a Finnish
# first word with the question suffix -ko/-kö ("Onko", "Tarvitaanko").
ASKS = re.compile(
    r"\?\s*$|^\W*(what|which|who|whom|whose|when|where|why|how|is|are|was|were|do|does|did|can|could|should|would|"
    r"will|has|have|show|list|find|tell|give|explain|describe|mitä|mikä|mitkä|kuka|ketkä|milloin|missä|mistä|mihin|"
    r"miksi|miten|kuinka|paljonko|montako|näytä|listaa|etsi|kerro|selitä)\b|^\W*\w+(ko|kö)\b",
    re.IGNORECASE,
)


def _names_nothing(t: Turn, op: Requested) -> bool:
    """An operation with nothing of the user's own in it: no target the message names, no value whose words are in
    the message, nothing unsupported (a suggestion is the model's text, not the user's). While one draft waits for
    one value, such an operation is the extraction's misreading of the reply, and the message is taken as the reply
    instead (gpt-oss: "Install the door closer." as a new task with that suggested title; a worker's reason as a task
    to create; "Yes, add it as an additional task." with no value). A request with a target of its own stays a
    request, and a text that is a request ("Also create a task.") is not accepted as a title (plausible_title)."""
    if op.not_supported or (op.target and named_by_user(t, op.target)):
        return False
    return not any(P.contains(t.message, f.get("words")) for f in op.fields.values())


def answers_draft(t: Turn, ext: Extraction) -> bool:
    """The message answers the only open draft although the extraction found no operation (see _reply)."""
    return not ext.operations and _reply(t, ext) is not None


ENUM_TABLES = {"status": lexicon.STATUS, "priority": lexicon.PRIORITY}


def _anchored(message: str, op: Requested) -> Requested:
    """A status or priority whose words the extraction copied inexactly ("estyksi" for the user's "estetyksi"): when
    the message names exactly one value of that field and it is the value the extraction gave, the message's own
    words are used. The value still follows from the user's words; otherwise the field stays unverified. Only for a
    message with one operation, so a value meant for another operation is never moved."""
    fields = dict(op.fields)
    for name, table in ENUM_TABLES.items():
        spec = fields.get(name)
        if not spec or not spec.get("words") or not message or P.contains(message, spec["words"]):
            continue
        found = lexicon.spans(table, message)
        if len({v for v, _ in found}) == 1 and spec.get("value") == found[0][0]:
            fields[name] = {**spec, "words": found[0][1]}
    return replace(op, fields=fields) if fields != op.fields else op


def _unanchored(t: Turn, op: Requested) -> bool:
    """An operation naming a target the user did not name, with no value from the message and no open draft: the
    extraction added it (a hallucination, or text steering the model). It is not shown, asked about or prepared."""
    if not op.target or named_by_user(t, op.target) or isinstance(op.draft, int) or op.not_supported:
        return False
    return not any(P.contains(t.message, f.get("words")) for f in op.fields.values())


def _draft_for(op: Requested, drafts: list[D.Draft], count: int) -> D.Draft | None:
    if isinstance(op.draft, int):
        found = next((d for d in drafts if d.id == op.draft), None)
        if found is not None and (op.kind in (found.kind, "other") or _only_of(op, found.kind)):
            return found
    if count != 1 or op.target or not op.fields:
        return None
    if len(drafts) == 1 and op.kind in (drafts[0].kind, "other"):
        return drafts[0]  # an answer to the only open question, without the draft number
    # Several drafts open: the only one of this kind that waits for one of the values given.
    waiting = [d for d in drafts if d.kind == op.kind and set(d.missing) & set(op.fields)]
    return waiting[0] if len(waiting) == 1 else None


def _only_of(op: Requested, kind: str) -> bool:
    """Every value given belongs only to the draft's kind (e.g. "add another task" only to a new task), so the
    extraction mislabelled the kind of its answer; a value both kinds have never moves to the draft."""
    others = set().union(*(ALLOWED[k] for k in KINDS if k != kind))
    return bool(op.fields) and all(f in ALLOWED[kind] and f not in others for f in op.fields)


def apply_action(t: Turn, action: dict) -> list[O.Outcome]:
    """A structured interaction on a draft: accept a suggestion, set a field, choose a candidate, or cancel.
    No model is involved; the draft is then evaluated again."""
    if not isinstance(action, dict):
        raise AssistantError(400, "invalid_action", "draft_action must be an object.")
    draft = next((d for d in t.drafts if d.id == action.get("draft")), None)
    if draft is None:
        raise AssistantError(409, "draft_expired", "This draft is no longer open. Ask again.")
    kind, fieldname = action.get("action"), action.get("field")
    if kind == "cancel":
        t.drafts.remove(draft)
        return [O.Outcome(1, draft.kind, "cancelled")]
    if kind == "accept":
        text = draft.suggestions.get(fieldname)
        if not text:
            raise AssistantError(400, "invalid_action", "There is no suggestion for this field.")
        draft.values[fieldname] = {"v": text, "p": P.ACCEPTED}
        draft.suggestions.pop(fieldname, None)
    elif kind == "set":
        worker_update = t.ctx.role == Role.WORKER and draft.kind == "update_task"
        if fieldname not in ALLOWED[draft.kind] or (worker_update and fieldname not in WORKER_FIELDS):
            raise AssistantError(400, "invalid_action", "This field cannot be set here.")
        draft.values[fieldname] = {"v": _typed(t.ctx, fieldname, action.get("value")), "p": P.EDITED}
        draft.suggestions.pop(fieldname, None)
    elif kind == "choose":
        ref = action.get("choice")
        if not isinstance(ref, str) or ref not in draft.candidates:
            raise AssistantError(400, "invalid_action", "Choose one of the offered options.")
        if draft.choice == "target":
            draft.target, draft.target_source = ref, P.USER
        elif draft.choice == "material":
            draft.values["material"] = {"v": ref, "p": P.USER}
        elif draft.choice == "assignee":
            draft.values["assignee"] = {"v": ref, "p": P.USER}
        draft.candidates, draft.choice = [], ""
    else:
        raise AssistantError(400, "invalid_action", "Unknown action.")
    return evaluate(t, Requested(kind=draft.kind), draft)


def _typed(ctx: RunContext, name, value):
    """A value the user typed into a draft field, checked like any other input."""
    bad = AssistantError(400, "invalid_value", f"This value cannot be used for {str(name)[:20]}.")
    if name in ("title", "instructions", "comment"):
        text = (clean(value, P.MAX_TEXT[name] + 1) or "").strip() if isinstance(value, str) else ""
        if not text or len(text) > P.MAX_TEXT[name]:
            raise bad
        return text
    if name == "quantity":
        found = lexicon.quantities(str(value)) if isinstance(value, (str, int, float)) else []
        if len(found) != 1 or found[0] <= 0:
            raise bad
        return str(found[0])
    if name == "deadline":
        try:
            return date.fromisoformat(value).isoformat() if isinstance(value, str) and len(value) == 10 else None
        except ValueError:
            raise bad from None
    if name == "priority" and value in lexicon.PRIORITY_ORDER:
        return value
    if name == "status" and value in Task.Status.values:
        return value
    if name == "assignee" and isinstance(value, str):
        if value == "unassigned":
            return value
        if value in {u for _, u in R.workers(ctx)} or R.resolve_worker(ctx, value).state == R.OK:
            return value
    if name == "additional_task" and value in (True, False, "yes", "no"):
        return value in (True, "yes")
    raise bad


# --- one operation ------------------------------------------------------------------------------------------------


def evaluate(t: Turn, op: Requested, draft: D.Draft | None) -> list[O.Outcome]:
    if op.target and t.message and not named_by_user(t, op.target):
        op = replace(op, target="")  # not the user's words: never resolved, never kept on a draft
    ctx = t.ctx
    kind = draft.kind if draft else op.kind
    words = (op.target or (draft.target_words if draft else ""))[:200]
    base = {"kind": kind if kind in KINDS else "other", "words": words}
    if kind not in KINDS or (op.not_supported and not op.fields and not draft):
        return [O.Outcome(0, "other", O.UNSUPPORTED)]  # the model's description is never echoed
    if kind != "create_task" and BULK.search(lexicon.norm(op.target)) and TASK_WORD.search(lexicon.norm(op.target)):
        return [O.Outcome(0, **base, state=O.UNSUPPORTED, reason="bulk")]
    if not proposals.can_propose(ctx.role, kind):
        if draft:
            t.drafts.remove(draft)
        return [O.Outcome(0, **base, state=O.NOT_PERMITTED, reason="kind")]
    out: list[O.Outcome] = []
    # A field counts as asked only if its words are in the user's message: a value the model added (CP3: a status
    # change offered for a priority request) is dropped, never asked about and never refused in the user's name.
    # A required field dropped this way is asked for below, as if it had not been given.
    asked = {f: v for f, v in op.fields.items() if f in ALLOWED[kind] and P.contains(t.message, v.get("words"))}
    if kind == "update_task" and ctx.role == Role.WORKER and set(asked) - WORKER_FIELDS:
        forbidden = sorted(set(asked) - WORKER_FIELDS, key=UPDATE_FIELDS.index)
        out.append(O.Outcome(0, **base, state=O.NOT_PERMITTED, reason="fields", detail={"fields": forbidden}))
        asked = {f: v for f, v in asked.items() if f in WORKER_FIELDS}
        if not asked and not draft:
            return out  # nothing else was asked for: no substitute change
    if draft:
        t.drafts.remove(draft)
    values = {k: dict(v) for k, v in (draft.values if draft else {}).items()}
    for v in values.values():
        if v["p"] == P.USER:
            v["p"] = P.DRAFT  # verified in an earlier message of this draft
    suggestions = dict(draft.suggestions) if draft else {}
    suggestions.update({k: clean(v, 200) for k, v in op.suggestions.items() if k in P.TEXT_FIELDS and k in
                        ALLOWED[kind] | {"comment"}})  # fmt: skip
    rel: dict = {}
    unverified = _verify(t, kind, asked, values, rel, words)

    # Target
    target = _target(t, kind, op, draft, words)
    if isinstance(target, O.Outcome):
        if target.state in O.WAITING:
            # Ask for everything at once: the element or task, and what is already known to be missing.
            more = [f for f in [*(["title"] if kind == "create_task" and "title" not in values else []), *unverified]
                    if f not in target.missing]  # fmt: skip
            target.missing = [*target.missing, *dict.fromkeys(more)]
            target.suggestions = {k: v for k, v in suggestions.items() if k in target.missing}
            _keep(t, kind, target, None, "", words, values, suggestions, [])
        return [*out, target]
    handle, label, source = target

    # Values that depend on the target's current state
    task = Task.objects.filter(pk=ctx.handles.resolve(handle, "T")).first() if handle[0] == "T" else None
    if "priority_step" in rel and task is not None:
        p = lexicon.stepped(task.priority, rel["priority_step"])
        if p is None:
            return [*out, O.Outcome(0, **base, target=label, state=O.INVALID, reason="no_change")]
        values["priority"] = {"v": p, "p": P.USER}
    if "deadline_shift" in rel and task is not None:
        if task.deadline is None:
            unverified.append("deadline")
            rel["no_deadline"] = True
        else:
            values["deadline"] = {"v": (task.deadline + timedelta(days=rel["deadline_shift"])).isoformat(),
                                  "p": P.USER}  # fmt: skip
    # Completeness
    missing = list(dict.fromkeys(unverified))
    choice: tuple[str, list[dict]] | None = rel.get("assignee_choice")
    if kind == "create_task" and "title" not in values:
        missing = ["title", *[m for m in missing if m != "title"]]  # once, first (an unverified title is listed)
    if kind == "update_task" and not any(f in values for f in UPDATE_FIELDS) and not missing:
        missing.append("change")
    if kind == "reserve_material":
        if "quantity" not in values and "quantity" not in missing:
            missing.append("quantity")
        if "material" not in values:
            req = R.resolve_requirement(ctx.handles.resolve(handle, "T"), (asked.get("material") or {}).get("words"))
            if req.state == R.NOT_FOUND:
                return [*out, O.Outcome(0, **base, target=label, state=O.NOT_FOUND, reason="requirement")]
            if req.state == R.OK:
                m = TaskMaterialRequirement.objects.get(pk=req.pk).material_id
                values["material"] = {"v": ctx.handles.handle("M", m), "p": P.USER if asked.get("material")
                                      else P.RECORD}  # fmt: skip
            else:
                choice = ("material", [_material_candidate(ctx, pk) for pk in req.candidates])
    if missing or choice:
        o = O.Outcome(0, **base, target=label, state=O.CHOOSE if choice else O.NEEDS, missing=missing,
                      suggestions={k: v for k, v in suggestions.items() if k in missing})  # fmt: skip
        if choice:
            o.choice, o.candidates = choice
        if "comment" in missing:
            o.detail["comment_for"] = "blocked" if (values.get("status") or {}).get("v") == "blocked" else "reopen"
        if rel.get("no_deadline"):
            o.detail["no_deadline"] = True
        _keep(t, kind, o, handle, source, words, values, suggestions, [])
        return [*out, o]
    return [*out, _prepare(t, kind, handle, label, source, values, suggestions, words)]


def _verify(t: Turn, kind: str, asked: dict, values: dict, rel: dict, target_words: str) -> list[str]:
    """Derive each asked value from the user's words. Returns the fields that could not be verified."""
    ctx, msg, bad = t.ctx, t.message, []
    for name, spec in asked.items():
        words, claimed = spec.get("words") or "", spec.get("value")
        if not P.contains(msg, words):
            bad.append(name)
            continue
        if name in P.TEXT_FIELDS:
            text = P.user_text(msg, words, name)
            if text is None or (name == "title" and not P.plausible_title(text, target_words)):
                bad.append(name)
            else:
                values[name] = {"v": text, "p": P.USER}
        elif name == "status":
            found = lexicon.statuses(words)
            if len(found) == 1:
                values[name] = {"v": found[0], "p": P.USER}
            else:
                bad.append(name)
        elif name == "priority":
            found = lexicon.priorities(words)
            if len(found) == 1:
                values[name] = {"v": found[0], "p": P.USER}
            elif not found and (step := lexicon.priority_step(words)) is not None and kind == "update_task":
                rel["priority_step"] = step
            else:
                bad.append(name)
        elif name == "deadline":
            if lexicon.removes_deadline(words):
                values[name] = {"v": None, "p": P.USER}
                continue
            found = lexicon.dates(words, ctx.today)
            iso = {d.isoformat() for d in found}
            if claimed in iso:
                values[name] = {"v": claimed, "p": P.USER}
            elif len(found) == 1:
                values[name] = {"v": found.pop().isoformat(), "p": P.USER}
            elif not found and (shift := lexicon.shift_days(words)) and kind == "update_task":
                rel["deadline_shift"] = shift
            else:
                bad.append(name)
        elif name == "quantity":
            found = lexicon.quantities(words)
            numbers = {str(q.normalize()) for q in found}
            claim = str(lexicon.quantities(str(claimed))[0].normalize()) if claimed and lexicon.quantities(
                str(claimed)) else None  # fmt: skip
            if claim and claim in numbers and float(claim) > 0:
                values[name] = {"v": claim, "p": P.USER}
            elif len(numbers) == 1 and float(next(iter(numbers))) > 0:
                values[name] = {"v": next(iter(numbers)), "p": P.USER}
            else:
                bad.append(name)
        elif name == "assignee":
            if lexicon.unassigns(words):
                values[name] = {"v": "unassigned", "p": P.USER}
                continue
            res = R.resolve_worker(ctx, words)
            if res.state == R.OK:
                values[name] = {"v": _username(res.pk), "p": P.USER}
            elif res.state == R.CHOOSE:
                rel["assignee_choice"] = ("assignee", [{"ref": _username(pk), "label": _username(pk)}
                                                       for pk in res.candidates])  # fmt: skip
            else:
                bad.append(name)
        elif name == "additional_task":
            answer = lexicon.yes_no(words)
            if answer == "yes":
                values[name] = {"v": True, "p": P.USER}
            elif answer is None:
                bad.append(name)
            # "no": nothing to record; the draft keeps asking, and the user can cancel it
        elif name == "material":
            pass  # resolved against the task's requirements once the task is known
    return bad


def _username(pk) -> str:
    from django.contrib.auth import get_user_model

    return get_user_model().objects.values_list("username", flat=True).get(pk=pk)


def named_by_user(t: Turn, words: str) -> bool:
    """The target words come from the user: words of the message, a pronoun or a reference of the previous answer,
    or the selection when the message speaks of it. Anything else is the model's addition and is not resolved."""
    w = lexicon.norm(words).strip()
    if R.SELECTED.search(w):
        return bool(R.SELECTED.search(lexicon.norm(t.message)))
    if re.fullmatch(r"[te][1-9]\d{0,3}", w):
        return w.upper() in t.refs
    return w in R.PRONOUNS or P.mentions(t.message, words)


def _target(t: Turn, kind: str, op: Requested, draft: D.Draft | None, words: str):
    """(handle, label, source) or a waiting/refusing Outcome."""
    ctx = t.ctx
    base = {"kind": kind, "words": words}
    prefix = "E" if kind == "create_task" else "T"
    if draft and draft.target and not op.target:
        pk = ctx.handles.resolve(draft.target, prefix)
        res = R.Resolution(R.OK, pk, draft.target_source or P.USER) if pk else R.Resolution(R.NOT_FOUND)
        if prefix == "T" and pk and not (R.task_scope(ctx, kind) or Task.objects.none()).filter(pk=pk).exists():
            res = R.Resolution(R.NOT_FOUND)  # access changed since the draft was made
    elif prefix == "E":
        res = R.resolve_element(ctx, words, t.viewer)
    else:
        scope = R.task_scope(ctx, kind)
        res = R.resolve_task(ctx, words, scope, t.refs) if scope is not None else R.Resolution(R.NOT_FOUND)
    if res.state == R.OK:
        handle = ctx.handles.handle(prefix, res.pk)
        return handle, _label(ctx, prefix, res.pk), res.source
    if res.state == R.MISSING:
        return O.Outcome(0, **base, state=O.NEEDS, missing=["target"])
    if res.state == R.NOT_FOUND:
        return O.Outcome(0, **base, state=O.NOT_FOUND, reason="element" if prefix == "E" else "task")
    if res.state == R.TOO_MANY:
        return O.Outcome(0, **base, state=O.CHOOSE, reason="too_many_matches", missing=["target"])
    cands = [{"ref": ctx.handles.handle(prefix, pk), "label": _label(ctx, prefix, pk)} for pk in res.candidates]
    return O.Outcome(0, **base, state=O.CHOOSE, choice="target", candidates=cands)


def _label(ctx: RunContext, prefix: str, pk) -> str:
    if prefix == "T":
        return Task.objects.filter(pk=pk).values_list("title", flat=True).first() or ""
    snap = (ElementSnapshot.objects.filter(bim_object_id=pk, version__in=ctx.usable_versions())
            .values_list("name", flat=True).first())  # fmt: skip
    return snap or ""


def _material_candidate(ctx: RunContext, req_pk) -> dict:
    r = TaskMaterialRequirement.objects.select_related("material").get(pk=req_pk)
    return {"ref": ctx.handles.handle("M", r.material_id), "label": f"{r.material.code} ({r.material.name})"}


def _keep(t, kind, o: O.Outcome, handle, source, words, values, suggestions, unverified) -> None:
    """Store the waiting operation as a draft (never confirmable) and link the outcome to it."""
    d = D.new(t.drafts, kind, t.last_draft)
    t.last_draft = d.id
    d.target, d.target_source, d.target_words = handle, source, words
    d.values = {k: v for k, v in values.items() if v["p"] in P.CONFIRMABLE}
    d.missing = list(dict.fromkeys([*o.missing, *unverified]))
    d.suggestions = {k: v for k, v in suggestions.items() if k in d.missing}
    if o.candidates:
        d.candidates, d.choice = [c["ref"] for c in o.candidates], o.choice
    t.drafts.append(d)
    t.drafts[:] = D.keep(t.drafts)
    o.draft = d.id if d in t.drafts else None


# --- preparation through the proposal service ---------------------------------------------------------------------

STOCK_REASONS = {"insufficient_stock", "not_approved", "task_completed", "proposal_limit", "pending_limit"}
ELEMENT_REASONS = {"element_unavailable", "element_removed", "element_needs_review"}


def _args(kind: str, handle: str, values: dict) -> dict:
    v = {k: x["v"] for k, x in values.items()}
    if kind == "create_task":
        args = {"element": handle, "title": v["title"]}
        for k in ("instructions", "priority", "deadline", "assignee"):
            if v.get(k) not in (None, ""):
                args[k] = v[k]
        if v.get("additional_task"):
            args["additional_task"] = True
        return args
    if kind == "update_task":
        args = {"task": handle}
        for k in UPDATE_FIELDS + ("comment",):
            if k in v:
                args[k] = "none" if (k == "deadline" and v[k] is None) else v[k]
        return args
    return {"task": handle, "material": v["material"], "quantity": float(v["quantity"])}


def _prepare(t: Turn, kind, handle, label, source, values, suggestions, words) -> O.Outcome:
    ctx = t.ctx
    base = {"kind": kind, "words": words, "target": label}
    prov = {k: x["p"] for k, x in values.items()}
    prov["target"] = source
    for k in ("priority", "assignee", "deadline"):  # normal priority, unassigned, no deadline
        if kind == "create_task" and k not in values:
            prov[k] = P.DEFAULT
    ctx.operations, ctx.provenance = True, prov
    try:
        result, _ = tools.execute(ctx, TOOL[kind], _args(kind, handle, values))
    finally:
        ctx.provenance = None
    data = result.data
    if result.status == "proposed":
        pk = ctx.proposals[-1]
        p = AiProposal.objects.get(pk=pk)
        o = O.Outcome(0, **base, state=O.ALREADY if data.get("already_pending") else O.PREPARED, proposal=str(pk))
        if kind == "update_task":
            o.changes = p.preview.get("changes", [])
        elif kind == "create_task":
            o.summary = {"title": p.preview["title"]}
        else:
            o.summary = {"quantity": p.preview["quantity"], "unit": p.preview["requirement"]["unit"],
                         "code": p.preview["requirement"]["code"]}  # fmt: skip
        return o
    if result.status == "needs_clarification":
        missing = [m for m in data.get("missing") or [] if m in D.FIELDS] or ["change"]
        o = O.Outcome(0, **base, state=O.NEEDS, missing=missing,
                      suggestions={k: v for k, v in suggestions.items() if k in missing})  # fmt: skip
        if "additional_task" in missing:
            o.detail["existing"] = [x["title"] for x in data.get("existing_tasks") or []][:5]
        if "comment" in missing:
            o.detail["comment_for"] = "blocked" if (values.get("status") or {}).get("v") == "blocked" else "reopen"
        if "material" in missing and data.get("requirements"):
            o.state, o.choice = O.CHOOSE, "material"
            o.candidates = [{"ref": r["material"], "label": r["code"]} for r in data["requirements"]][:5]
        _keep(t, kind, o, handle, source, words, values, suggestions, [])
        return o
    if result.status == "ambiguous":
        cands = [{"ref": h, "label": _label(ctx, "T", ctx.handles.resolve(h, "T"))} for h in data.get("tasks", [])]
        o = O.Outcome(0, **base, state=O.CHOOSE, choice="target", candidates=cands[:5])
        _keep(t, kind, o, None, "", words, values, suggestions, [])
        return o
    if result.status == "not_found":
        reason = "requirement" if kind == "reserve_material" and "requirement" in (data.get("detail") or "") else ""
        return O.Outcome(0, **base, state=O.NOT_FOUND, reason=reason or ("element" if kind == "create_task"
                                                                           else "task"))  # fmt: skip
    reason = data.get("reason") or ""
    if result.status == "refused" and reason == "not_permitted":
        return O.Outcome(0, **base, state=O.NOT_PERMITTED, reason="kind")
    if result.status == "refused" and reason in STOCK_REASONS:
        detail = {k: str(data[k]) for k in ("available", "unit") if k in data}
        return O.Outcome(0, **base, state=O.INVALID, reason=reason, detail=detail)
    if result.status == "refused" and reason in ELEMENT_REASONS:
        return O.Outcome(0, **base, state=O.INVALID, reason="element_problem")
    errors = " ".join(data.get("errors") or [])
    if "no_change" in errors:
        reason = "no_change"
    elif "cannot become" in errors:
        reason = "invalid_transition"
    elif "still missing" in errors:
        reason = "quantity_too_large"
    else:
        reason = "invalid"
    return O.Outcome(0, **base, state=O.INVALID, reason=reason)


def refs_for_turn(outcomes: list[O.Outcome], t: Turn) -> list[str]:
    """Handles worth keeping for follow-ups ("set its deadline too"): the resolved targets of this answer."""
    out = []
    for o in outcomes:
        if o.proposal:
            p = AiProposal.objects.filter(pk=o.proposal).values_list("args", flat=True).first() or {}
            if p.get("task_id"):
                out.append(t.ctx.handles.handle("T", p["task_id"]))
    return list(dict.fromkeys(out))[:10]


def configured_limit() -> int:
    return settings.AI_MAX_PENDING_PROPOSALS

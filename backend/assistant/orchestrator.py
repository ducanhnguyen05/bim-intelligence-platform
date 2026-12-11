"""The assistant: one entry point, two workflows (ADR-005; §10 for CP3.1).

ask(): membership → policy (no fallback) → conversation (re-authorized) → route (route.py) → workflow:
- read_only: the bounded tool loop below, with read tools only (no proposal tool is ever offered), and a validated
  final answer; an answer claiming a change it cannot have made is replaced with the server's text;
- operational: one structured extraction call (extraction.py), then the server's own checks and the existing
  proposal services (operations.py); the answer text is composed by the server from what happened (outcome.py).
  If the extraction finds only a question, the read-only loop answers it (operational_to_read);
- draft_action and chat_confirmation: no model call at all.

Loop rules (CP0 configuration):
- tool_choice "required" on every model call; the named final_answer from the second-to-last allowed call on (so
  one repair of an invalid final answer still fits), after the tool-call limit, or when the model repeats an
  identical call twice (stall);
- every limit includes repair attempts, repeated calls and the forced final round:
  MAX_MODEL_CALLS model calls, MAX_TOOL_CALLS tool calls, MAX_REPAIRS repairs, the run deadline;
- plain text, malformed calls, invalid final answers and truncated output (finish_reason "length") are never shown
  to the user: they get a bounded repair, then a controlled error (ai_incomplete);
- unknown tools, tools outside the role's registry and invalid arguments are answered with an error result and
  never executed; a repeated identical call gets the earlier result back;
- before every model call, before every tool execution and before the answer is returned, the project policy and
  the user's role are read again from the database (policy.recheck);
- the model is never a security boundary: every tool enforces the user's own permissions on its own.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field

from django.conf import settings
from django.utils import timezone

from bim.models import ElementSnapshot
from projects import access
from projects.models import ModelVersion

from . import answer, context, conversation, extraction, limits, operations, policy, proposals, route, semantics, tools
from . import drafts as D
from . import outcome as O
from .models import AiRun
from .policy import AssistantError
from .providers import ProviderError

log = logging.getLogger("assistant")

MAX_MODEL_CALLS = 6  # including repairs and the forced final round
MAX_TOOL_CALLS = 10  # including invalid, refused and repeated calls
MAX_REPAIRS = 2
MAX_RESULTS_BYTES = 16_000  # all tool results of one run, serialized
MAX_QUESTION_CHARS = 2000
LANGUAGES = ("en", "fi")
FINAL = {"type": "function", "function": {"name": "final_answer"}}
NOTE_PLAIN = "[server] Plain text is not shown to the user. Call a tool, or call final_answer with your answer."
NOTE_LENGTH = "[server] Your previous reply was cut off because it was too long. Reply again, shorter."
DUPLICATE = {"result": "duplicate", "detail": "You already made this exact call; its result is above. Do not repeat "
             "it: use a different filter or call final_answer."}  # fmt: skip
COMPACTED = {"result": "too_large", "detail": "This result did not fit in what can be read at once and was left out. "
             "Use narrower filters, or answer with what you have and set uncertainty to partial."}  # fmt: skip


@dataclass
class Ask:
    user: object
    project_id: object
    question: object
    language: object = "en"
    conversation: object = None
    run_id: object = None
    session_key: str | None = None
    viewer: object = None  # {"version": <uuid of the open model version>, "selected": <GlobalId>} from the client
    draft_action: object = None  # CP3.1: {"draft", "action", "field", "value" | "choice"} from a draft's controls


@dataclass
class Stats:
    model_calls: int = 0
    tool_calls: int = 0
    repairs: int = 0
    forced_final: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    max_prompt_tokens: int = 0
    token_count: str = ""
    history_turns_dropped: int = 0
    results_compacted: int = 0
    tools: list[dict] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)
    signals: list = field(default_factory=list)  # semantics.Signal: what the server knows about missing data


def _incomplete() -> AssistantError:
    return AssistantError(502, "ai_incomplete", "The assistant could not produce a valid answer. Try rephrasing.")


def _question(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AssistantError(400, "invalid_question", "Ask a question.")
    text = tools.clean(value, MAX_QUESTION_CHARS + 1) or ""
    if len(text) > MAX_QUESTION_CHARS:
        raise AssistantError(400, "invalid_question", f"Questions can be at most {MAX_QUESTION_CHARS} characters.")
    return text


def _run_id(value) -> uuid.UUID:
    if value in (None, ""):
        return uuid.uuid4()
    try:
        rid = uuid.UUID(str(value))
    except ValueError:
        raise AssistantError(400, "invalid_run_id", "run_id must be a UUID.") from None
    if AiRun.objects.filter(pk=rid).exists():
        raise AssistantError(409, "run_id_used", "This run_id was already used.")
    return rid


PROMPTS = {route.READ: context.PROMPT_VERSION, route.OPERATIONAL: extraction.PROMPT_VERSION,
           route.TO_READ: f"{extraction.PROMPT_VERSION}+{context.PROMPT_VERSION}", route.DRAFT_ACTION: "",
           route.CHAT_CONFIRMATION: ""}  # fmt: skip


def _require_tools(role: str) -> None:
    """Fail closed: a role nobody decided about has no registered tools, and then nothing is sent to a model."""
    if not tools.registry(role):
        raise AssistantError(403, "ai_role_unsupported", "The assistant is not available for your role.")


def ask(req: Ask) -> dict:
    project = access.get_project(req.user, req.project_id)  # 404 for non-members
    role = access.role_in(req.user, project)
    decision = policy.decide(project)
    if not decision.enabled:
        raise policy.DISABLED
    _require_tools(role)
    provider = decision.provider
    action = req.draft_action
    question = "" if action is not None and req.question in (None, "") else _question(req.question)
    if req.language not in LANGUAGES:
        raise AssistantError(400, "invalid_language", "language must be en or fi.")
    try:
        conv = conversation.load(req.conversation, user_id=req.user.pk, session_key=req.session_key,
                                 project_id=project.pk, role=role)  # fmt: skip
    except conversation.ConversationReset as e:
        raise AssistantError(
            409, "conversation_reset", "The conversation was reset. Ask again.", reason=e.reason
        ) from e
    ctx = tools.RunContext(req.user, project, role, conv.handles, timezone.localdate())
    if conv.handles.table and answer.authorized_ids(ctx, conv.handles.table) != set(conv.handles.table):
        # Access changed since these references were shown: nothing retained may be sent to the model again.
        raise AssistantError(409, "conversation_reset", "Your access changed. The conversation was reset.",
                             reason="access_changed")  # fmt: skip
    viewer = viewer_context(ctx, req.viewer)
    workflow = route.route(question, conv.drafts, action=action is not None,
                           waiting_proposals=proposals.has_pending(req.user, project))  # fmt: skip
    ctx.operations = False  # proposal tools: only inside the operational workflow's own preparation step
    uses_model = workflow in (route.READ, route.OPERATIONAL)
    if uses_model:
        limits.check_daily_tokens(req.user)
    run_id = _run_id(req.run_id)
    with limits.slot() if uses_model else contextlib.nullcontext():
        if uses_model and not provider.available():
            raise AssistantError(503, "ai_unavailable", "The assistant's model server is not available right now.")
        run = AiRun.objects.create(id=run_id, user=req.user, project=project, role=role, provider=provider.info.name,
                                   model=provider.info.model, prompt_version=PROMPTS[workflow], workflow=workflow,
                                   language=req.language)  # fmt: skip
        started = time.monotonic()
        stats = Stats()
        ctx.run_id, ctx.provider = run_id, provider.info
        run_args = (ctx, provider, question, req.language, conv, run_id, started, stats, viewer)
        try:
            response = None
            if workflow in (route.OPERATIONAL, route.DRAFT_ACTION):
                response = _operational(*run_args, action)
                if response is None:  # the extraction found a question: answered by the read-only workflow
                    workflow = route.TO_READ
                    run.workflow, run.prompt_version = workflow, PROMPTS[workflow]
            if workflow == route.CHAT_CONFIRMATION:
                response = _chat_confirmation(ctx, question, req.language, conv, run_id)
            elif response is None:
                response = _read(*run_args, workflow)
            policy.recheck(req.user, project.pk, role)  # before anything is returned
            response["workflow"] = workflow
            conv.turns = conv.turns[-conversation.MAX_TURNS :]
            response["drafts"] = [_draft_view(d) for d in D.keep(conv.drafts)]
            response["conversation"] = conversation.issue(conv, user_id=req.user.pk, session_key=req.session_key,
                                                          project_id=project.pk, role=role)  # fmt: skip
        except AssistantError as e:
            proposals.abandon_run(run_id)  # never shown to the user: never confirmable
            _finish(
                run, stats, started, AiRun.Status.CANCELLED if e.code == "ai_cancelled" else AiRun.Status.ERROR, e.code
            )
            if settings.AI_EVAL_TRACE:  # evaluation only: what the model did before the run failed
                e.extra["trace"] = stats.trace
            raise
        except ProviderError as e:
            proposals.abandon_run(run_id)
            code = {"timeout": "ai_timeout", "context_too_long": "ai_context_too_large"}.get(e.code, "ai_unavailable")
            _finish(run, stats, started, AiRun.Status.ERROR, code)
            log.warning("assistant run %s: provider error %s (%s)", run_id, e.code, e.detail)
            status = {"ai_timeout": 504, "ai_context_too_large": 422}.get(code, 503)
            raise AssistantError(status, code, "The assistant's model server could not answer. Try again later.") from e
        except Exception:
            proposals.abandon_run(run_id)
            _finish(run, stats, started, AiRun.Status.ERROR, "internal_error")
            raise
        _finish(run, stats, started, AiRun.Status.OK, "")
    response["provider"] = {"name": provider.info.name, "model": provider.info.model, "label": provider.info.label,
                            "is_ai": provider.info.is_ai}  # fmt: skip
    response["usage"] = _usage(stats, run)
    if settings.AI_EVAL_TRACE:
        response["trace"] = stats.trace
    return response


NO_TARGETS = {"source": "references", "suggested": None, "requested": False, "targets": [], "skipped": [], "more": 0}


def _read(ctx, provider, question, language, conv, run_id, started, stats, viewer, workflow) -> dict:
    """The read-only workflow: the bounded tool loop with read tools only and a validated final answer."""
    final = _loop(ctx, provider, question, language, conv, run_id, started, stats, viewer)
    policy.recheck(ctx.user, ctx.project.pk, ctx.role)
    refs = answer.referenced(final)
    cards = answer.cards(ctx, refs)
    suggestion = answer.viewer_targets(ctx, final["viewer_action"], cards)
    status = semantics.status(final["status"], stats.signals)
    text = answer.clean_answer_text(final["answer"])
    if O.claims_change(text):
        # This workflow cannot prepare anything (no proposal tool), so the claim is false by construction (CP3
        # demo). The server's text replaces it; the references stay for the user to check.
        stats.trace.append({"event": "claim_replaced"})
        text = O.T[language]["claim"]
        status = "refused" if status == "answered" else status
    if (kept := O.without_amounts(text)) is not None:
        stats.trace.append({"event": "amount_removed"})
        text = kept or O.T[language]["no_amounts"]
    server = semantics.server_entries(question, ctx.role, stats.signals, language)
    if (explained := semantics.explain(text, server, language)) is not None:
        stats.trace.append({"event": "restriction_explained"})
        text = explained
    proposals.abandon_run(run_id, "answer_refused")  # defensive: there is no proposal tool here, so none can exist
    response = {
        "run_id": str(run_id),
        "status": status,
        "language": final["language"],
        "answer": {"text": text, "segments": answer.segments(text)},
        "references": cards,
        "evidence": final["evidence"],
        "viewer_action": suggestion,
        "viewer_targets": answer.offered_targets(question, suggestion, answer.cited(final), cards),
        "uncertainty": final["uncertainty"],
        "proposals": [],
        # The message went to the operational workflow first: the panel then states that nothing was prepared.
        "operation": workflow == route.TO_READ,
        "operations": [],
        "unavailable": semantics.merge(final["unavailable"], server, ctx.role),
    }  # fmt: skip
    conv.turns.append({"q": question, "a": text[: conversation.MAX_ANSWER_CHARS], "lang": language,
                       "refs": [r for r in refs if r in cards], "op": workflow == route.TO_READ,
                       "st": final["status"], "w": workflow, "np": 0})  # fmt: skip
    return response


def _operational(ctx, provider, question, language, conv, run_id, started, stats, viewer, action) -> dict | None:
    """The operational workflow (or a draft action). None: the message is a question for the read-only workflow."""
    shown = _previous_refs(conv)
    turn = operations.Turn(ctx, question, viewer, shown, conv.drafts, conv.last_draft)
    if action is not None:
        outcomes = operations.apply_action(turn, action)
        asked = _action_label(action)
    else:
        if limits.cancelled(ctx.user.pk, run_id):
            raise AssistantError(409, "ai_cancelled", "The question was cancelled.")
        policy.recheck(ctx.user, ctx.project.pk, ctx.role)
        msgs = extraction.messages(ctx, question, conv.drafts, _ref_labels(ctx, shown), viewer)
        ext = extraction.extract(ctx, provider, msgs, stats, started + settings.AI_RUN_DEADLINE_SECONDS)
        # A question goes to the read-only workflow; a statement answering the only open draft stays here.
        question_only = ext.request == "question" and not ext.operations and not ext.too_many
        if question_only and not operations.answers_draft(turn, ext):
            return None
        if limits.cancelled(ctx.user.pk, run_id):
            raise AssistantError(409, "ai_cancelled", "The question was cancelled.")
        policy.recheck(ctx.user, ctx.project.pk, ctx.role)  # before any proposal is prepared
        outcomes = operations.handle(turn, ext)
        asked = question
    conv.last_draft = turn.last_draft
    status = O.status(outcomes)
    text = O.text(language, outcomes)
    cards = proposals.cards_for_run(ctx.user, run_id)  # from the database: the text counts the same records
    ready = sum(o.state in O.READY for o in outcomes)
    stats.trace.append({"event": "outcomes", "states": [o.state for o in outcomes]})
    conv.turns.append({"q": asked, "a": text[: conversation.MAX_ANSWER_CHARS], "lang": language,
                       "refs": operations.refs_for_turn(outcomes, turn), "op": True, "st": status,
                       "w": route.DRAFT_ACTION if action is not None else route.OPERATIONAL, "np": ready})  # fmt: skip
    return {
        "run_id": str(run_id),
        "status": status,
        "language": language,
        "answer": {"text": text, "segments": [{"text": text}]},  # stored names are never parsed as references
        "references": {},
        "evidence": [],
        "viewer_action": None,
        "viewer_targets": dict(NO_TARGETS),
        "uncertainty": "none",
        "proposals": cards,
        "operation": True,
        "operations": [o.payload() for o in outcomes],
        "unavailable": [],
    }


def _chat_confirmation(ctx, question, language, conv, run_id) -> dict:
    """ "yes" / "kyllä" while proposals wait: answered by the server; a chat message never confirms anything."""
    text = O.T[language]["chat_confirm"]
    conv.turns.append({"q": question, "a": text, "lang": language, "refs": [], "op": False, "st": "refused",
                       "w": route.CHAT_CONFIRMATION, "np": 0})  # fmt: skip
    return {"run_id": str(run_id), "status": "refused", "language": language,
            "answer": {"text": text, "segments": [{"text": text}]}, "references": {}, "evidence": [],
            "viewer_action": None, "viewer_targets": dict(NO_TARGETS), "uncertainty": "none", "proposals": [],
            "operation": False, "operations": [], "unavailable": []}  # fmt: skip


def _previous_refs(conv) -> list[str]:
    """The references of the previous answer (for "it", "that task", "T2")."""
    return list(conv.turns[-1].get("refs") or []) if conv.turns else []


def _ref_labels(ctx, refs: list[str]) -> list[dict]:
    out = []
    for r in refs[: extraction.MAX_REFS]:
        if r[0] in "TE" and (pk := ctx.handles.resolve(r, r[0])):
            out.append({"ref": r, "name": operations._label(ctx, r[0], pk)[:120]})
    return out


def _action_label(action: dict) -> str:
    """A short, server-built record of a draft action for the conversation history (no user text)."""
    kind = action.get("action") if isinstance(action, dict) else None
    name = action.get("field") if isinstance(action, dict) else None
    parts = [str(kind)[:10]] + ([str(name)[:20]] if name in D.FIELDS else [])
    return f"[draft {' '.join(parts)}]"


def _draft_view(d) -> dict:
    """An open draft, for the panel: which fields it still needs. Values are not repeated here."""
    return {"id": d.id, "kind": d.kind, "missing": d.missing, "choice": d.choice or None,
            "expires_in": max(0, d.expires - int(time.time()))}  # fmt: skip


MAX_TARGET_REFS = 50


def targets(user, project_id, token, refs, session_key) -> dict:
    """Viewer targets at the moment the user applies them (see api.AssistantTargetsView)."""
    project = access.get_project(user, project_id)  # 404 once the membership is gone
    role = access.role_in(user, project)
    decision = policy.decide(project)
    if not decision.enabled:
        raise policy.DISABLED
    _require_tools(role)
    if not isinstance(refs, list) or not 0 < len(refs) <= MAX_TARGET_REFS or not all(isinstance(r, str) for r in refs):
        raise AssistantError(400, "invalid_refs", f"Give 1 to {MAX_TARGET_REFS} references.")
    try:
        conv = conversation.load(token, user_id=user.pk, session_key=session_key, project_id=project.pk, role=role)
    except conversation.ConversationReset as e:
        raise AssistantError(409, "conversation_reset", "The conversation was reset.", reason=e.reason) from e
    ctx = tools.RunContext(user, project, role, conv.handles, timezone.localdate())
    known = [r for r in dict.fromkeys(refs) if conv.handles.known(r) and r[0] in "TE"]
    if answer.authorized_ids(ctx, {r: conv.handles.table[r] for r in known}) != set(known):
        raise AssistantError(409, "conversation_reset", "Your access changed. The conversation was reset.",
                             reason="access_changed")  # fmt: skip
    resolved = answer.resolve_targets(known, answer.cards(ctx, known))
    resolved["skipped"] += [{"ref": r[:8], "reason": "unknown_reference"} for r in dict.fromkeys(refs)
                            if r not in known]  # fmt: skip
    return resolved


def viewer_context(ctx, raw) -> dict | None:
    """What the user has open in the 3D view, resolved by the server: the model and version (B handle) and the
    selected element (E handle), only if they belong to this project. Identifiers only; no names or other text.
    Anything else is ignored (the question is answered without viewer context)."""
    if not isinstance(raw, dict):
        return None
    try:
        version_id = uuid.UUID(str(raw.get("version")))
    except ValueError:
        return None
    version = ModelVersion.objects.select_related("model").filter(pk=version_id, model__project=ctx.project).first()
    if version is None or not version.is_usable:
        return None
    model = version.model
    out = {"open_model": ctx.handles.handle("B", model.pk), "open_version": version.number,
           "open_version_is_current": model.current_version_id == version.pk}  # fmt: skip
    gid = raw.get("selected")
    if isinstance(gid, str) and re.match(tools.GLOBAL_ID, gid):
        snap = ElementSnapshot.objects.filter(version=version, global_id=gid).select_related("bim_object").first()
        if snap is not None:
            out["selected_element"] = {"element": ctx.handles.handle("E", snap.bim_object_id), "global_id": gid,
                                       "ifc_class": snap.ifc_class}  # fmt: skip
    return out


def _usage(stats: Stats, run: AiRun) -> dict:
    return {
        "model_calls": stats.model_calls,
        "tool_calls": stats.tool_calls,
        "repairs": stats.repairs,
        "forced_final": stats.forced_final,
        "input_tokens": stats.input_tokens,
        "output_tokens": stats.output_tokens,
        "max_prompt_tokens": stats.max_prompt_tokens,
        "token_count": stats.token_count,
        "history_turns_dropped": stats.history_turns_dropped,
        "results_compacted": stats.results_compacted,
        "duration_ms": run.duration_ms,
        "tools": stats.tools,
    }


def _finish(run: AiRun, stats: Stats, started: float, status: str, code: str) -> None:
    run.status, run.error_code = status, code
    run.finished_at = timezone.now()
    run.duration_ms = int((time.monotonic() - started) * 1000)
    for f in ("model_calls", "repairs", "forced_final", "tool_calls", "tools", "input_tokens", "output_tokens",
              "max_prompt_tokens", "token_count", "history_turns_dropped", "results_compacted"):  # fmt: skip
        setattr(run, f, getattr(stats, f))
    run.save()
    log.info(
        "assistant run=%s status=%s code=%s provider=%s model=%s role=%s lang=%s calls=%s tools=%s repairs=%s "
        "forced=%s in=%s out=%s ms=%s",
        run.pk, status, code or "-", run.provider, run.model, run.role, run.language, stats.model_calls,
        stats.tool_calls, stats.repairs, stats.forced_final, stats.input_tokens, stats.output_tokens, run.duration_ms,
    )  # fmt: skip


def _loop(ctx, provider, question, language, conv, run_id, started, stats: Stats, viewer=None) -> dict:
    names = tools.registry(ctx.role, ctx.operations)
    specs = tools.specs(ctx, answer.SCHEMA)
    system = context.system_message(ctx, language, names, viewer)
    history = context.history_messages(conv.turns)
    current: list[dict] = [{"role": "user", "content": question}]
    seen: dict[str, dict] = {}
    repeats = 0  # identical calls made again: a stall
    results_bytes = 0
    deadline = started + settings.AI_RUN_DEADLINE_SECONDS
    calls0, repairs0 = stats.model_calls, stats.repairs  # after an extraction call (operational_to_read)

    while True:
        calls = stats.model_calls - calls0
        if calls >= MAX_MODEL_CALLS:
            raise _incomplete()
        if limits.cancelled(ctx.user.pk, run_id):
            raise AssistantError(409, "ai_cancelled", "The question was cancelled.")
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            raise AssistantError(504, "ai_timeout", "The assistant took too long. Try a narrower question.")
        policy.recheck(ctx.user, ctx.project.pk, ctx.role)
        force = calls >= MAX_MODEL_CALLS - 2 or stats.tool_calls >= MAX_TOOL_CALLS or repeats >= 2
        stats.forced_final |= force

        # Input budget, measured with the model's tokenizer and chat template. Over budget: the oldest retained
        # turns go first; then this run's largest tool results are replaced by an explicit too_large notice (the
        # model is told, and its answer must then declare uncertainty); the question itself is never dropped.
        while True:
            messages = [system, *[m for turn in history for m in turn], *current]
            tokens, method = provider.count_tokens(messages, specs)
            if tokens <= settings.AI_INPUT_TOKEN_BUDGET:
                break
            if history:
                history.pop(0)
                stats.history_turns_dropped += 1
            elif not _compact_largest(current):
                break
            else:
                stats.results_compacted += 1
        stats.token_count = method
        stats.max_prompt_tokens = max(stats.max_prompt_tokens, tokens)
        if tokens > settings.AI_INPUT_TOKEN_BUDGET:
            raise AssistantError(422, "ai_context_too_large", "This question needs more data than the assistant can "
                                 "read at once. Ask about fewer tasks or elements.")  # fmt: skip

        turn = provider.generate(messages, specs, FINAL if force else "required", settings.AI_OUTPUT_TOKENS,
                                 min(settings.AI_PROVIDER_TIMEOUT_SECONDS, remaining))  # fmt: skip
        stats.model_calls += 1
        stats.input_tokens += turn.usage.input_tokens
        stats.output_tokens += turn.usage.output_tokens

        if turn.finish == "length":  # cut off: never use a truncated reply
            stats.repairs += 1
            stats.trace.append({"event": "truncated"})
            if stats.repairs - repairs0 > MAX_REPAIRS:
                raise _incomplete()
            current.append({"role": "user", "content": NOTE_LENGTH})
            continue
        if not turn.tool_calls:  # plain text: never shown
            stats.repairs += 1
            stats.trace.append({"event": "plain_text"})
            if stats.repairs - repairs0 > MAX_REPAIRS:
                raise _incomplete()
            current.append({"role": "user", "content": NOTE_PLAIN})
            continue

        current.append(context.assistant_calls(turn.tool_calls))
        finals = [c for c in turn.tool_calls if c.name == "final_answer"]
        for call in [c for c in turn.tool_calls if c.name != "final_answer"]:
            payload, outcome, records, ms = _tool_call(ctx, call, seen, stats, run_id, results_bytes)
            repeats += outcome == "duplicate"
            if outcome != "duplicate":
                results_bytes += len(json.dumps(payload, ensure_ascii=False).encode())
            stats.tools.append({"name": call.name[:60], "outcome": outcome, "ms": round(ms), "records": records})
            current.append(context.tool_message(call.id, payload))
        final = None
        for call in finals:
            try:
                args = json.loads(call.arguments or "{}")
            except ValueError:
                args, errors = None, ["arguments are not valid JSON"]
            else:
                errors = answer.check(args, language, ctx, set(ctx.handles.table))
                if not errors and stats.results_compacted and args["uncertainty"] == "none":
                    errors = ["$.uncertainty: some results were left out (too_large): use partial or high"]
            stats.trace.append({"name": "final_answer", "outcome": "ok" if not errors else "invalid",
                                "errors": errors[:5]})  # fmt: skip
            if not errors and final is None:
                final = args
                current.append(context.tool_message(call.id, {"result": "ok"}))
            else:
                stats.repairs += 1
                current.append(context.tool_message(call.id, {"result": "invalid", "errors": errors[:10]}))
        if final is not None:
            return final
        if finals and stats.repairs - repairs0 > MAX_REPAIRS:
            raise _incomplete()


def _compact_largest(current: list[dict]) -> bool:
    """Replace this run's largest not yet compacted tool result with the too_large notice. False if none is left."""
    candidates = [m for m in current if m["role"] == "tool" and len(m["content"]) > 400]
    if not candidates:
        return False
    largest = max(candidates, key=lambda m: len(m["content"]))
    largest["content"] = json.dumps(COMPACTED)
    return True


def _tool_call(ctx, call, seen, stats: Stats, run_id, results_bytes) -> tuple[dict, str, int, float]:
    """(payload for the model, outcome, records, ms)."""
    stats.tool_calls += 1
    if stats.tool_calls > MAX_TOOL_CALLS:
        stats.trace.append({"name": call.name[:60], "outcome": "limit"})
        return {"result": "refused", "detail": "Tool call limit reached. Call final_answer now."}, "limit", 0, 0.0
    try:
        args = json.loads(call.arguments or "{}")
        if not isinstance(args, dict):
            raise ValueError
    except ValueError:
        stats.trace.append({"name": call.name[:60], "outcome": "invalid_json"})
        return {"result": "invalid", "errors": ["arguments must be a JSON object"]}, "invalid", 0, 0.0
    key = call.name + json.dumps(args, sort_keys=True, ensure_ascii=False)
    if key in seen:
        stats.trace.append({"name": call.name[:60], "args": args, "outcome": "duplicate"})
        return dict(DUPLICATE), "duplicate", 0, 0.0
    if limits.cancelled(ctx.user.pk, run_id):
        raise AssistantError(409, "ai_cancelled", "The question was cancelled.")
    policy.recheck(ctx.user, ctx.project.pk, ctx.role)  # before every tool execution
    result, ms = tools.execute(ctx, call.name, args)
    payload = result.payload()
    if signal := semantics.from_tool(call.name, payload, call.name in tools.registry(ctx.role, ctx.operations)):
        stats.signals.append(signal)
    size = len(json.dumps(payload, ensure_ascii=False).encode())
    if results_bytes + size > MAX_RESULTS_BYTES:
        payload = {"result": "too_large", "total": payload.get("total"),
                   "detail": "This result would exceed what can be read in one question. Use narrower filters "
                             "or answer with what you have and say that it is incomplete."}  # fmt: skip
    seen[key] = payload
    stats.trace.append({"name": call.name[:60], "args": args, "outcome": payload["result"]})
    return payload, payload["result"], result.records, ms

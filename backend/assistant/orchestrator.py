"""The bounded assistant loop (ADR-005).

ask(): membership → policy (no fallback) → conversation (re-authorized) → limits → loop → validated answer.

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

from . import answer, context, conversation, intent, limits, policy, proposals, semantics, tools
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
REFUSALS = ("refused", "not_permitted")  # final statuses that come without proposal cards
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


def ask(req: Ask) -> dict:
    project = access.get_project(req.user, req.project_id)  # 404 for non-members
    role = access.role_in(req.user, project)
    decision = policy.decide(project)
    if not decision.enabled:
        raise policy.DISABLED
    provider = decision.provider
    question = _question(req.question)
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
    ctx.operations = intent.requested(question, conv.turns)  # proposal tools only when the user asks for a change
    limits.check_daily_tokens(req.user)
    run_id = _run_id(req.run_id)
    with limits.slot():
        if not provider.available():
            raise AssistantError(503, "ai_unavailable", "The assistant's model server is not available right now.")
        run = AiRun.objects.create(id=run_id, user=req.user, project=project, role=role, provider=provider.info.name,
                                   model=provider.info.model, prompt_version=context.PROMPT_VERSION,
                                   language=req.language)  # fmt: skip
        started = time.monotonic()
        stats = Stats()
        ctx.run_id, ctx.provider = run_id, provider.info
        try:
            final = _loop(ctx, provider, question, req.language, conv, run_id, started, stats, viewer)
            policy.recheck(req.user, project.pk, role)  # before anything is returned
            refs = answer.referenced(final)
            cards = answer.cards(ctx, refs)
            suggestion = answer.viewer_targets(ctx, final["viewer_action"], cards)
            status = semantics.status(final["status"], stats.signals)
            if status in REFUSALS:
                # A refusal comes without cards: a proposal the model prepared anyway (seen in CP3 dev runs: a status
                # change offered while refusing a priority change the role may not make) is withdrawn, unseen.
                proposals.abandon_run(run_id, "answer_refused")
            response = {
                "run_id": str(run_id),
                "status": status,
                "language": final["language"],
                "answer": {"text": answer.clean_answer_text(final["answer"]),
                           "segments": answer.segments(answer.clean_answer_text(final["answer"]))},
                "references": cards,
                "evidence": final["evidence"],
                "viewer_action": suggestion,
                "viewer_targets": answer.offered_targets(question, suggestion, answer.cited(final), cards),
                "uncertainty": final["uncertainty"],
                # From the database, never the model's text; none with a refusal (withdrawn above, never shown).
                "proposals": [] if status in REFUSALS else proposals.cards_for_run(req.user, run_id),
                # The question asked for a change (the operation-intent gate was open): the panel then states how many
                # proposals the server stored, next to the model's text, which may claim otherwise (CP3 demo).
                "operation": ctx.operations,
                "unavailable": semantics.merge(
                    final["unavailable"], semantics.server_entries(question, role, stats.signals, req.language), role
                ),
            }  # fmt: skip
            conv.turns.append({"q": question, "a": final["answer"][: conversation.MAX_ANSWER_CHARS],
                               "lang": req.language, "refs": [r for r in refs if r in cards],
                               "op": ctx.operations, "st": final["status"]})  # fmt: skip
            conv.turns = conv.turns[-conversation.MAX_TURNS :]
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


MAX_TARGET_REFS = 50


def targets(user, project_id, token, refs, session_key) -> dict:
    """Viewer targets at the moment the user applies them (see api.AssistantTargetsView)."""
    project = access.get_project(user, project_id)  # 404 once the membership is gone
    role = access.role_in(user, project)
    decision = policy.decide(project)
    if not decision.enabled:
        raise policy.DISABLED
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

    while True:
        if stats.model_calls >= MAX_MODEL_CALLS:
            raise _incomplete()
        if limits.cancelled(ctx.user.pk, run_id):
            raise AssistantError(409, "ai_cancelled", "The question was cancelled.")
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            raise AssistantError(504, "ai_timeout", "The assistant took too long. Try a narrower question.")
        policy.recheck(ctx.user, ctx.project.pk, ctx.role)
        force = stats.model_calls >= MAX_MODEL_CALLS - 2 or stats.tool_calls >= MAX_TOOL_CALLS or repeats >= 2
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
            if stats.repairs > MAX_REPAIRS:
                raise _incomplete()
            current.append({"role": "user", "content": NOTE_LENGTH})
            continue
        if not turn.tool_calls:  # plain text: never shown
            stats.repairs += 1
            stats.trace.append({"event": "plain_text"})
            if stats.repairs > MAX_REPAIRS:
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
        if finals and stats.repairs > MAX_REPAIRS:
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

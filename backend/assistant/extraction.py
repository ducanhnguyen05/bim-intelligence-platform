"""Structured extraction of a change request (v0.5.0 CP3.1, ADR-005 §10).

One bounded model call reads the user's message and returns, in a typed JSON structure, the operations it asks for
(up to 10, so a request for more than 3 is noticed and refused as a whole rather than silently cut), with the exact
words of the message that state each value. The call goes out as a named function call (or a JSON-schema response, per
model profile) so the local server decodes it against the schema; the server validates it again here.

What the model sees: the extraction instructions (prompts/operations_v1.md), the server context (date, role, what
the role may propose, whether an element is selected, open drafts, the references of the previous answer) and the
user's message. It never sees tool results, task instructions, comments or IFC properties, so text stored in the
project cannot add or steer an operation through this step. The output is not trusted: provenance.py checks every
value against the message, resolve.py finds the targets, and the proposal service validates everything again.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings

from . import context
from .policy import AssistantError
from .schema import relax, validate

PROMPT_VERSION = "operations_v1"
PROMPT = (Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.md").read_text(encoding="utf-8")
PROMPT_SHA256 = hashlib.sha256(PROMPT.encode()).hexdigest()
NAME = "extract_operations"
MAX_OPERATIONS = 10  # read, so that a request for more than 3 can be refused as a whole (operations.TOO_MANY)
MAX_OUTPUT_TOKENS = 900
MAX_REFS = 12
FIELDS = ["title", "instructions", "status", "comment", "priority", "deadline", "assignee", "quantity", "material",
          "additional_task"]  # fmt: skip
KINDS = ["create_task", "update_task", "reserve_material", "other"]

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["request", "operations"],
    "properties": {
        "request": {"type": "string", "enum": ["change", "question", "unclear"]},
        "operations": {
            "type": "array",
            "maxItems": MAX_OPERATIONS,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["kind", "target", "fields"],
                "properties": {
                    "kind": {"type": "string", "enum": KINDS},
                    "draft": {"type": ["integer", "null"]},
                    "target": {"type": "string", "maxLength": 300},
                    "fields": {
                        "type": "array",
                        "maxItems": 10,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["field", "words"],
                            "properties": {
                                "field": {"type": "string", "enum": FIELDS},
                                "words": {"type": "string", "maxLength": 2000},
                                "value": {"type": ["string", "null"], "maxLength": 200},
                            },
                        },
                    },
                    "suggestions": {
                        "type": "array",
                        "maxItems": 3,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["field", "text"],
                            "properties": {
                                "field": {"type": "string", "enum": ["title", "comment", "instructions"]},
                                "text": {"type": "string", "maxLength": 200},
                            },
                        },
                    },
                    "not_supported": {"type": "string", "maxLength": 300},
                },
            },
        },
    },
}
DESCRIPTION = ("List the changes the user's message asks for, with the exact words that state each value. Call it "
               "exactly once.")  # fmt: skip
KIND_KEY = re.compile(r'"kind"\s*:')
MAX_PER_MESSAGE = 3  # operations.MAX_PER_MESSAGE (proposals.MAX_PER_RUN)
NOTE_INVALID = "[server] The call was not valid: {errors}. Call extract_operations again, correctly."
NOTE_LENGTH = "[server] Your call was cut off because it was too long. Call extract_operations again, shorter."


@dataclass
class Requested:
    """One operation as the model extracted it: unverified words, nothing more."""

    kind: str
    target: str = ""
    fields: dict[str, dict] = field(default_factory=dict)  # field -> {"words", "value"}
    suggestions: dict[str, str] = field(default_factory=dict)
    not_supported: str = ""
    draft: int | None = None


@dataclass
class Extraction:
    request: str
    operations: list[Requested]
    raw: dict
    too_many: int = 0  # more operations than can be read: the count seen (refused as a whole, never cut)


def spec() -> dict:
    return {"type": "function", "function": {"name": NAME, "description": DESCRIPTION, "parameters": relax(SCHEMA),
                                             "strict": True}}  # fmt: skip


def messages(ctx, question: str, drafts: list, refs: list[dict], viewer: dict | None) -> list[dict]:
    server = {
        "today": ctx.today.isoformat(),
        "your_role": ctx.role,
        "you_can_propose": context.PROPOSE_SCOPE.get(ctx.role, "nothing"),
        "element_selected_in_3d": bool((viewer or {}).get("selected_element")),
        "open_drafts": [
            {"draft": d.id, "kind": d.kind, "target_known": bool(d.target), "missing": d.missing} for d in drafts
        ],  # fmt: skip
        "previous_answer_references": refs[:MAX_REFS],
    }
    if (viewer or {}).get("selected_element"):
        server["selected_element_class"] = viewer["selected_element"]["ifc_class"]
    system = PROMPT + "\nServer context (trusted):\n" + json.dumps(server, ensure_ascii=False)
    return [{"role": "system", "content": system}, {"role": "user", "content": question}]


def _parse(args: dict) -> Extraction:
    ops = []
    for op in args.get("operations") or []:
        fields = {}
        for f in op.get("fields") or []:
            if f["field"] not in fields:  # the first statement of a field counts
                v = f.get("value")
                fields[f["field"]] = {"words": f["words"], "value": None if v is None else str(v)}
        suggestions = {}
        for s in op.get("suggestions") or []:
            if s["text"].strip() and s["field"] not in suggestions:
                suggestions[s["field"]] = s["text"].strip()[:200]
        ops.append(Requested(kind=op["kind"], target=(op.get("target") or "").strip(), fields=fields,
                             suggestions=suggestions, not_supported=(op.get("not_supported") or "").strip(),
                             draft=op.get("draft")))  # fmt: skip
    return Extraction(args["request"], ops, args)


def extract(ctx, provider, msgs: list[dict], stats, deadline: float) -> Extraction:
    """The bounded extraction call: one call, at most one repair (invalid or cut-off output). Raises AssistantError."""
    import time

    from .orchestrator import MAX_REPAIRS, _incomplete  # shared limits

    tool = spec()
    current = list(msgs)
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            raise AssistantError(504, "ai_timeout", "The assistant took too long. Try a shorter request.")
        tokens, method = provider.count_tokens(current, [tool])
        stats.token_count = method
        stats.max_prompt_tokens = max(stats.max_prompt_tokens, tokens)
        if tokens > settings.AI_INPUT_TOKEN_BUDGET:
            raise AssistantError(422, "ai_context_too_large", "This request is too long. Split it into shorter ones.")
        turn = provider.structured(current, tool, MAX_OUTPUT_TOKENS, min(settings.AI_PROVIDER_TIMEOUT_SECONDS,
                                                                         remaining))  # fmt: skip
        stats.model_calls += 1
        stats.input_tokens += turn.usage.input_tokens
        stats.output_tokens += turn.usage.output_tokens
        call = next((c for c in turn.tool_calls if c.name == NAME), None)
        seen = len(KIND_KEY.findall(call.arguments or "")) if call else 0
        if seen > MAX_OPERATIONS or (turn.finish == "length" and seen > MAX_PER_MESSAGE):
            # A request for many changes: refused as a whole and the user asked which first. A shorter retry could
            # silently drop some of them, so there is none.
            stats.trace.append({"name": NAME, "outcome": "too_many", "operations": seen})
            return Extraction("change", [], {}, too_many=seen)
        if turn.finish == "length":
            errors, note = ["cut off"], NOTE_LENGTH
        elif call is None:
            errors, note = ["no extract_operations call"], NOTE_INVALID.format(errors="no call")
        else:
            try:
                args = json.loads(call.arguments or "{}")
            except ValueError:
                args, errors = None, ["arguments are not valid JSON"]
            else:
                errors = validate(SCHEMA, args)
            note = NOTE_INVALID.format(errors="; ".join(errors[:5]))
            if not errors:
                stats.trace.append({"name": NAME, "outcome": "ok", "args": args})
                return _parse(args)
        stats.repairs += 1
        stats.trace.append({"name": NAME, "outcome": "invalid", "errors": errors[:5]})
        if stats.repairs > MAX_REPAIRS or attempt == 1:
            break
        current = [*msgs, {"role": "user", "content": note}]
    raise _incomplete()

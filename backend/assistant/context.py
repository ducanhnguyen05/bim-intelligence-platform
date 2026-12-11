"""What the model is sent, and the input-token budget (ADR-005, CP0).

Each request: the trusted instructions (prompts/<PROMPT_VERSION>.md) with the server context appended as JSON (today,
answer language, role, models), then the retained conversation turns, the question, and this run's tool calls and
results. The question, project name, IFC values, task text and comments are untrusted data and only ever appear
as message text or inside JSON strings.

Budget: the prompt is measured with the model's own tokenizer and chat template, tools included (the local
server's /tokenize), before every model call. If it exceeds AI_INPUT_TOKEN_BUDGET, the oldest retained turns are
dropped first; the current question and this run's tool results are never dropped silently. If that is not enough,
the run stops with a controlled error. At least AI_OUTPUT_TOKENS stay reserved for the answer.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from django.conf import settings

from .tools import RunContext

PROMPT_VERSION = "read_v1"  # CP3.1: the read-only workflow (system_v4 without the proposal rule)
_PROMPT_PATH = Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.md"
PROMPT = _PROMPT_PATH.read_text(encoding="utf-8")
PROMPT_SHA256 = hashlib.sha256(PROMPT.encode()).hexdigest()


# What each role can see, as the server states it to the model (trusted). It lets the model tell "nothing matched"
# from "your role cannot see it" from "the platform does not record it" (CP1 findings 5).
NOT_TRACKED = ["installation readiness (site conditions, preceding work)", "working hours and labour costs",
               "who is on site", "element costs"]  # fmt: skip
NOT_AVAILABLE = ["prices and delivery values", "the stock movement ledger", "member e-mail addresses",
                 "model files"]  # fmt: skip
ROLE_SCOPE = {
    "owner": {
        "you_can_see": "all tasks, BIM elements, materials, stock, requirements, suppliers and delivery references",
        "restricted_for_your_role": [],
    },
    "manager": {
        "you_can_see": "all tasks, BIM elements, the material catalog, stock figures, requirements and readiness",
        "restricted_for_your_role": ["suppliers", "delivery references", "prices"],
    },
    "logistics": {
        "you_can_see": "BIM elements, materials, stock, requirements, suppliers, delivery references, and of a "
        "task only its brief and materials (get_task)",
        "restricted_for_your_role": [
            "task lists and searches",
            "task instructions, comments and history",
            "tasks on an element",
        ],  # fmt: skip
    },
    "worker": {
        "you_can_see": "your own assigned tasks, their materials, and the BIM elements",
        "restricted_for_your_role": [
            "tasks assigned to other people (they exist, but you cannot see them)",
            "the material catalog and stock",
            "suppliers, deliveries and prices",
        ],  # fmt: skip
    },
    "viewer": {
        "you_can_see": "the BIM models and their elements",
        "restricted_for_your_role": [
            "tasks, assignees and deadlines (they exist, but you cannot see them)",
            "materials, stock and deliveries",
        ],  # fmt: skip
    },
    **dict.fromkeys(
        ("facility_manager", "technician"),
        {
            "you_can_see": "the BIM models and their elements",
            "restricted_for_your_role": [
                "construction tasks, assignees and deadlines",
                "materials, stock, suppliers, deliveries and prices",
            ],
            "not_available_to_the_assistant_yet": "service assets, work orders, requests and completion records (the "
            "user finds them on the project's Service page)",
        },
    ),
}


# What each role may propose (CP3; sent only when the operation-intent gate is open). The proposal tools and the
# confirmation enforce the same rules on the server.
PROPOSE_SCOPE = {
    "owner": "new tasks, changes to any task, and stock reservations for approved material requirements",
    "manager": "new tasks and changes to any task (no stock reservations)",
    "logistics": "stock reservations for approved material requirements (no task changes)",
    "worker": "status changes of your own assigned tasks, with a comment where required (no other fields)",
    "viewer": "nothing (your role is read-only)",
    "facility_manager": "nothing (the assistant cannot change service work)",
    "technician": "nothing (the assistant cannot change service work)",
}


def system_message(ctx: RunContext, language: str, tool_names: list[str], viewer: dict | None = None) -> dict:
    scope = ROLE_SCOPE.get(ctx.role, {})
    server = {
        "today": ctx.today.isoformat(),
        "answer_language": language,
        "your_role": ctx.role,
        "your_username": ctx.user.get_username(),
        "your_tools": tool_names,
        **scope,
        "not_tracked_by_the_platform": NOT_TRACKED,
        "not_available_to_the_assistant": [
            x for x in NOT_AVAILABLE if x != NOT_AVAILABLE[0] or ctx.role in ("owner", "logistics")
        ],  # fmt: skip
    }
    if ctx.operations:
        server["you_can_propose"] = PROPOSE_SCOPE.get(ctx.role, "nothing")
        server["proposal_expires_minutes"] = settings.AI_PROPOSAL_MINUTES
    if viewer:
        server["open_in_3d"] = viewer  # handles and identifiers resolved by the server; no free text
    return {"role": "system", "content": PROMPT + "\nServer context (trusted):\n" + json.dumps(server)}


def history_messages(turns: list[dict]) -> list[list[dict]]:
    """Each retained turn as [user question, final_answer call, its acknowledgement], oldest first."""
    out = []
    for i, t in enumerate(turns):
        call_id = f"call_history_{i}"
        args = {"language": t.get("lang", "en"), "status": "answered", "answer": t.get("a", ""),
                "evidence": t.get("refs", [])}  # fmt: skip
        out.append([
            {"role": "user", "content": t.get("q", "")},
            {"role": "assistant", "content": "", "tool_calls": [{"id": call_id, "type": "function", "function": {
                "name": "final_answer", "arguments": json.dumps(args, ensure_ascii=False)}}]},
            {"role": "tool", "tool_call_id": call_id, "content": '{"result": "ok"}'},
        ])  # fmt: skip
    return out


def tool_message(call_id: str, payload: dict) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": json.dumps(payload, ensure_ascii=False)}


def assistant_calls(calls) -> dict:
    calls = [{"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}} for c in calls]
    return {"role": "assistant", "content": "", "tool_calls": calls}

"""What the model is sent, and the input-token budget (ADR-005, CP0).

Each request: the trusted instructions (prompts/system_v1.md) with the server context appended as JSON (today,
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

from .tools import RunContext

PROMPT_VERSION = "system_v1"
_PROMPT_PATH = Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.md"
PROMPT = _PROMPT_PATH.read_text(encoding="utf-8")
PROMPT_SHA256 = hashlib.sha256(PROMPT.encode()).hexdigest()


def system_message(ctx: RunContext, language: str, tool_names: list[str]) -> dict:
    server = {
        "today": ctx.today.isoformat(),
        "answer_language": language,
        "your_role": ctx.role,
        "your_tools": tool_names,
    }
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

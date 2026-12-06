"""Model profiles for the local provider (v0.5.0 CP3.1): what differs between the supported local models.

The operator selects the active model with settings only (AI_LOCAL_PROFILE, AI_LOCAL_MODEL, AI_LOCAL_MODEL_LABEL,
AI_LOCAL_TEMPERATURE, AI_LOCAL_REASONING_EFFORT; see docs/ai/local-models.md). The assistant, its tools, prompts and
checks are shared: only the request options below change. Users cannot choose a model or an endpoint.

  qwen3.5   Qwen/Qwen3.5-9B on vLLM 0.34.0 (CP0): thinking off through the chat template, the CP0 sampling
            reference, named or required tool calls decoded against the schema.
  gpt-oss   openai/gpt-oss-20b on vLLM 0.34.0 (CP3.1): reasoning effort through the request, medium unless the
            operator sets another (the harmony format always reasons; the reasoning text is discarded), no
            chat-template thinking switch.

One model server runs at a time; there is no automatic switch or fallback between models.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Profile:
    name: str
    chat_template_kwargs: dict = field(default_factory=dict)
    sampling: dict = field(default_factory=dict)  # sent with every request, besides temperature
    reasoning_effort: str | None = None  # sent as reasoning_effort when set
    structured: str = "tool"  # "tool": a named function call; "json_schema": response_format with the schema
    parallel_tool_calls: bool | None = False  # None: not sent


PROFILES = {
    "qwen3.5": Profile(
        "qwen3.5",
        chat_template_kwargs={"enable_thinking": False},
        sampling={"top_p": 0.8, "top_k": 20, "presence_penalty": 0.0},
    ),
    "gpt-oss": Profile(
        "gpt-oss",
        sampling={"top_p": 1.0},
        reasoning_effort="medium",  # CP4: the supported alternative (low missed the read-only target in CP3.1)
        structured="tool",
        parallel_tool_calls=False,
    ),
}


def get(name: str) -> Profile:
    return PROFILES[name]


def reasoning_effort(name: str, setting: str) -> str | None:
    """The effort sent with every request: the operator's setting, else the profile's; None for a model that takes
    none (the setting is then ignored)."""
    p = PROFILES[name]
    return (setting or p.reasoning_effort) if p.reasoning_effort else None

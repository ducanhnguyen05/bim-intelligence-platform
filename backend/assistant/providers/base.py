"""The provider interface (ADR-005). Messages and tools use the OpenAI Chat Completions shapes, which the local
model server (vLLM) speaks; another provider would translate them in its adapter."""

from __future__ import annotations

from dataclasses import dataclass, field


class ProviderError(Exception):
    """codes: unavailable, timeout, auth, bad_request, context_too_long, malformed, cancelled"""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail  # for logs only: never model output or request content


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON text, validated by the orchestrator


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class Turn:
    tool_calls: list[ToolCall] = field(default_factory=list)
    text: str = ""  # plain text: never shown to the user (a protocol failure)
    finish: str = "stop"  # stop, tool_calls, length
    usage: Usage = field(default_factory=Usage)


@dataclass(frozen=True)
class Info:
    name: str  # "local" or "fake"
    model: str
    label: str  # shown in the interface
    is_ai: bool  # False for the scripted test provider, which must never pass for AI


class Provider:
    info: Info

    def generate(self, messages: list[dict], tools: list[dict], tool_choice, max_tokens: int, timeout: float) -> Turn:
        raise NotImplementedError

    def structured(self, messages: list[dict], tool: dict, max_tokens: int, timeout: float) -> Turn:
        """One call whose output must follow `tool`'s parameter schema (CP3.1 extraction). By default a named
        function call; a provider may instead ask for a JSON-schema response and return it as a call of that tool."""
        return self.generate(messages, [tool], {"type": "function", "function": {"name": tool["function"]["name"]}},
                             max_tokens, timeout)  # fmt: skip

    def count_tokens(self, messages: list[dict], tools: list[dict]) -> tuple[int, str]:
        """(tokens, method): "tokenizer" when the model's own tokenizer and chat template were used."""
        raise NotImplementedError

    def available(self) -> bool:
        raise NotImplementedError

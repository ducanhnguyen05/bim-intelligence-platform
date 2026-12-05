"""The local model server (vLLM, OpenAI-compatible Chat Completions), as verified in CP0.

Network rules, enforced on every request:
- the host in AI_LOCAL_BASE_URL is resolved here and every address must be loopback (or listed in
  AI_LOCAL_ALLOWED_ADDRESSES); the request is then sent to that checked address itself, so a second DNS answer
  cannot redirect it;
- HTTP redirects are refused; HTTP(S) proxies from the environment are ignored;
- plain HTTP only (loopback or a private model host), no TLS;
- the key is read from AI_LOCAL_API_KEY_FILE when needed and sent only in the Authorization header.

Model settings: tool_choice "required" or a named tool, strict tool schemas, one tool call per turn (CP1: without it
the model sometimes emitted many calls in one turn). What differs per model (thinking switch, sampling, reasoning
effort, how a schema-bound output is requested) comes from the profile in AI_LOCAL_PROFILE (profiles.py, CP3.1).
Reasoning text, if a server returns any, is discarded.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import urllib.parse
from pathlib import Path

from django.conf import settings

from . import profiles
from .base import Info, Provider, ProviderError, ToolCall, Turn, Usage

_KEY = re.compile(r"[\x21-\x7e]{8,512}")


def _allowed(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.is_loopback or address in settings.AI_LOCAL_ALLOWED_ADDRESSES


def resolve_endpoint(base_url: str) -> tuple[str, int, str, str]:
    """(checked address, port, host header, path prefix). Raises ProviderError("unavailable")."""
    parts = urllib.parse.urlsplit(base_url)
    if parts.scheme != "http" or not parts.hostname or parts.username or parts.query or parts.fragment:
        raise ProviderError("unavailable", "AI_LOCAL_BASE_URL must be a plain http:// URL")
    port = parts.port or 80
    try:
        infos = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ProviderError("unavailable", "model server host does not resolve") from exc
    addresses = sorted({i[4][0] for i in infos})
    if not addresses or not all(_allowed(a) for a in addresses):
        raise ProviderError("unavailable", "model server address is not loopback or allowed")
    host_header = parts.netloc
    return addresses[0], port, host_header, parts.path.rstrip("/")


class LocalProvider(Provider):
    def __init__(self):
        self.info = Info("local", settings.AI_LOCAL_MODEL, f"Local model ({settings.AI_LOCAL_MODEL_LABEL})", True)
        self.profile = profiles.get(settings.AI_LOCAL_PROFILE)

    def _options(self, max_tokens: int) -> dict:
        p = self.profile
        body = {"model": self.info.model, "max_tokens": max_tokens, **p.sampling,
                "temperature": settings.AI_LOCAL_TEMPERATURE}  # fmt: skip
        if p.chat_template_kwargs:
            body["chat_template_kwargs"] = p.chat_template_kwargs
        if p.reasoning_effort:  # only for a model that takes it (gpt-oss); the setting overrides the profile
            body["reasoning_effort"] = settings.AI_LOCAL_REASONING_EFFORT or p.reasoning_effort
        return body

    # --- transport ------------------------------------------------------------------------------------------
    def _key(self) -> str:
        path = settings.AI_LOCAL_API_KEY_FILE
        if not path:
            raise ProviderError("unavailable", "AI_LOCAL_API_KEY_FILE is not set")
        try:
            key = Path(path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ProviderError("unavailable", "the model server key file cannot be read") from exc
        if not key:
            raise ProviderError("unavailable", "the model server key file is empty")
        if not _KEY.fullmatch(key):  # one printable token; anything else could break or inject into the header
            raise ProviderError("unavailable", "the model server key file is malformed")
        return key

    def _request(self, method: str, path: str, body: dict | None, timeout: float, root: bool = False) -> dict:
        address, port, host_header, prefix = resolve_endpoint(settings.AI_LOCAL_BASE_URL)
        if root:  # /tokenize lives next to /v1, not under it
            prefix = prefix.rsplit("/v1", 1)[0]
        conn = http.client.HTTPConnection(address, port, timeout=max(1.0, timeout))
        headers = {"Host": host_header, "Authorization": f"Bearer {self._key()}", "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, prefix + path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read(4 * 1024 * 1024 + 1)
        except TimeoutError as exc:
            raise ProviderError("timeout", "model server timed out") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise ProviderError("unavailable", f"model server unreachable: {type(exc).__name__}") from exc
        finally:
            conn.close()
        if 300 <= resp.status < 400:
            raise ProviderError("unavailable", "redirect refused")
        if len(raw) > 4 * 1024 * 1024:
            raise ProviderError("malformed", "response too large")
        try:
            payload = json.loads(raw or b"{}")
        except ValueError as exc:
            raise ProviderError("malformed", f"non-JSON response (HTTP {resp.status})") from exc
        if resp.status == 401:
            raise ProviderError("auth", "model server refused the key")
        if resp.status == 400:
            message = str((payload.get("error") or {}).get("message", "")) if isinstance(payload, dict) else ""
            if "context length" in message or "maximum context" in message:
                raise ProviderError("context_too_long", "prompt exceeds the model context")
            raise ProviderError("bad_request", "model server rejected the request (HTTP 400)")
        if resp.status >= 400:
            raise ProviderError("unavailable", f"model server error (HTTP {resp.status})")
        if not isinstance(payload, dict):
            raise ProviderError("malformed", "unexpected response")
        return payload

    # --- interface ------------------------------------------------------------------------------------------
    def generate(self, messages, tools, tool_choice, max_tokens, timeout) -> Turn:
        body = {**self._options(max_tokens), "messages": messages, "tools": tools, "tool_choice": tool_choice}
        if self.profile.parallel_tool_calls is not None:
            body["parallel_tool_calls"] = self.profile.parallel_tool_calls  # vLLM: maxItems 1 in the grammar
        return self._turn(self._request("POST", "/chat/completions", body, timeout))

    def structured(self, messages, tool, max_tokens, timeout) -> Turn:
        if self.profile.structured != "json_schema":
            return super().structured(messages, tool, max_tokens, timeout)
        fn = tool["function"]
        schema = {"name": fn["name"], "schema": fn["parameters"], "strict": True}
        body = {**self._options(max_tokens), "messages": messages,
                "response_format": {"type": "json_schema", "json_schema": schema}}  # fmt: skip
        turn = self._turn(self._request("POST", "/chat/completions", body, timeout))
        if turn.text and not turn.tool_calls:  # the JSON answer, as a call of the requested tool
            turn.tool_calls = [ToolCall("structured_0", fn["name"], turn.text)]
            turn.text = ""
        return turn

    @staticmethod
    def _turn(data: dict) -> Turn:
        try:
            choice = data["choices"][0]
            msg = choice.get("message") or {}
            calls = [
                ToolCall(
                    str(c.get("id") or f"call_{i}"), str(c["function"]["name"]), c["function"].get("arguments") or ""
                )
                for i, c in enumerate(msg.get("tool_calls") or [])
            ]
            usage = data.get("usage") or {}
            return Turn(
                tool_calls=calls,
                text=(msg.get("content") or "")[:8000],
                finish=str(choice.get("finish_reason") or "stop"),
                usage=Usage(int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)),
            )
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError("malformed", "unexpected chat completion shape") from exc

    def count_tokens(self, messages, tools) -> tuple[int, str]:
        """Exact prompt size with the model's chat template and tool formatting (vLLM /tokenize)."""
        body = {"model": self.info.model, "messages": messages, "tools": tools, "add_generation_prompt": True}
        if self.profile.chat_template_kwargs:
            body["chat_template_kwargs"] = self.profile.chat_template_kwargs
        data = self._request("POST", "/tokenize", body, 10, root=True)
        count = data.get("count")
        if not isinstance(count, int):
            raise ProviderError("malformed", "tokenize returned no count")
        return count, "tokenizer"

    def available(self) -> bool:
        try:
            data = self._request("GET", "/models", None, 2)
        except ProviderError:
            return False
        return any(m.get("id") == self.info.model for m in data.get("data") or [] if isinstance(m, dict))

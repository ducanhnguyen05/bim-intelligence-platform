"""The local model server adapter against a stub HTTP server on loopback: request shape, key handling, error
mapping, and the network rules (loopback only, no redirects, no proxies). No model and no GPU are involved."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from assistant.providers import ProviderError
from assistant.providers.local import LocalProvider, resolve_endpoint

KEY = "test-key-not-a-secret"


class Stub(BaseHTTPRequestHandler):
    routes: dict = {}
    seen: list = []

    def log_message(self, *args):
        pass

    def _reply(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        Stub.seen.append({"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body})
        status, payload, extra = Stub.routes.get(self.path, (404, {"error": "no route"}, {}))
        if callable(payload):
            payload = payload(body)
        if extra.get("sleep"):
            time.sleep(extra["sleep"])
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        for k, v in extra.get("headers", {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _reply


@pytest.fixture
def server(settings, tmp_path):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    key = tmp_path / "local_llm_api_key"
    key.write_text(KEY + "\n")
    settings.AI_LOCAL_BASE_URL = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    settings.AI_LOCAL_API_KEY_FILE = str(key)
    settings.AI_LOCAL_MODEL = "qwen3.5-9b"
    Stub.routes, Stub.seen = {}, []
    yield srv
    srv.shutdown()
    srv.server_close()


CALL = {"id": "call_1", "type": "function", "function": {"name": "search_tasks", "arguments": '{"overdue": true}'}}
COMPLETION = {
    "choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [CALL]}}],
    "usage": {"prompt_tokens": 1234, "completion_tokens": 21},
}


def test_generate_sends_the_cp0_configuration_and_parses_tool_calls(server):
    Stub.routes["/v1/chat/completions"] = (200, COMPLETION, {})
    choice = {"type": "function", "function": {"name": "final_answer"}}
    t = LocalProvider().generate([{"role": "user", "content": "hi"}], [{"type": "function"}], choice, 1500, 5)
    assert [(c.id, c.name, c.arguments) for c in t.tool_calls] == [("call_1", "search_tasks", '{"overdue": true}')]
    assert (t.finish, t.usage.input_tokens, t.usage.output_tokens) == ("tool_calls", 1234, 21)
    req = Stub.seen[-1]
    assert req["headers"]["Authorization"] == f"Bearer {KEY}"
    body = req["body"]
    assert body["model"] == "qwen3.5-9b" and body["tool_choice"] == choice and body["max_tokens"] == 1500
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["parallel_tool_calls"] is False  # one call per turn
    assert (body["temperature"], body["top_p"], body["top_k"]) == (0.7, 0.8, 20)
    assert "stream" not in body


def test_the_temperature_comes_from_the_settings(server, settings):
    settings.AI_LOCAL_TEMPERATURE = 0.2
    Stub.routes["/v1/chat/completions"] = (200, COMPLETION, {})
    LocalProvider().generate([{"role": "user", "content": "hi"}], [{"type": "function"}], "required", 1500, 5)
    assert Stub.seen[-1]["body"]["temperature"] == 0.2


def test_count_tokens_uses_the_servers_tokenizer_at_the_root(server):
    Stub.routes["/tokenize"] = (200, {"count": 4321, "tokens": []}, {})
    assert LocalProvider().count_tokens([{"role": "user", "content": "hi"}], []) == (4321, "tokenizer")
    body = Stub.seen[-1]["body"]
    assert body["add_generation_prompt"] is True and body["tools"] == [] and Stub.seen[-1]["path"] == "/tokenize"


def test_available_checks_the_configured_model(server, settings):
    Stub.routes["/v1/models"] = (200, {"data": [{"id": "qwen3.5-9b"}]}, {})
    assert LocalProvider().available() is True
    Stub.routes["/v1/models"] = (200, {"data": [{"id": "another-model"}]}, {})
    assert LocalProvider().available() is False
    settings.AI_LOCAL_API_KEY_FILE = "/nonexistent/key"
    assert LocalProvider().available() is False


def test_a_stopped_server_is_unavailable(settings, tmp_path):
    key = tmp_path / "key"
    key.write_text(KEY)
    settings.AI_LOCAL_BASE_URL = "http://127.0.0.1:9/v1"  # nothing listens on the discard port
    settings.AI_LOCAL_API_KEY_FILE = str(key)
    assert LocalProvider().available() is False
    with pytest.raises(ProviderError) as e:
        LocalProvider().generate([], [], "required", 10, 2)
    assert e.value.code == "unavailable"


@pytest.mark.parametrize(
    ("status", "payload", "code"),
    [
        (400, {"error": {"message": "This model's maximum context length is 16384 tokens."}}, "context_too_long"),
        (400, {"error": {"message": "bad tool schema"}}, "bad_request"),
        (401, {"error": "unauthorized"}, "auth"),
        (500, {"error": "boom"}, "unavailable"),
        (200, b"<html>not json</html>", "malformed"),
        (200, {"choices": []}, "malformed"),
        (302, {}, "unavailable"),
    ],
)
def test_errors_are_mapped(server, status, payload, code):
    extra = {"headers": {"Location": "http://203.0.113.9/v1/chat/completions"}} if status == 302 else {}
    Stub.routes["/v1/chat/completions"] = (status, payload, extra)
    with pytest.raises(ProviderError) as e:
        LocalProvider().generate([], [], "required", 10, 5)
    assert e.value.code == code
    assert len(Stub.seen) == 1  # a redirect is never followed


def test_a_slow_server_times_out(server):
    Stub.routes["/v1/chat/completions"] = (200, COMPLETION, {"sleep": 2})
    with pytest.raises(ProviderError) as e:
        LocalProvider().generate([], [], "required", 10, 1)
    assert e.value.code == "timeout"


def test_proxy_settings_are_ignored(server, monkeypatch):
    for var in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(var, "http://127.0.0.1:9")  # would fail if used
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    Stub.routes["/v1/chat/completions"] = (200, COMPLETION, {})
    assert LocalProvider().generate([], [], "required", 10, 5).tool_calls


@pytest.mark.parametrize(
    "url",
    [
        "http://203.0.113.7:8100/v1",  # a public (documentation) address
        "http://10.0.0.5:8100/v1",  # private but not allowlisted
        "https://127.0.0.1:8100/v1",  # TLS is not part of the local transport
        "http://user:pw@127.0.0.1:8100/v1",
        "ftp://127.0.0.1/v1",
    ],
)
def test_non_loopback_or_odd_endpoints_are_refused_before_connecting(settings, url):
    settings.AI_LOCAL_ALLOWED_ADDRESSES = []
    with pytest.raises(ProviderError) as e:
        resolve_endpoint(url)
    assert e.value.code == "unavailable"


def test_an_operator_allowlisted_private_address_is_accepted(settings):
    settings.AI_LOCAL_ALLOWED_ADDRESSES = ["10.0.0.5"]
    assert resolve_endpoint("http://10.0.0.5:8100/v1") == ("10.0.0.5", 8100, "10.0.0.5:8100", "/v1")
    assert resolve_endpoint("http://localhost:8100/v1")[0] in ("127.0.0.1", "::1")


def test_the_key_is_never_part_of_an_error(server, settings, tmp_path):
    Stub.routes["/v1/chat/completions"] = (401, {"error": "bad key"}, {})
    with pytest.raises(ProviderError) as e:
        LocalProvider().generate([], [], "required", 10, 5)
    assert KEY not in str(e.value) + e.value.detail
    for content in ("", "two\nlines-of-key", "key with spaces", "short"):
        bad = tmp_path / "bad"
        bad.write_text(content)
        settings.AI_LOCAL_API_KEY_FILE = str(bad)
        with pytest.raises(ProviderError) as e:
            LocalProvider().generate([], [], "required", 10, 5)
        assert e.value.code == "unavailable"

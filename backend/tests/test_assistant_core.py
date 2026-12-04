"""Assistant building blocks without a model: the schema validator, handles, the signed conversation token, the
final-answer checks and the settings guard."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core import signing

from assistant import answer, conversation
from assistant.conversation import Conversation, ConversationReset
from assistant.handles import MAX_HANDLES, HandleLimit, Handles
from assistant.schema import validate

BACKEND = Path(__file__).resolve().parents[1]

# --- schema validator ----------------------------------------------------------------------------------------

OBJ = {
    "type": "object",
    "additionalProperties": False,
    "required": ["a"],
    "properties": {
        "a": {"type": "string", "enum": ["x", "y"]},
        "n": {"type": "integer", "minimum": 1, "maximum": 5},
        "d": {"type": "string", "format": "date"},
        "h": {"type": "string", "pattern": "^T[1-9]$"},
        "l": {"type": "array", "maxItems": 2, "uniqueItems": True, "items": {"type": "string", "maxLength": 3}},
        "o": {"type": ["string", "null"]},
    },
}


@pytest.mark.parametrize(
    ("value", "fragment"),
    [
        ({"a": "x"}, None),
        ({"a": "x", "n": 5, "d": "2026-12-04", "h": "T1", "l": ["a"], "o": None}, None),
        ({}, "$.a"),
        ({"a": "z"}, "$.a"),
        ({"a": "x", "extra": 1}, "$.extra"),
        ({"a": "x", "n": 0}, "$.n"),
        ({"a": "x", "n": True}, "$.n"),  # a boolean is not an integer
        ({"a": "x", "n": 1.5}, "$.n"),
        ({"a": "x", "d": "2026-02-30"}, "$.d"),
        ({"a": "x", "h": "T0"}, "$.h"),
        ({"a": "x", "l": ["a", "a"]}, "$.l"),
        ({"a": "x", "l": ["a", "b", "c"]}, "$.l"),
        ({"a": "x", "l": ["abcd"]}, "$.l[0]"),
        ({"a": "x", "o": 3}, "$.o"),
        ([], "$"),
    ],
)
def test_schema_validation(value, fragment):
    errors = validate(OBJ, value)
    if fragment is None:
        assert errors == []
    else:
        assert errors and any(e.startswith(fragment) for e in errors), errors


def test_schema_errors_are_capped():
    schema = {"type": "array", "items": {"type": "integer"}}
    assert len(validate(schema, ["x"] * 500)) <= 20


# --- handles -------------------------------------------------------------------------------------------------


def test_handles_are_stable_and_kind_checked():
    h = Handles()
    t1 = h.handle("T", "id-1")
    assert t1 == "T1" and h.handle("T", "id-1") == "T1" and h.handle("T", "id-2") == "T2"
    assert h.handle("E", "id-1") == "E1"
    assert h.resolve("T1", "T") == "id-1"
    assert h.resolve("T1", "E") is None  # wrong kind
    assert h.resolve("T9", "T") is None  # never issued
    for forged in ("T01", "t1", "T1 ", "[T1]", "T1;drop", 1, None, "T99999"):
        assert h.resolve(forged, "T") is None
    assert h.produced == {"T1", "T2", "E1"}


def test_handles_are_capped():
    h = Handles()
    for i in range(MAX_HANDLES):
        h.handle("E", i)
    with pytest.raises(HandleLimit):
        h.handle("E", "one-more")


# --- conversation token --------------------------------------------------------------------------------------

BIND = {"user_id": 7, "session_key": "sess", "project_id": "p-1", "role": "manager"}


def a_conversation():
    h = Handles()
    h.handle("T", "task-1")
    h.handle("T", "task-2")
    return Conversation([{"q": "Overdue?", "a": "One: [T1]", "lang": "en", "refs": ["T1"]}], h)


def test_conversation_round_trip_keeps_only_referenced_handles():
    token = conversation.issue(a_conversation(), **BIND)
    conv = conversation.load(token, **BIND)
    assert conv.turns[0]["refs"] == ["T1"]
    assert conv.handles.table == {"T1": "task-1"}  # T2 was never shown in an answer
    assert conv.handles.handle("T", "task-3") == "T3"  # counters continue: no handle is ever reused


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"user_id": 8}, "other_user"),
        ({"session_key": "other"}, "other_user"),
        ({"project_id": "p-2"}, "other_project"),
        ({"role": "worker"}, "role_changed"),
    ],
)
def test_conversation_is_bound(change, reason):
    token = conversation.issue(a_conversation(), **BIND)
    with pytest.raises(ConversationReset) as e:
        conversation.load(token, **{**BIND, **change})
    assert e.value.reason == reason


def test_tampered_expired_and_oversized_tokens_are_refused(monkeypatch):
    token = conversation.issue(a_conversation(), **BIND)
    body, sig = token.rsplit(":", 1)
    for bad in (token[:-2] + "xx", body + "A:" + sig, "garbage", 12, "x" * (conversation.MAX_TOKEN_CHARS + 1)):
        with pytest.raises(ConversationReset) as e:
            conversation.load(bad, **BIND)
        assert e.value.reason == "invalid"
    real_time = signing.time.time
    monkeypatch.setattr(signing.time, "time", lambda: real_time() + conversation.MAX_AGE_SECONDS + 5)
    with pytest.raises(ConversationReset) as e:
        conversation.load(token, **BIND)
    assert e.value.reason == "expired"


def test_a_validly_signed_decompression_bomb_is_refused():
    bomb = zlib.compress(b"[" + b" " * (50 * conversation.MAX_PAYLOAD_BYTES) + b"]", 9)
    body = base64.urlsafe_b64encode(bomb).decode().rstrip("=")
    assert len(body) < conversation.MAX_TOKEN_CHARS
    token = signing.TimestampSigner(salt=conversation.SALT).sign(body)
    with pytest.raises(ConversationReset):
        conversation.load(token, **BIND)


def test_an_empty_token_is_a_new_conversation():
    assert conversation.load(None, **BIND).turns == []
    assert conversation.load("", **BIND).handles.table == {}


# --- final answer checks -------------------------------------------------------------------------------------


def final(**over):
    base = {"language": "en", "status": "answered", "answer": "Door [T1] is late.", "evidence": ["T1"],
            "viewer_action": {"type": "none", "targets": []}, "uncertainty": "none", "unavailable": []}  # fmt: skip
    return {**base, **over}


CTX = SimpleNamespace(role="manager")


def test_a_valid_final_answer_passes():
    assert answer.check(final(), "en", CTX, {"T1"}) == []
    assert answer.referenced(final(viewer_action={"type": "highlight", "targets": ["E2"]})) == ["T1", "E2"]


@pytest.mark.parametrize(
    ("over", "fragment"),
    [
        ({"language": "fi"}, "$.language"),
        ({"answer": "See [T7]."}, "unknown references T7"),
        ({"evidence": ["T1", "E4"]}, "unknown references E4"),
        ({"viewer_action": {"type": "highlight", "targets": ["E9"]}}, "unknown references E9"),
        ({"viewer_action": {"type": "none", "targets": ["T1"]}}, "type none"),
        ({"viewer_action": {"type": "isolate", "targets": []}}, "name the targets"),
        ({"viewer_action": {"type": "highlight", "targets": ["B1"]}}, "$.viewer_action.targets[0]"),
        ({"answer": "<script>alert(1)</script> [T1]"}, "no markup"),
        ({"status": "done"}, "$.status"),
        ({"answer": ""}, "$.answer"),
        ({"evidence": ["DROP TABLE"]}, "$.evidence[0]"),
        ({"extra": "x"}, "$.extra"),
    ],
)
def test_invalid_final_answers_are_rejected(over, fragment):
    errors = answer.check(final(**over), "en", CTX, {"T1"})
    assert any(fragment in e for e in errors), errors


def test_segments_split_text_and_references():
    assert answer.segments("A [T1] and [E2].") == [
        {"text": "A "},
        {"ref": "T1"},
        {"text": " and "},
        {"ref": "E2"},
        {"text": "."},
    ]


# --- settings guard --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("provider", ["openai", "hosted", "anthropic"])
def test_hosted_providers_are_refused_at_startup(provider):
    env = {k: v for k, v in os.environ.items() if not k.startswith("AI_")}
    env.update({"AI_PROVIDER": provider, "DJANGO_SETTINGS_MODULE": "config.settings_test"})
    r = subprocess.run([sys.executable, "-c", "import django; django.setup()"], cwd=BACKEND, env=env,
                       capture_output=True, text=True, timeout=60)  # fmt: skip
    assert r.returncode != 0
    assert "AI_PROVIDER must be local, fake or disabled" in r.stderr


def _start(**env_vars):
    env = {k: v for k, v in os.environ.items() if not k.startswith("AI_")}
    env.update({"DJANGO_SETTINGS_MODULE": "config.settings_test", **env_vars})
    return subprocess.run([sys.executable, "-c", "import django; django.setup()"], cwd=BACKEND, env=env,
                          capture_output=True, text=True, timeout=60)  # fmt: skip


def test_the_daily_allowance_is_switched_off_only_in_an_evaluation_environment():
    """CP1 deviation 5, as approved: AI_USER_DAILY_TOKENS=0 only where explicitly configured for evaluation."""
    refused = _start(AI_USER_DAILY_TOKENS="0")
    assert refused.returncode != 0 and "AI_USER_DAILY_TOKENS must be positive" in refused.stderr
    assert _start(AI_USER_DAILY_TOKENS="-5").returncode != 0
    assert _start(AI_USER_DAILY_TOKENS="0", AI_EVALUATION_ENVIRONMENT="true").returncode == 0
    assert _start().returncode == 0  # the default allowance


def test_the_final_answer_schema_is_strict_compatible():
    """Strict tool schemas: every object closes additionalProperties and requires all of its properties."""

    def walk(s):
        if s.get("type") == "object":
            assert s.get("additionalProperties") is False
            assert set(s.get("required", [])) == set(s.get("properties", {})), s
        for sub in (s.get("properties") or {}).values():
            walk(sub)
        if isinstance(s.get("items"), dict):
            walk(s["items"])

    walk(answer.SCHEMA)
    json.dumps(answer.SCHEMA)


def test_the_local_temperature_is_bounded():
    assert _start(AI_LOCAL_TEMPERATURE="0.2").returncode == 0
    refused = _start(AI_LOCAL_TEMPERATURE="3")
    assert refused.returncode != 0 and "AI_LOCAL_TEMPERATURE must be between 0 and 2" in refused.stderr

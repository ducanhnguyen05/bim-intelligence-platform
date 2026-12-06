"""v0.5.0 CP4 pre-freeze changes: the per-call timeout by model profile (35 s for Qwen3.5) inside the run's deadline,
gpt-oss at reasoning effort medium by default, and "kpl" for pieces in Finnish texts (display only)."""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from assistant import outcome
from assistant.models import AiProposal, AiRun
from assistant.providers import ProviderError, install_for_tests, profiles
from assistant.providers.fake import ScriptedProvider, call, turn

from .assistant_helpers import ai_on, riverside  # noqa: F401
from .test_assistant_core import BACKEND
from .test_assistant_cp31 import _captured, _hinges_for_hang_door
from .test_assistant_orchestrator import _fresh_sessions, ask, final  # noqa: F401
from .test_assistant_proposals import extracted, op

pytestmark = pytest.mark.django_db


# --- the per-call timeout, by profile, at startup ---------------------------------------------------------------------


def _timeout(**env_vars) -> subprocess.CompletedProcess:
    """A fresh start with these settings; prints the effective per-call timeout."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("AI_")}
    env.update({"DJANGO_SETTINGS_MODULE": "config.settings_test", **env_vars})
    return subprocess.run([sys.executable, "-c", "import django; django.setup(); from django.conf import settings; "
                           "print(settings.AI_PROVIDER_TIMEOUT_SECONDS)"], cwd=BACKEND, env=env, capture_output=True,
                          text=True, timeout=60)  # fmt: skip


def test_qwen_gets_35_seconds_per_model_call_by_default():
    r = _timeout()
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "35"


def test_gpt_oss_keeps_25_seconds_per_model_call_by_default():
    r = _timeout(AI_LOCAL_PROFILE="gpt-oss")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "25"


def test_an_explicit_per_call_timeout_applies_to_any_profile():
    for profile in ("qwen3.5", "gpt-oss"):
        r = _timeout(AI_LOCAL_PROFILE=profile, AI_PROVIDER_TIMEOUT_SECONDS="30")
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "30"


def test_a_per_call_timeout_longer_than_the_run_deadline_is_refused_at_startup():
    r = _timeout(AI_PROVIDER_TIMEOUT_SECONDS="61")
    assert r.returncode != 0
    assert "AI_PROVIDER_TIMEOUT_SECONDS must be between 1 and AI_RUN_DEADLINE_SECONDS" in r.stderr


# --- the per-call timeout inside the run's deadline -------------------------------------------------------------------


class Clock:
    """time.monotonic with an offset that a slow model call advances (no real waiting)."""

    def __init__(self, monkeypatch):
        self.offset = 0.0
        real = time.monotonic
        monkeypatch.setattr(time, "monotonic", lambda: real() + self.offset)


class SlowModel(ScriptedProvider):
    """Scripted turns that each take some seconds on the clock; records the timeout every call was given."""

    def __init__(self, clock: Clock, *steps):
        super().__init__([s for s, _ in steps])
        self.clock, self.seconds, self.timeouts = clock, [s for _, s in steps], []

    def generate(self, messages, tools, tool_choice, max_tokens, timeout):
        self.timeouts.append(timeout)
        self.clock.offset += self.seconds[len(self.timeouts) - 1]
        return super().generate(messages, tools, tool_choice, max_tokens, timeout)


@pytest.fixture
def deadline(settings):
    settings.AI_PROVIDER_TIMEOUT_SECONDS, settings.AI_RUN_DEADLINE_SECONDS = 35, 60
    return settings


def test_a_read_call_gets_the_full_timeout_and_then_only_the_time_left(riverside, ai_on, deadline, monkeypatch):  # noqa: F811
    clock = Clock(monkeypatch)
    model = SlowModel(clock, (turn(call("search_tasks", {"overdue": True})), 30), (turn(final("Done.")), 1))
    install_for_tests(model)
    r, d = ask(riverside, "demo.manager")
    assert r.status_code == 200, d
    assert model.timeouts[0] == 35
    assert 29 < model.timeouts[1] <= 30  # 60 s deadline - 30 s already spent: never extended


def test_no_read_call_starts_when_the_deadline_is_all_but_spent(riverside, ai_on, deadline, monkeypatch):  # noqa: F811
    clock = Clock(monkeypatch)
    model = SlowModel(clock, (turn(call("search_tasks", {"overdue": True})), 30),
                      (turn(call("search_tasks", {"status": "blocked"})), 29.5), (turn(final("Done.")), 0))  # fmt: skip
    install_for_tests(model)
    r, d = ask(riverside, "demo.manager")
    assert r.status_code == 504 and d["code"] == "ai_timeout"
    assert len(model.timeouts) == 2  # the third call is never made
    assert AiRun.objects.get().error_code == "ai_timeout"


def test_an_extraction_repair_gets_only_the_time_left(riverside, ai_on, deadline, monkeypatch):  # noqa: F811
    clock = Clock(monkeypatch)
    model = SlowModel(clock, (turn(text="not a call"), 50),
                      (extracted(op("update_task", "Hang door G-01", ("priority", "to high", "high"))), 1))  # fmt: skip
    install_for_tests(model)
    r, d = ask(riverside, "demo.manager", "Set the priority of Hang door G-01 to high.")
    assert r.status_code == 200, d
    assert model.timeouts[0] == 35 and 9 < model.timeouts[1] <= 10
    assert [c["kind"] for c in d["proposals"]] == ["update_task"]


def test_no_extraction_repair_starts_when_the_deadline_is_all_but_spent(riverside, ai_on, deadline, monkeypatch):  # noqa: F811
    clock = Clock(monkeypatch)
    model = SlowModel(clock, (turn(text="not a call"), 59.5),
                      (extracted(op("update_task", "Hang door G-01", ("priority", "to high", "high"))), 0))  # fmt: skip
    install_for_tests(model)
    r, d = ask(riverside, "demo.manager", "Set the priority of Hang door G-01 to high.")
    assert r.status_code == 504 and d["code"] == "ai_timeout"
    assert len(model.timeouts) == 1 and AiProposal.objects.count() == 0


def test_a_model_call_that_times_out_ends_the_question_without_changes(riverside, ai_on, deadline, monkeypatch):  # noqa: F811
    clock = Clock(monkeypatch)

    def slow(messages, tools, tool_choice):
        raise ProviderError("timeout", "model server timed out")

    model = SlowModel(clock, (slow, 35))
    install_for_tests(model)
    r, d = ask(riverside, "demo.manager", "Set the priority of Hang door G-01 to high.")
    assert r.status_code == 504 and d["code"] == "ai_timeout"
    assert model.timeouts == [35] and AiProposal.objects.count() == 0


# --- gpt-oss at reasoning effort medium -------------------------------------------------------------------------


def test_gpt_oss_reasons_at_medium_effort_unless_the_operator_sets_another():
    assert profiles.get("gpt-oss").reasoning_effort == "medium"
    assert profiles.reasoning_effort("gpt-oss", "") == "medium"
    assert profiles.reasoning_effort("gpt-oss", "low") == "low"
    assert profiles.reasoning_effort("qwen3.5", "") is None
    assert profiles.reasoning_effort("qwen3.5", "high") is None  # never sent to a model that does not take it


def test_the_gpt_oss_request_carries_medium_effort_by_default(settings, monkeypatch):
    provider, sent = _captured(settings, monkeypatch, "gpt-oss")
    provider.generate([{"role": "user", "content": "hi"}], [], "required", 100, 5)
    assert sent[-1]["reasoning_effort"] == "medium"


def test_the_evaluation_report_records_the_effective_profile(settings):
    from assistant.management.commands.ai_eval import profile_metadata

    settings.AI_LOCAL_PROFILE, settings.AI_LOCAL_REASONING_EFFORT = "gpt-oss", ""
    settings.AI_PROVIDER_TIMEOUT_SECONDS = 25
    meta = profile_metadata()
    assert (meta["name"], meta["reasoning_effort"], meta["provider_timeout_seconds"]) == ("gpt-oss", "medium", 25)
    settings.AI_LOCAL_PROFILE = "qwen3.5"
    meta = profile_metadata()
    assert meta["reasoning_effort"] is None and meta["chat_template_kwargs"] == {"enable_thinking": False}


# --- "kpl" for pieces in Finnish (display only) -----------------------------------------------------------------------


def _reserve(state, **over):
    base = {"n": 1, "kind": "reserve_material", "state": state, "target": "Hang door G-01"}
    return outcome.Outcome(**{**base, **over})


def test_the_finnish_outcome_text_counts_pieces_in_kpl():
    o = _reserve(outcome.PREPARED, proposal="p1", summary={"quantity": "2", "unit": "pcs", "code": "HINGE-EI30"})
    fi, en = outcome.text("fi", [o]), outcome.text("en", [o])
    assert "2 kpl HINGE-EI30" in fi and "pcs" not in fi
    assert "2 pcs HINGE-EI30" in en


def test_the_finnish_stock_refusal_counts_pieces_in_kpl():
    o = _reserve(outcome.INVALID, reason="insufficient_stock", detail={"available": "3", "unit": "pcs"})
    assert "saatavilla 3 kpl" in outcome.text("fi", [o])
    assert "3 pcs available" in outcome.text("en", [o])


def test_other_units_are_shown_as_stored():
    o = _reserve(outcome.PREPARED, proposal="p1", summary={"quantity": "2.5", "unit": "m", "code": "CABLE-1"})
    assert "2.5 m CABLE-1" in outcome.text("fi", [o])


def test_a_finnish_reservation_says_kpl_while_the_card_keeps_the_stored_unit(riverside, ai_on):  # noqa: F811
    _hinges_for_hang_door(riverside)
    reserve = op("reserve_material", "Hang door G-01", ("material", "saranaa", None), ("quantity", "2", "2"))
    install_for_tests(ScriptedProvider([extracted(reserve)]))
    r, d = ask(riverside, "demo.logistics", "Varaa tehtävälle Hang door G-01 2 saranaa.", language="fi")
    assert r.status_code == 200, d
    (card,) = d["proposals"]
    assert card["preview"]["requirement"]["unit"] == "pcs"  # the API and the stored unit are unchanged
    assert "2 kpl" in d["answer"]["text"] and "pcs" not in d["answer"]["text"]

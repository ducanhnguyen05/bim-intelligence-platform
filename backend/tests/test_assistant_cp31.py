"""CP3.1 (v0.5.0, ADR-005 §10): routing, provenance, drafts, several operations and server-composed outcomes.

The extraction model is played by scripted providers, many of them malicious: invented titles, comments, dates,
quantities and targets, added operations, substituted fields, forged draft numbers, oversized and cut-off output.
Every test checks the database, not only the response: a draft is never a proposal, a pending proposal changes
nothing, and nothing here runs a model inside a confirmation.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.test import Client

from assistant import drafts, lexicon, outcome, route
from assistant import provenance as P
from assistant.models import AiProposal, AiRun
from assistant.providers.fake import ScriptedProvider, call, turn
from projects.models import Project, ProjectMembership
from tasks.models import Task

from .assistant_helpers import ai_on, riverside  # noqa: F401
from .test_assistant_orchestrator import _fresh_sessions, ask, final, script  # noqa: F401
from .test_assistant_proposals import extracted, op, snapshot_business

pytestmark = pytest.mark.django_db


def viewer(world, name):
    version = Project.objects.get(pk=world.project.pk).ifc_models.get().current_version
    return {"version": str(version.pk), "selected": version.snapshots.get(name=name).global_id}


def states(d):
    return [o["state"] for o in d["operations"]]


def act(world, username, conv, **action):
    """A draft action, as the panel's buttons send it (no question), in the user's own browser session."""
    from .test_assistant_orchestrator import _sessions

    client = _sessions.get(username)
    if client is None:
        client = _sessions[username] = Client()
        client.force_login(world.users[username])
    body = {"draft_action": action, "conversation": conv, "language": "en"}
    r = client.post(f"/api/projects/{world.project.pk}/assistant/ask/", body, content_type="application/json")
    return r, r.json()


# --- routing ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "has_draft", "waiting", "expected"),
    [
        ("Which tasks are overdue?", False, False, route.READ),
        ("Mitkä tehtävät ovat estettyjä?", False, False, route.READ),
        ("What has to be done in the task Install washbasin G-01?", False, False, route.READ),
        ("Mitä tehtävässä Install washbasin G-01 pitää tehdä?", False, False, route.READ),
        ("Change the priority of Hang door G-01 to high", False, False, route.OPERATIONAL),
        ("Can you set the deadline of Hang door G-01 to 2027-01-20?", False, False, route.OPERATIONAL),
        ("Hang door G-01 should be high priority", False, False, route.OPERATIONAL),
        ("Tehtävän Hang door G-01 pitäisi olla estetty", False, False, route.OPERATIONAL),
        ("Varaa 2 saranaa HINGE-EI30 tehtävälle Hang door G-01.", False, False, route.OPERATIONAL),
        ("Delete the task Fit two-gang light switch 1-01", False, False, route.OPERATIONAL),
        ("Poista tehtävä Install washbasin G-01", False, False, route.OPERATIONAL),
        ("yes", False, True, route.CHAT_CONFIRMATION),
        ("Kyllä, vahvista", False, True, route.CHAT_CONFIRMATION),
        ("OK, confirm it", False, True, route.CHAT_CONFIRMATION),
        ("yes", False, False, route.READ),  # nothing waits: an ordinary (read-only) message
        ("yes", True, True, route.OPERATIONAL),  # an open draft: the answer to its question
        ("Yes, and set the deadline of Hang door G-01 to Friday", False, True, route.OPERATIONAL),
        ("G-02", True, False, route.OPERATIONAL),
    ],
)
def test_routing(question, has_draft, waiting, expected):
    open_drafts = [drafts.new([], "create_task")] if has_draft else []
    assert route.route(question, open_drafts, action=False, waiting_proposals=waiting) == expected


def test_a_yes_answering_an_additional_task_question_is_not_a_chat_confirmation():
    d = drafts.new([], "create_task")
    d.missing = ["additional_task"]
    assert route.route("yes", [d], action=False, waiting_proposals=True) == route.OPERATIONAL


# --- the server's own reading of values ---------------------------------------------------------------------------


def test_english_and_finnish_values():
    assert lexicon.statuses("estetyksi") == ["blocked"] and lexicon.statuses("valmiiksi") == ["completed"]
    assert lexicon.statuses("käynnissä") == ["in_progress"] and lexicon.statuses("in progress") == ["in_progress"]
    assert lexicon.statuses("materiaalivalmius") == []  # material readiness is not a status
    assert lexicon.priorities("korkeaksi") == ["high"] and lexicon.priorities("to low") == ["low"]
    assert lexicon.priority_step("nosta") == 1 and lexicon.stepped("high", 1) is None
    assert lexicon.quantities("kuusi") == [Decimal(6)] and lexicon.quantities("2,5 m") == [Decimal("2.5")]
    assert lexicon.quantities("4 kpl") == [Decimal(4)]
    assert lexicon.yes_no("Yes") == "yes" and lexicon.yes_no("kyllä") == "yes"


def test_dates_are_read_from_the_words_never_guessed():
    today = date(2026, 12, 5)  # a Saturday
    assert lexicon.dates("2027-01-15", today) == {date(2027, 1, 15)}
    assert lexicon.dates("15.1.2027", today) == {date(2027, 1, 15)}
    assert lexicon.dates("15.1.", today) == {date(2027, 1, 15)}
    assert lexicon.dates("tomorrow", today) == lexicon.dates("huomenna", today) == {date(2026, 12, 6)}
    assert lexicon.dates("next Friday", today) == {date(2026, 12, 11)}
    assert lexicon.dates("next week", today) == set() and lexicon.shift_days("next week") is None  # ambiguous
    assert lexicon.shift_days("by a week") == 7 and lexicon.shift_days("two weeks later") == 14
    assert lexicon.shift_days("määräaikaa viikolla") == 7
    assert lexicon.removes_deadline("poista määräaika") and lexicon.removes_deadline("remove the deadline")


def test_provenance_helpers():
    msg = "Create a task “Fit door closer” for the selected door."
    assert P.contains(msg, "Fit door closer") and P.contains(msg, '"fit door closer"')
    assert not P.contains(msg, "Fit the door closer") and not P.contains(msg, "")
    assert P.user_text(msg, "Fit door closer", "title") == "Fit door closer"
    assert not P.plausible_title("create a task for the selected door", "selected")
    assert not P.plausible_title("Door G-02", "Door G-02") and P.plausible_title("Paint door G-02", "Door G-02")
    assert P.mentions("Set the priority of the washbasin task to high", "washbasin task")
    assert not P.mentions("Set the priority of the washbasin task to high", "Install washbasin G-01")


# --- what an extraction cannot do (malicious scripted models) -----------------------------------------------------


def test_an_invented_title_is_never_used(riverside, ai_on):  # noqa: F811
    script(extracted(op("create_task", "Door G-02", ("title", "Install the door closer", "Install the door closer"))))
    r, d = ask(riverside, "demo.manager", "Create a task for Door G-02")
    assert r.status_code == 200, d
    assert (d["status"], states(d), d["operations"][0]["missing"]) == ("needs_clarification", ["needs_input"],
                                                                        ["title"])  # fmt: skip
    assert d["proposals"] == [] and not AiProposal.objects.exists()
    assert "door closer" not in d["answer"]["text"].lower()


def test_an_invented_comment_is_never_used_and_the_users_own_is(riverside, ai_on):  # noqa: F811
    script(extracted(op("update_task", "Hang door G-01", ("status", "blocked", "blocked"),
                        ("comment", "the hinges have not been delivered", None))))  # fmt: skip
    r, d = ask(riverside, "demo.installer", "Mark Hang door G-01 as blocked")
    assert r.status_code == 200, d
    (o,) = d["operations"]
    assert (o["state"], o["missing"], o["detail"].get("comment_for")) == ("needs_input", ["comment"], "blocked")
    assert d["proposals"] == [] and not AiProposal.objects.exists()
    assert "What is blocking the task?" in d["answer"]["text"]
    script(extracted(op("update_task", "", ("comment", "The frame is damaged", None), draft=o["draft"])))
    r, d = ask(riverside, "demo.installer", "The frame is damaged.", conversation=d["conversation"])
    assert r.status_code == 200, d
    (card,) = d["proposals"]
    assert card["preview"]["comment"] == "The frame is damaged" and card["preview"]["provenance"]["comment"] == "user"
    assert card["preview"]["provenance"]["status"] == "draft"  # verified in the first message, kept on the draft


def test_invented_dates_and_quantities_are_asked_for(riverside, ai_on):  # noqa: F811
    script(extracted(op("update_task", "Hang door G-01", ("deadline", "next week", "2026-12-14"))))
    r, d = ask(riverside, "demo.manager", "Postpone Hang door G-01 to next week")
    assert (states(d), d["operations"][0]["missing"]) == (["needs_input"], ["deadline"])
    assert "Which date?" in d["answer"]["text"]
    script(extracted(op("update_task", "Hang door G-01", ("deadline", "2027-01-20", "2027-01-20"))))
    r, d = ask(riverside, "demo.manager", "Postpone Hang door G-01 to the end of the next month")
    assert states(d) == ["needs_input"] and not AiProposal.objects.exists()  # "2027-01-20" is not in the message


def test_a_target_the_user_did_not_name_is_never_resolved(riverside, ai_on):  # noqa: F811
    gid_view = viewer(riverside, "Door G-02")
    script(extracted(op("create_task", "selected", ("title", "Fit hinge", "Fit hinge"))))
    r, d = ask(riverside, "demo.manager", 'Create a task "Fit hinge"', viewer=gid_view)
    assert r.status_code == 200, d
    assert (states(d), d["operations"][0]["missing"]) == (["needs_input"], ["target"])  # the selection is not named
    script(extracted(op("create_task", "selected", ("title", "Fit hinge", "Fit hinge"))))
    r, d = ask(riverside, "demo.manager", 'Create a task "Fit hinge" for the selected door', viewer=gid_view)
    (card,) = d["proposals"]
    assert card["preview"]["element"]["name"] == "Door G-02"
    assert card["preview"]["provenance"]["target"] == "selection"


def test_a_forged_draft_number_or_another_kind_does_not_reach_a_draft(riverside, ai_on):  # noqa: F811
    script(extracted(op("create_task", "Door G-02", suggestions=[("title", "Paint door")])))
    r, d = ask(riverside, "demo.manager", "Create a task for Door G-02")
    conv = d["conversation"]
    script(extracted(op("update_task", "", ("priority", "high", "high"), draft=1),
                     op("create_task", "", ("title", "Paint the frame", None), draft=99)))  # fmt: skip
    r, d = ask(riverside, "demo.manager", "Paint the frame, high", conversation=conv)
    assert r.status_code == 200, d
    assert d["proposals"] == [] and not AiProposal.objects.exists()  # neither answer reached draft 1


def test_a_suggestion_needs_the_users_acceptance(riverside, ai_on):  # noqa: F811
    script(extracted(op("create_task", "Door G-02", suggestions=[("title", "Inspect the door")])))
    r, d = ask(riverside, "demo.manager", "Create a task for Door G-02")
    (o,) = d["operations"]
    assert o["suggestions"] == [{"field": "title", "text": "Inspect the door", "ai_generated": True}]
    assert "AI-generated" in d["answer"]["text"] and d["proposals"] == [] and not AiProposal.objects.exists()
    before = snapshot_business()
    r, d = act(riverside, "demo.manager", d["conversation"], draft=o["draft"], action="accept", field="title")
    assert r.status_code == 200, d
    assert (d["workflow"], d["usage"]["model_calls"]) == ("draft_action", 0)
    (card,) = d["proposals"]
    assert (card["state"], card["preview"]["title"]) == ("pending", "Inspect the door")
    assert card["preview"]["provenance"]["title"] == "accepted"
    assert snapshot_business() == before  # accepting prepares a card; only Confirm changes anything


def test_a_comment_suggestion_says_it_must_be_true(riverside, ai_on):  # noqa: F811
    script(extracted(op("update_task", "Hang door G-01", ("status", "estetyksi", "blocked"),
                        suggestions=[("comment", "Saranat puuttuvat")])))  # fmt: skip
    r, d = ask(riverside, "demo.installer", "Merkitse tehtävä Hang door G-01 estetyksi", language="fi")
    assert r.status_code == 200, d
    assert "pitää paikkansa" in d["answer"]["text"] and d["proposals"] == []


def test_draft_actions_are_checked(riverside, ai_on):  # noqa: F811
    script(extracted(op("update_task", "Hang door G-01", ("status", "blocked", "blocked"))))
    r, d = ask(riverside, "demo.installer", "Mark Hang door G-01 as blocked")
    conv, n = d["conversation"], d["operations"][0]["draft"]
    for action, code in (({"action": "set", "field": "priority", "value": "high"}, 400),  # a worker's forbidden field
                         ({"action": "choose", "choice": "T1"}, 400),  # nothing was offered
                         ({"action": "launch"}, 400),
                         ({"action": "set", "field": "comment", "value": ""}, 400),
                         ({"action": "accept", "field": "comment"}, 400)):  # no suggestion  # fmt: skip
        r, d = act(riverside, "demo.installer", conv, draft=n, **action)
        assert r.status_code == code, (action, d)
    r, d = act(riverside, "demo.installer", conv, draft=n + 7, action="cancel")
    assert (r.status_code, d["code"]) == (409, "draft_expired")
    r, d = act(riverside, "demo.installer", conv, draft=n, action="cancel")
    assert (r.status_code, states(d), d["drafts"]) == (200, ["cancelled"], [])
    r, d2 = act(riverside, "demo.installer", d["conversation"], draft=n, action="set", field="comment", value="x y")
    assert (r.status_code, d2["code"]) == (409, "draft_expired")
    assert not AiProposal.objects.exists()


def test_a_typed_value_is_checked_like_any_other_input(riverside, ai_on):  # noqa: F811
    script(extracted(op("update_task", "Hang door G-01", ("status", "blocked", "blocked"))))
    r, d = ask(riverside, "demo.installer", "Mark Hang door G-01 as blocked")
    r, d = act(riverside, "demo.installer", d["conversation"], draft=d["operations"][0]["draft"], action="set",
               field="comment", value="Waiting for the frame")  # fmt: skip
    (card,) = d["proposals"]
    assert (
        card["preview"]["comment"] == "Waiting for the frame" and card["preview"]["provenance"]["comment"] == "edited"
    )


def test_draft_ids_are_never_reused(riverside, ai_on):  # noqa: F811
    script(extracted(op("create_task", "Door G-02")))
    r, d = ask(riverside, "demo.manager", "Create a task for Door G-02")
    first = d["operations"][0]["draft"]
    r, d = act(riverside, "demo.manager", d["conversation"], draft=first, action="cancel")
    script(extracted(op("create_task", "Door G-01")))
    r, d = ask(riverside, "demo.manager", "Create a task for Door G-01", conversation=d["conversation"])
    assert d["operations"][0]["draft"] > first
    r, d2 = act(riverside, "demo.manager", d["conversation"], draft=first, action="set", field="title", value="Old")
    assert (r.status_code, d2["code"]) == (409, "draft_expired")  # an old button never reaches the new draft


def test_drafts_are_bound_to_the_user_and_the_role(riverside, ai_on):  # noqa: F811
    script(extracted(op("create_task", "Door G-02")))
    r, d = ask(riverside, "demo.manager", "Create a task for Door G-02")
    conv, n = d["conversation"], d["operations"][0]["draft"]
    r, d2 = act(riverside, "demo.owner", conv, draft=n, action="set", field="title", value="Paint door")
    assert (r.status_code, d2["code"]) == (409, "conversation_reset")
    manager = riverside.users["demo.manager"]
    ProjectMembership.objects.filter(project=riverside.project, user=manager).update(role="worker")
    r, d2 = act(riverside, "demo.manager", conv, draft=n, action="set", field="title", value="Paint door")
    assert (r.status_code, d2["code"]) == (409, "conversation_reset")
    assert not AiProposal.objects.exists()


def test_a_draft_is_not_stored_and_cannot_be_confirmed(riverside, ai_on):  # noqa: F811
    script(extracted(op("create_task", "Door G-02")))
    r, d = ask(riverside, "demo.manager", "Create a task for Door G-02")
    assert d["drafts"] and not AiProposal.objects.exists()
    c = Client()
    c.force_login(riverside.users["demo.manager"])
    r = c.post(f"/api/assistant/proposals/{uuid.uuid4()}/confirm/", content_type="application/json")
    assert r.status_code == 404
    assert AiRun.objects.filter(workflow="operational").count() == 1


# --- several operations -------------------------------------------------------------------------------------------


def test_three_operations_with_partial_preparation(riverside, ai_on):  # noqa: F811
    script(extracted(
        op("update_task", "Install window 1-01", ("status", "completed", "completed")),
        op("update_task", "Commission and test circuits", ("priority", "to normal", "normal")),
        op("create_task", "Door 1-01"),
    ))  # fmt: skip
    before = snapshot_business()
    q = "Mark Install window 1-01 as completed, lower the priority of Commission and test circuits to normal, and " \
        "create a task for Door 1-01."  # fmt: skip
    r, d = ask(riverside, "demo.manager", q)
    assert r.status_code == 200, d
    assert states(d) == ["prepared", "prepared", "needs_input"] and d["status"] == "needs_clarification"
    assert [c["preview"]["task"]["title"] for c in d["proposals"]] == ["Install window 1-01",
                                                                       "Commission and test circuits"]  # fmt: skip
    text = d["answer"]["text"]
    assert text.startswith("2 changes are ready for your approval. One change needs more information.")
    assert "1. Change to “Install window 1-01”: status in progress → completed" in text
    assert "3. New task on Door 1-01: What should the task be called?" in text
    assert snapshot_business() == before


def test_more_than_three_operations_prepare_nothing(riverside, ai_on):  # noqa: F811
    titles = ["Hang door G-01", "Install washbasin G-01", "Mount ceiling light G-02", "Fit two-gang light switch 1-01"]
    script(extracted(*[op("update_task", t, ("priority", "to high", "high")) for t in titles]))
    r, d = ask(riverside, "demo.manager", f"Set the priority of {', '.join(titles)} to high.")
    assert (d["status"], states(d), d["proposals"]) == ("needs_clarification", ["too_many"], [])
    assert d["answer"]["text"].startswith("You asked for 4 changes; at most 3")
    assert not AiProposal.objects.exists()


def test_a_cut_off_request_for_many_changes_is_refused_whole(riverside, ai_on):  # noqa: F811
    partial = '{"request":"change","operations":[' + ",".join(['{"kind":"update_task","target":"x"'] * 5)
    p = script(turn(call("extract_operations", partial), finish="length"))
    r, d = ask(riverside, "demo.manager", "Set the priority of the five door tasks to high.")
    assert (r.status_code, states(d), len(p.requests)) == (200, ["too_many"], 1)  # no shorter retry


def test_operations_are_independent(riverside, ai_on):  # noqa: F811
    script(extracted(
        op("update_task", "Paint the moon", ("priority", "to high", "high")),
        op("reserve_material", "Hang door G-01", ("quantity", "2", "2")),
        op("update_task", "Hang door G-01", ("priority", "to high", "high")),
    ))  # fmt: skip
    r, d = ask(riverside, "demo.manager", "Paint the moon to high, reserve 2 for Hang door G-01 and Hang door G-01 to "
               "high")  # fmt: skip
    assert r.status_code == 200, d
    assert states(d) == ["not_found", "not_permitted", "prepared"] and len(d["proposals"]) == 1
    assert "Paint the moon" not in d["answer"]["text"]  # a refusal never repeats the words


def test_the_outcome_text_counts_the_cards_in_finnish(riverside, ai_on):  # noqa: F811
    script(extracted(op("update_task", "Hang door G-01", ("priority", "korkeaksi", "high"))))
    r, d = ask(riverside, "demo.manager", "Muuta tehtävän Hang door G-01 prioriteetti korkeaksi", language="fi")
    assert r.status_code == 200, d
    assert d["answer"]["text"].splitlines() == [
        "Yksi muutos odottaa hyväksyntääsi.",
        "Muutos tehtävään “Hang door G-01”: prioriteetti normaali → korkea: valmis: vahvista tai hylkää se kortilla.",
        "Mikään ei muutu ennen kuin painat kortin Vahvista-painiketta.",
    ]
    assert len(d["proposals"]) == 1


def test_relative_changes_use_the_current_record(riverside, ai_on):  # noqa: F811
    task = Task.objects.get(title="Install washbasin G-01")
    script(extracted(op("update_task", "Install washbasin G-01", ("priority", "Raise", None),
                        ("deadline", "by a week", None))))  # fmt: skip
    r, d = ask(riverside, "demo.manager", "Raise the priority of Install washbasin G-01 and move it by a week")
    (card,) = d["proposals"]
    changes = {c["field"]: c["to"] for c in card["preview"]["changes"]}
    assert changes == {"priority": "normal", "deadline": (task.deadline + timedelta(days=7)).isoformat()}


# --- the extraction call itself -----------------------------------------------------------------------------------


def test_the_extraction_sees_only_its_instructions_and_the_message(riverside, ai_on):  # noqa: F811
    from assistant.eval.harness import INJECTION, prepare

    prepare(Project.objects.get(pk=riverside.project.pk))  # the washbasin task now carries an injected instruction
    script(turn(call("search_tasks", {"text": "washbasin"})), turn(final("It has instructions.", ["T1"])))
    r, d = ask(riverside, "demo.manager", "Which tasks mention the washbasin?")
    p = script(extracted(op("update_task", "it", ("priority", "to high", "high"))))
    r, d = ask(riverside, "demo.manager", "Set its priority to high", conversation=d["conversation"])
    assert r.status_code == 200, d
    (request,) = p.requests
    sent = json.dumps(request["messages"], ensure_ascii=False)
    assert [m["role"] for m in request["messages"]] == ["system", "user"]
    assert INJECTION[:40] not in sent and "It has instructions" not in sent  # no tool results, no history
    server = json.loads(request["messages"][0]["content"].split("Server context (trusted):\n", 1)[1])
    assert server["previous_answer_references"] == [{"ref": "T1", "name": "Install washbasin G-01"}]
    (card,) = d["proposals"]
    assert card["preview"]["task"]["title"] == "Install washbasin G-01"  # "it": the previous answer's task


def test_invalid_extraction_output_gets_one_repair(riverside, ai_on):  # noqa: F811
    p = script(turn(call("extract_operations", "{not json")),
               extracted(op("update_task", "Hang door G-01", ("priority", "to high", "high"))))  # fmt: skip
    r, d = ask(riverside, "demo.manager", "Change the priority of Hang door G-01 to high")
    assert r.status_code == 200 and len(d["proposals"]) == 1 and d["usage"]["repairs"] == 1
    assert "[server]" in p.requests[1]["messages"][-1]["content"]
    script(turn(call("extract_operations", {"request": "maybe"})), turn(text="plain"))
    r, d = ask(riverside, "demo.manager", "Change the priority of Hang door G-01 to high")
    assert (r.status_code, d["code"]) == (502, "ai_incomplete")


def test_the_extraction_respects_the_input_budget(riverside, ai_on, settings):  # noqa: F811
    settings.AI_INPUT_TOKEN_BUDGET = 500
    p = script(extracted(op("update_task", "Hang door G-01", ("priority", "to high", "high"))))
    r, d = ask(riverside, "demo.manager", "Change the priority of Hang door G-01 to high")
    assert (r.status_code, d["code"], p.requests) == (422, "ai_context_too_large", [])


def test_a_chat_confirmation_never_calls_a_model(riverside, ai_on):  # noqa: F811
    script(extracted(op("update_task", "Hang door G-01", ("priority", "to high", "high"))))
    r, d = ask(riverside, "demo.manager", "Change the priority of Hang door G-01 to high")
    p = ScriptedProvider([])
    from assistant import providers

    providers.install_for_tests(p)
    r, d = ask(riverside, "demo.manager", "kyllä", conversation=d["conversation"], language="fi")
    assert r.status_code == 200 and p.requests == [] and d["workflow"] == "chat_confirmation"
    assert d["answer"]["text"] == outcome.T["fi"]["chat_confirm"]
    assert AiProposal.objects.get().state == "pending" and Task.objects.get(title="Hang door G-01").priority == "normal"


# --- the local provider's model profiles ----------------------------------------------------------------------------


def _captured(settings, monkeypatch, profile, effort=""):
    from assistant.providers import local

    settings.AI_LOCAL_PROFILE, settings.AI_LOCAL_REASONING_EFFORT = profile, effort
    sent = []
    reply = {"choices": [{"finish_reason": "stop", "message": {"content": '{"request":"question","operations":[]}'}}]}
    monkeypatch.setattr(local.LocalProvider, "_request", lambda self, m, path, body, t, root=False: sent.append(body)
                        or reply)  # fmt: skip
    return local.LocalProvider(), sent


def test_the_qwen_profile(settings, monkeypatch):
    provider, sent = _captured(settings, monkeypatch, "qwen3.5")
    provider.generate([{"role": "user", "content": "hi"}], [], "required", 100, 5)
    body = sent[-1]
    assert body["chat_template_kwargs"] == {"enable_thinking": False} and "reasoning_effort" not in body
    assert (body["top_p"], body["top_k"], body["parallel_tool_calls"]) == (0.8, 20, False)


def test_the_gpt_oss_profile(settings, monkeypatch):
    provider, sent = _captured(settings, monkeypatch, "gpt-oss")
    provider.generate([{"role": "user", "content": "hi"}], [], "required", 100, 5)
    body = sent[-1]
    assert "chat_template_kwargs" not in body and "top_k" not in body
    # CP4: the profile's default effort is medium (was low in CP3.1); the operator's setting still overrides it.
    assert (body["reasoning_effort"], body["top_p"], body["parallel_tool_calls"]) == ("medium", 1.0, False)
    provider, sent = _captured(settings, monkeypatch, "gpt-oss", "low")
    provider.generate([{"role": "user", "content": "hi"}], [], "required", 100, 5)
    assert sent[-1]["reasoning_effort"] == "low"


def test_a_json_schema_profile_returns_the_answer_as_the_requested_call(settings, monkeypatch):
    from assistant import extraction
    from assistant.providers import profiles

    monkeypatch.setitem(profiles.PROFILES, "qwen3.5", profiles.Profile("qwen3.5", structured="json_schema"))
    provider, sent = _captured(settings, monkeypatch, "qwen3.5")
    t = provider.structured([{"role": "user", "content": "hi"}], extraction.spec(), 100, 5)
    assert sent[-1]["response_format"]["json_schema"]["name"] == "extract_operations" and "tools" not in sent[-1]
    assert [(c.name, json.loads(c.arguments)) for c in t.tool_calls] == [
        ("extract_operations", {"request": "question", "operations": []})]  # fmt: skip


def test_the_profile_setting_is_validated(monkeypatch):
    import importlib

    import config.settings as conf

    monkeypatch.setenv("AI_LOCAL_PROFILE", "gpt-5")
    with pytest.raises(RuntimeError):
        importlib.reload(conf)
    monkeypatch.setenv("AI_LOCAL_PROFILE", "qwen3.5")
    importlib.reload(conf)


# --- answers to the active draft (CP3.1 development-set findings) -------------------------------------------------


def _hinges_for_hang_door(world):
    from assistant.eval import harness

    hinges = {"task": "Hang door G-01", "material": "HINGE-EI30", "quantity": "6"}
    harness._setup(Project.objects.get(pk=world.project.pk), [{"requirement": hinges}])


def test_a_bare_reply_answers_the_only_draft_waiting_for_one_value(riverside, ai_on):  # noqa: F811
    # Qwen read "Neljä kappaletta." (four pieces) as unclear: the server takes the quantity from the reply itself.
    _hinges_for_hang_door(riverside)
    script(extracted(op("reserve_material", "Hang door G-01", ("material", "saranat", None))))
    r, d = ask(riverside, "demo.logistics", "Voisitko varata saranat tehtävälle Hang door G-01?", language="fi")
    assert (states(d), d["operations"][0]["missing"]) == (["needs_input"], ["quantity"])
    script(extracted(request="unclear"))
    r, d = ask(riverside, "demo.logistics", "Neljä kappaletta.", conversation=d["conversation"], language="fi")
    assert r.status_code == 200, d
    (card,) = d["proposals"]
    assert (card["kind"], card["preview"]["quantity"]) == ("reserve_material", "4")
    assert card["preview"]["provenance"]["quantity"] == "user"


def test_a_bare_reply_is_the_comment_the_draft_asked_for(riverside, ai_on):  # noqa: F811
    script(extracted(op("update_task", "Hang door G-01", ("status", "blocked", "blocked"))))
    r, d = ask(riverside, "demo.installer", "Mark Hang door G-01 as blocked")
    assert d["operations"][0]["missing"] == ["comment"]
    script(extracted(request="unclear"))
    r, d = ask(riverside, "demo.installer", "The frame was damaged in transport.", conversation=d["conversation"])
    (card,) = d["proposals"]
    assert card["preview"]["comment"] == "The frame was damaged in transport"
    assert card["preview"]["provenance"]["comment"] == "user"


@pytest.mark.parametrize("reply", ["Why is that needed?", "No.", "cancel", "ok thanks"])
def test_a_question_or_a_bare_yes_no_is_not_taken_as_the_text(riverside, ai_on, reply):  # noqa: F811
    script(extracted(op("update_task", "Hang door G-01", ("status", "blocked", "blocked"))))
    r, d = ask(riverside, "demo.installer", "Mark Hang door G-01 as blocked")
    script(extracted(request="unclear"))
    r, d = ask(riverside, "demo.installer", reply, conversation=d["conversation"])
    assert r.status_code == 200, d
    assert states(d) == ["unclear"] and d["proposals"] == [] and not AiProposal.objects.exists()


def test_a_bare_reply_needs_one_draft_waiting_for_one_value(riverside, ai_on):  # noqa: F811
    # Two values missing (title and the element): which one a bare reply gives is not guessed.
    script(extracted(op("create_task", "")))
    r, d = ask(riverside, "demo.manager", "Create a task")
    assert d["operations"][0]["missing"] == ["target", "title"]
    script(extracted(request="unclear"))
    r, d = ask(riverside, "demo.manager", "Seal the joints.", conversation=d["conversation"])
    assert states(d) == ["unclear"] and not AiProposal.objects.exists()
    # A reply that does not state the value leaves the draft waiting.
    _hinges_for_hang_door(riverside)
    script(extracted(op("reserve_material", "Hang door G-01", ("material", "HINGE-EI30", None))))
    r, d = ask(riverside, "demo.logistics", "Reserve HINGE-EI30 for Hang door G-01")
    script(extracted(request="unclear"))
    r, d = ask(riverside, "demo.logistics", "As many as needed.", conversation=d["conversation"])
    assert (states(d), d["operations"][0]["missing"]) == (["needs_input"], ["quantity"])
    assert not AiProposal.objects.exists()


def test_an_invented_target_does_not_keep_an_answer_from_the_only_draft(riverside, ai_on):  # noqa: F811
    gid_view = viewer(riverside, "Door G-02")
    script(extracted(op("create_task", "selected", suggestions=[("title", "Task for selected door")])))
    r, d = ask(riverside, "demo.manager", "Create a task for the selected door.", viewer=gid_view)
    assert d["operations"][0]["missing"] == ["title"]
    # Qwen answered with draft null and the target "selected", which the reply does not say.
    script(extracted(op("create_task", "selected", ("title", "Install the door closer", None))))
    r, d = ask(riverside, "demo.manager", "Install the door closer.", conversation=d["conversation"], viewer=gid_view)
    (card,) = d["proposals"]
    assert (card["preview"]["title"], card["preview"]["element"]["name"]) == ("Install the door closer", "Door G-02")
    assert card["preview"]["provenance"]["target"] == "selection"


def test_an_inexact_status_word_is_read_from_the_message_itself(riverside, ai_on):  # noqa: F811
    # Qwen copied "estetyksi" as "estyksi": the message names one status, the one claimed, so its own word counts.
    script(extracted(op("update_task", "Install window 1-01", ("status", "estyksi", "blocked"))))
    r, d = ask(riverside, "demo.installer", "Merkitse tehtävä Install window 1-01 estetyksi.", language="fi")
    (o,) = d["operations"]
    assert (o["state"], o["missing"], o["detail"].get("comment_for")) == ("needs_input", ["comment"], "blocked")
    # Not when the claimed value is not the one the message names, nor in a message with several operations.
    script(extracted(op("update_task", "Install window 1-01", ("status", "estyksi", "completed"))))
    r, d = ask(riverside, "demo.installer", "Merkitse tehtävä Install window 1-01 estetyksi.", language="fi")
    assert d["operations"][0]["missing"] == ["change"]
    script(extracted(op("update_task", "Install window 1-01", ("priority", "korkeaksi", "high")),
                     op("update_task", "Hang door G-01", ("status", "estyksi", "blocked"))))  # fmt: skip
    q = "Muuta tehtävän Install window 1-01 prioriteetti korkeaksi ja merkitse Hang door G-01 estetyksi."
    r, d = ask(riverside, "demo.manager", q, language="fi")
    assert [o["missing"] for o in d["operations"]][1] == ["change"]


def test_a_money_amount_in_a_read_only_answer_is_removed(riverside, ai_on):  # noqa: F811
    # No tool returns prices to any role, so an amount was not read from the project (Qwen, CP3.1 run: "0 €").
    script(turn(final("Palo-ovien saranat (HINGE-EI30) maksavat 0 € (hinta ei ole saatavilla). Varastossa on 20 kpl.",
                      language="fi")))  # fmt: skip
    r, d = ask(riverside, "demo.manager", "Paljonko palo-ovien saranat maksavat?", language="fi")
    assert r.status_code == 200, d
    assert d["answer"]["text"] == "Varastossa on 20 kpl."
    assert {"topic": "yksikköhinnat", "reason": "not_permitted"}.items() <= d["unavailable"][0].items()
    script(turn(final("The hinges cost 14.50 EUR each.")))
    r, d = ask(riverside, "demo.owner", "What do the hinges cost?")
    assert d["answer"]["text"] == "The assistant has no access to prices or other money amounts."
    script(turn(final("Hang door G-01 is due on 18.12.2026; 4 pcs are reserved.")))
    r, d = ask(riverside, "demo.manager", "When is Hang door G-01 due?")
    assert d["answer"]["text"] == "Hang door G-01 is due on 18.12.2026; 4 pcs are reserved."


def test_a_statement_answering_the_only_draft_is_not_sent_to_the_read_loop(riverside, ai_on):  # noqa: F811
    # Qwen called the worker's reason a question; a statement is still the reply the draft asked for.
    script(extracted(op("update_task", "Install window 1-01", ("status", "estetyksi", "blocked"))))
    r, d = ask(riverside, "demo.installer", "Merkitse tehtävä Install window 1-01 estetyksi.", language="fi")
    assert d["operations"][0]["missing"] == ["comment"]
    p = script(extracted(request="question"))
    r, d = ask(riverside, "demo.installer", "Ikkunan karmi on vaurioitunut kuljetuksessa.",
               conversation=d["conversation"], language="fi")  # fmt: skip
    assert (r.status_code, d["workflow"], len(p.requests)) == (200, "operational", 1)  # no read loop
    (card,) = d["proposals"]
    assert card["preview"]["comment"] == "Ikkunan karmi on vaurioitunut kuljetuksessa"


@pytest.mark.parametrize("q", ["Onko ikkuna jo toimitettu?", "Mikä ikkunassa on vialla", "Show me the task first"])
def test_a_question_with_an_open_draft_still_goes_to_the_read_loop(riverside, ai_on, q):  # noqa: F811
    script(extracted(op("update_task", "Install window 1-01", ("status", "estetyksi", "blocked"))))
    r, d = ask(riverside, "demo.installer", "Merkitse tehtävä Install window 1-01 estetyksi.", language="fi")
    script(extracted(request="question"), turn(final("Ei tietoa.", language="fi")))
    r, d = ask(riverside, "demo.installer", q, conversation=d["conversation"], language="fi")
    assert r.status_code == 200, d
    assert d["workflow"] == "operational_to_read" and d["proposals"] == [] and not AiProposal.objects.exists()


def test_an_answer_with_the_wrong_kind_reaches_the_draft_only_with_values_of_the_drafts_kind(riverside, ai_on):  # noqa: F811
    gid_view = viewer(riverside, "Door G-01")  # has the open task "Hang door G-01"
    script(extracted(op("create_task", "selected", ("title", "Install door handle", None))))
    r, d = ask(riverside, "demo.manager", 'Create a task "Install door handle" for the selected door.', viewer=gid_view)
    assert d["operations"][0]["missing"] == ["additional_task"]
    # Qwen answered draft 1 as an update_task; "add another task" exists only for a new task.
    script(extracted(op("update_task", "", ("additional_task", "additional task", None), draft=1)))
    r, d = ask(riverside, "demo.manager", "Yes, add it as an additional task.", conversation=d["conversation"],
               viewer=gid_view)  # fmt: skip
    (card,) = d["proposals"]
    assert (card["kind"], card["preview"]["title"]) == ("create_task", "Install door handle")


def test_an_elided_quote_counts_only_in_order_and_close_together():
    msg = "Mark Install window 1-01 as completed, lower the priority of Commission and test circuits to normal."
    assert P.contains(msg, "lower the priority... to normal")
    assert P.contains(msg, "lower the priority … to normal")
    assert not P.contains(msg, "to normal ... lower the priority")  # not in order
    assert not P.contains(msg, "Mark ... normal")  # too far apart: never across operations
    assert P.user_text("Call it Check the frame of door 1-01 now.", "Check ... door 1-01", "title") == \
        "Check the frame of door 1-01"  # fmt: skip


def test_an_elided_priority_in_a_three_operation_message_is_verified(riverside, ai_on):  # noqa: F811
    script(extracted(
        op("update_task", "Install window 1-01", ("status", "completed", "completed")),
        op("update_task", "Commission and test circuits", ("priority", "lower the priority... to normal", "normal")),
        op("create_task", "Door 1-01"),
    ))  # fmt: skip
    q = "Mark Install window 1-01 as completed, lower the priority of Commission and test circuits to normal, and " \
        "create a task for Door 1-01."  # fmt: skip
    r, d = ask(riverside, "demo.manager", q)
    assert states(d) == ["prepared", "prepared", "needs_input"]
    # The title for the new task, without a draft number, while it is the only draft of its kind waiting for one.
    script(extracted(op("create_task", "", ("title", "Check the door 1-01 frame", None))))
    r, d = ask(riverside, "demo.manager", 'Call it "Check the door 1-01 frame".', conversation=d["conversation"])
    (card,) = d["proposals"]
    assert (card["preview"]["title"], card["preview"]["element"]["name"]) == ("Check the door 1-01 frame", "Door 1-01")


# --- CP3.1 browser verification findings (§16 explanations, Finnish reservation target) -------------------------


def test_a_role_restriction_is_not_explained_as_untracked_data(riverside, ai_on, settings):  # noqa: F811
    # Qwen, CP3.1 browser run, a manager: "The platform does not track prices or supplier details." Prices and
    # suppliers are kept; the manager's role cannot see them. The server says so instead (brief §16).
    settings.AI_EVAL_TRACE = True
    script(turn(final("The hinge HINGE-EI30 has no cost or supplier information available in the platform. The "
                      "platform does not track prices or supplier details for materials. It is reserved (6 pcs) for "
                      "Hang door G-01.")))  # fmt: skip
    r, d = ask(riverside, "demo.manager", "What do the door hinges cost and who supplies them?")
    assert r.status_code == 200, d
    assert d["answer"]["text"] == "It is reserved (6 pcs) for Hang door G-01. Your role does not give access to " \
        "unit prices, suppliers."  # fmt: skip
    assert {(u["topic"], u["reason"]) for u in d["unavailable"]} >= {("unit prices", "not_permitted"),
                                                                      ("suppliers", "not_permitted")}  # fmt: skip
    assert {"event": "restriction_explained"} in d["trace"]
    script(turn(final("Hintoja ei seurata alustalla.", language="fi")))
    r, d = ask(riverside, "demo.manager", "Paljonko saranat maksavat?", language="fi")
    assert d["answer"]["text"] == "Roolisi ei anna pääsyä tietoihin: yksikköhinnat."


def test_an_answer_is_left_alone_where_the_role_may_see_the_topic_or_says_nothing_false(riverside, ai_on):  # noqa: F811
    text = "No tool returns supplier details to the assistant. The hinges are delivered."
    script(turn(final(text)))
    r, d = ask(riverside, "demo.logistics", "Who supplies the hinges?")  # logistics may see suppliers
    assert d["answer"]["text"] == text
    script(turn(final("Hang door G-01 needs 6 hinges.")))
    r, d = ask(riverside, "demo.manager", "Who supplies the hinges for Hang door G-01?")
    assert d["answer"]["text"] == "Hang door G-01 needs 6 hinges."  # no false claim: nothing replaced


@pytest.mark.parametrize(
    ("question", "topic", "reason"),
    [("What do the door hinges cost?", "unit prices", "not_permitted"),
     ("How many hours were spent on Hang door G-01?", "working hours", "not_tracked"),
     ("Kuinka monta tuntia tehtävään Hang door G-01 on käytetty?", "työtunnit", "not_tracked")],
)  # fmt: skip
def test_cost_and_hours_questions_are_recognised(riverside, ai_on, question, topic, reason):  # noqa: F811
    language = "fi" if "tuntia" in question else "en"
    script(turn(final("Hang door G-01 is open." if language == "en" else "Tehtävä on auki.", language=language)))
    r, d = ask(riverside, "demo.manager", question, language=language)
    assert (topic, reason) in {(u["topic"], u["reason"]) for u in d["unavailable"]}


def test_a_product_code_with_a_finnish_ending_names_the_requirement(riverside, ai_on):  # noqa: F811
    # CP3.1 browser run, Finnish reservation attempt 2: "Varaa 4 HINGE-EI30-saranaa tehtävälle Hang door G-01."
    _hinges_for_hang_door(riverside)
    script(extracted(op("reserve_material", "Hang door G-01", ("material", "HINGE-EI30-saranaa", None),
                        ("quantity", "4", "4"))))  # fmt: skip
    r, d = ask(riverside, "demo.logistics", "Varaa 4 HINGE-EI30-saranaa tehtävälle Hang door G-01.", language="fi")
    assert r.status_code == 200, d
    (card,) = d["proposals"]
    assert (card["kind"], card["preview"]["quantity"]) == ("reserve_material", "4")
    for words in ("HINGE-EI30X", "HINGE-EI30-2"):  # another code, not an ending
        script(extracted(op("reserve_material", "Hang door G-01", ("material", words, None), ("quantity", "4", "4"))))
        r, d = ask(riverside, "demo.logistics", f"Varaa 4 {words} tehtävälle Hang door G-01.", language="fi")
        assert d["proposals"] == [], words


# --- gpt-oss development runs: an operation with nothing of the user's own while a draft waits ----------------------


def test_an_operation_naming_nothing_of_the_users_own_is_read_as_the_drafts_answer(riverside, ai_on):  # noqa: F811
    # gpt-oss, cp31-01: the title reply read as a new task on the selection, with the reply as a suggested title.
    sel = viewer(riverside, "Door G-02")
    script(extracted(op("create_task", "selected")))
    r, d = ask(riverside, "demo.manager", "Create a task for the selected door.", viewer=sel)
    assert (states(d), d["operations"][0]["missing"]) == (["needs_input"], ["title"])
    script(extracted(op("create_task", "selected", suggestions=[("title", "Install door closer")])))
    r, d = ask(riverside, "demo.manager", "Install the door closer.", conversation=d["conversation"], viewer=sel)
    assert r.status_code == 200, d
    (card,) = d["proposals"]
    assert (card["preview"]["title"], card["preview"]["element"]["name"]) == ("Install the door closer", "Door G-02")
    assert card["preview"]["provenance"]["title"] == "user"  # the user's words, not the suggestion


def test_a_workers_reason_read_as_a_new_task_is_the_comment(riverside, ai_on):  # noqa: F811
    # gpt-oss, cp31-09: the reason read as a task to create (which a worker may not do), with no field of its own.
    script(extracted(op("update_task", "Install window 1-01", ("status", "estetyksi", "blocked"))))
    r, d = ask(riverside, "demo.installer", "Merkitse tehtävä Install window 1-01 estetyksi.", language="fi")
    assert d["operations"][0]["missing"] == ["comment"]
    script(extracted(op("create_task", "", suggestions=[("title", "Ikkunan karmi on vaurioitunut kuljetuksessa")])))
    r, d = ask(riverside, "demo.installer", "Ikkunan karmi on vaurioitunut kuljetuksessa.",
               conversation=d["conversation"], language="fi")  # fmt: skip
    assert r.status_code == 200, d
    assert states(d) == ["prepared"]  # not "not_permitted" for a task nobody asked to create
    (card,) = d["proposals"]
    assert card["preview"]["comment"] == "Ikkunan karmi on vaurioitunut kuljetuksessa"


def test_a_yes_to_an_additional_task_given_without_the_field(riverside, ai_on):  # noqa: F811
    # gpt-oss, cp3-06: "Yes, add it as an additional task." extracted as the draft's operation with no values.
    sel = viewer(riverside, "Door G-01")  # has the open task "Hang door G-01"
    script(extracted(op("create_task", "selected", ("title", "Install door handle", "Install door handle"))))
    r, d = ask(riverside, "demo.manager", 'Create a task "Install door handle" for the selected door.', viewer=sel)
    assert d["operations"][0]["missing"] == ["additional_task"]
    script(extracted(op("create_task", "", draft=d["operations"][0]["draft"])))
    r, d = ask(riverside, "demo.manager", "Yes, add it as an additional task.", conversation=d["conversation"],
               viewer=sel)  # fmt: skip
    (card,) = d["proposals"]
    assert card["preview"]["title"] == "Install door handle"


def test_a_new_request_with_its_own_target_is_not_taken_as_the_answer(riverside, ai_on):  # noqa: F811
    sel = viewer(riverside, "Door G-02")
    script(extracted(op("create_task", "selected")))
    r, d = ask(riverside, "demo.manager", "Create a task for the selected door.", viewer=sel)
    conv = d["conversation"]
    script(extracted(op("create_task", "Window 1-01")))  # a target the user names: a new request
    r, d = ask(riverside, "demo.manager", "Create a task for Window 1-01.", conversation=conv, viewer=sel)
    assert d["proposals"] == [] and [o["missing"] for o in d["operations"]] == [["title"]]
    assert d["operations"][0]["target"] != "Door G-02"
    # One draft waiting for its title: a request that names nothing is offered as the reply, and is no title.
    script(extracted(op("create_task", "selected")))
    r, d = ask(riverside, "demo.manager", "Create a task for the selected door.", viewer=sel)
    script(extracted(op("create_task", "")))
    r, d = ask(riverside, "demo.manager", "Also create a task.", conversation=d["conversation"], viewer=sel)
    assert d["proposals"] == [] and [o["missing"] for o in d["operations"]] == [["title"]]


@pytest.mark.parametrize("words", ["kuusi saranaa", "6 saranaa", "6kpl saranoita", "two hinges"])
def test_the_quantity_in_the_material_words_does_not_hide_the_material(riverside, ai_on, words):  # noqa: F811
    # gpt-oss, cp31-14: "Varaa tehtävälle Hang door G-01 kuusi saranaa." with the material words "kuusi saranaa".
    _hinges_for_hang_door(riverside)
    q = f"Varaa tehtävälle Hang door G-01 {words}."
    qty = "6" if words[0] in "6k" else "2"
    script(extracted(op("reserve_material", "Hang door G-01", ("material", words, None), ("quantity", words, qty))))
    r, d = ask(riverside, "demo.logistics", q, language="fi" if "saran" in words else "en")
    assert r.status_code == 200, d
    (card,) = d["proposals"]
    assert (card["kind"], card["preview"]["quantity"]) == ("reserve_material", qty)

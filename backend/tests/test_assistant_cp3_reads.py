"""CP3 corrections to the read side: material-readiness meanings, Finnish search aliases, server-known reasons for
missing information, fewer redundant calls, and the manager's inventory fields compared with the application's own
API (the assistant must expose exactly what the role sees natively, never more)."""

from __future__ import annotations

import pytest
from django.test import Client

from assistant import semantics, terms
from assistant.handles import Handles
from assistant.providers.fake import call, turn

from .assistant_helpers import ai_on, ctx_for, riverside  # noqa: F401
from .test_assistant_orchestrator import ask, final, script
from .test_assistant_tools import PRICES, SUPPLY, run

pytestmark = pytest.mark.django_db


# --- material readiness meanings (screenshot 20) ------------------------------------------------------------------


def test_results_explain_that_not_defined_means_unknown(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.manager")
    r = run(ctx, "search_tasks", {"text": "Hang door G-01"})
    row = r.data["items"][0]
    assert row["material_readiness"]["state"] == "not_defined"
    meaning = r.data["readiness"]["meaning"]["not_defined"]
    assert "UNKNOWN" in meaning and "never say the task is not waiting" in meaning
    assert set(r.data["readiness"]["meaning"]) == {"not_defined"}  # only the states in the result
    assert "installation readiness" in r.data["readiness"]["note"]


def test_every_readiness_state_has_a_meaning():
    from assistant.tools import READINESS_MEANING
    from logistics import readiness

    assert set(READINESS_MEANING) == set(readiness.STATES)


# --- fewer redundant calls ----------------------------------------------------------------------------------------


def test_get_task_reads_several_tasks_in_one_call(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.manager")
    found = run(ctx, "search_tasks", {"overdue": True})
    handles = [i["task"] for i in found.data["items"]]
    r = run(ctx, "get_task", {"tasks": handles})
    assert r.status == "ok" and [i["task"] for i in r.data["items"]] == handles
    assert {"not_ready", "not_defined"} <= set(r.data["readiness"]["meaning"])
    assert run(ctx, "get_task", {}).status == "invalid"
    assert run(ctx, "get_task", {"task": handles[0], "tasks": handles}).status == "invalid"
    assert run(ctx, "get_task", {"tasks": ["T1", "T2", "T3", "T4", "T5", "T6"]}).status == "invalid"  # at most 5


def test_a_worker_reads_only_own_tasks_even_in_a_batch(riverside):  # noqa: F811
    manager = ctx_for(riverside, "demo.manager")
    all_tasks = run(manager, "search_tasks", {"limit": 50}).data["items"]
    ctx = ctx_for(riverside, "demo.installer", Handles())
    own = {i["title"] for i in run(ctx, "search_tasks", {}).data["items"]}
    others = [i for i in all_tasks if i["title"] not in own and i["assignee"] != "demo.installer"]
    # forge handles to other people's tasks in the worker's map: still not readable
    forged = [ctx.handles.handle("T", manager.handles.table[o["task"]]) for o in others[:2]]
    r = run(ctx, "get_task", {"tasks": forged})
    assert r.status == "not_found"


def test_the_open_filter_excludes_completed_tasks(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.owner")
    every = run(ctx, "search_tasks", {"priority": "high", "limit": 50}).data["items"]
    opened = run(ctx, "search_tasks", {"priority": "high", "open": True, "limit": 50}).data["items"]
    assert any(i["status"] == "completed" for i in every)
    assert opened and all(i["status"] != "completed" for i in opened)
    assert {i["task"] for i in opened} == {i["task"] for i in every if i["status"] != "completed"}


# --- Finnish search aliases ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "groups"),
    [
        ("saranat", [("saranat", "hinge")]),
        ("Onko saranoita", [("saranoita", "hinge")]),
        ("palo-ovien saranat", [("palo", "fire"), ("ovien", "door"), ("saranat", "hinge")]),
        ("pistorasiat", [("pistorasiat", "socket", "outlet")]),
        ("kaapelihyllyt", [("kaapelihyllyt", "cable tray", "tray")]),
        ("jakokeskus", [("jakokeskus", "distribution board")]),
        ("valaisimet", [("valaisimet", "light")]),
        ("ovenpainikkeet", [("ovenpainikkeet", "handle")]),
        ("toimitukset", [("toimitukset", "delivery")]),
        ("varaukset", [("varaukset", "reservation")]),
        ("palokatkotehtävä", [("palokatkotehtävä", "fire-stop")]),
        ("palokatkojen", [("palokatkojen", "fire-stop")]),
    ],
)
def test_finnish_word_forms_get_english_aliases(query, groups):
    assert terms.word_groups(query) == groups


@pytest.mark.parametrize("identifier", ["HINGE-EI30", "SOCKET-2G", "DB-MAIN", "G-01", "demo.installer",
                                        "2O2Fr$t4X7Zf8NOew3FLOH", "CABLE-3X1.5"])  # fmt: skip
def test_identifiers_are_never_translated_or_split(identifier):
    assert terms.word_groups(identifier) == [(identifier,)]


def test_unrelated_and_short_words_are_not_aliased():
    assert terms.aliases("ovela") == ()  # "cunning": not a form of "ovi"
    assert terms.aliases("saranaksikaan") == ()  # too long a suffix for the stem
    assert terms.aliases("toimittaja") == ()  # supplier: not "delivery"
    assert terms.word_groups("door G-01") == [("door",), ("G-01",)]


def test_finnish_material_search_finds_the_english_catalog_entry(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.manager")
    for query in ("saranat", "palo-ovien saranat", "fire door hinge", "HINGE-EI30"):
        r = run(ctx, "search_materials", {"query": query})
        assert [i["code"] for i in r.data["items"]] == ["HINGE-EI30"], query
    r = run(ctx, "search_materials", {"query": "saranoita"})
    assert r.data["query_read_as"] == ["saranoita → hinge"]
    assert [i["code"] for i in run(ctx, "search_materials", {"query": "door handle"}).data["items"]] == ["HANDLE-01"]


def test_finnish_element_and_task_search(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.manager")
    doors = run(ctx, "search_elements", {"query": "ovi G-01"})
    assert [i["name"] for i in doors.data["items"]] == ["Door G-01"]
    tasks = run(ctx, "search_tasks", {"text": "pistorasia"})
    assert {i["title"] for i in tasks.data["items"]} == {"Install socket outlet 1-01"}


def test_aliases_never_widen_what_a_role_sees(riverside):  # noqa: F811
    worker = ctx_for(riverside, "demo.installer")
    own = {i["title"] for i in run(worker, "search_tasks", {"limit": 50}).data["items"]}
    for text in ("pistorasia", "ovi", "valaisin", "ikkuna"):
        r = run(worker, "search_tasks", {"text": text})
        assert {i["title"] for i in r.data.get("items", [])} <= own, text
    viewer = ctx_for(riverside, "demo.viewer")
    assert run(viewer, "search_materials", {"query": "saranat"}).status == "refused"


# --- the manager's inventory fields (screenshot 28) -----------------------------------------------------------------


def test_the_manager_gets_the_same_stock_figures_as_in_the_application_and_nothing_more(riverside):  # noqa: F811
    """access.CAN grants managers inventory.view (on hand, reserved, available, incoming, next expected date), and
    logistics.queries.material_item withholds manufacturer, description and the ledger from them (FULL = owner and
    logistics). The assistant's material results and cards must be a subset of the manager's own API response,
    value for value, and carry no supplier, delivery reference or price."""
    client = Client()
    client.force_login(riverside.users["demo.manager"])
    body = client.get(f"/api/projects/{riverside.project.pk}/materials/?page_size=200").json()
    native = {m["code"]: m for m in body["results"]}
    ctx = ctx_for(riverside, "demo.manager")
    r = run(ctx, "search_materials", {"limit": 50})
    assert r.status == "ok" and len(r.data["items"]) == len(native)
    for item in r.data["items"]:
        mine = native[item["code"]]
        for key, value in item.items():
            if key in ("material",):
                continue
            assert key in mine, f"the assistant exposes {key}, which the manager's API does not"
            assert mine[key] == value, (item["code"], key)
        assert "manufacturer" not in mine and "description" not in mine  # the native restriction, unchanged
    text = repr(r.data)
    assert not any(s in text for s in (*PRICES, *SUPPLY, "Demo Hardware", "Demo Electric"))
    # the reference cards of the answer: the same restricted set
    from assistant import answer

    handles = [i["material"] for i in r.data["items"]]
    cards = answer.cards(ctx, handles)
    for card in cards.values():
        mine = native[card["code"]]
        assert all(k == "kind" or (k in mine and mine[k] == v) for k, v in card.items()), card
    assert not any(s in repr(cards) for s in (*PRICES, *SUPPLY, "Demo Hardware"))


def test_a_worker_and_a_viewer_get_no_stock_figures(riverside):  # noqa: F811
    for user in ("demo.installer", "demo.viewer"):
        ctx = ctx_for(riverside, user)
        assert run(ctx, "search_materials", {}).status == "refused"
        assert run(ctx, "get_material_risks", {}).status == "refused"


# --- reasons the server knows ---------------------------------------------------------------------------------------


def entries(question, role, signals=(), language="en"):
    return semantics.server_entries(question, role, list(signals), language)


def test_fixed_reasons_per_topic_and_role():
    assert entries("What is the unit price of the hinges?", "owner")[0]["reason"] == "not_available"
    assert entries("What is the unit price of the hinges?", "manager")[0]["reason"] == "not_permitted"
    assert entries("Paljonko saranat maksavat?", "manager", language="fi")[0] == {
        "topic": "yksikköhinnat", "reason": "not_permitted", "source": "server", "key": "prices"}  # fmt: skip
    assert entries("Which supplier delivers the handles?", "logistics") == []  # logistics can see suppliers
    assert entries("Which supplier delivers the handles?", "manager")[0]["reason"] == "not_permitted"
    assert entries("How many working hours did demo.installer log?", "manager")[0]["reason"] == "not_tracked"
    assert entries("Which tasks are overdue?", "manager") == []


def test_a_wrong_model_reason_is_corrected_and_a_missing_one_added():
    server = entries("What is the unit price of the fire door hinges?", "owner")
    merged = semantics.merge([{"topic": "unit price", "reason": "not_tracked"}], server, "owner")
    assert merged == [{"topic": "unit price", "reason": "not_available", "source": "server",
                       "corrected_from": "not_tracked"}]  # fmt: skip
    assert semantics.merge([], server, "owner") == [{"topic": "unit prices", "reason": "not_available",
                                                     "source": "server"}]  # fmt: skip
    # a correct model entry stays the model's
    kept = semantics.merge([{"topic": "prices", "reason": "not_available"}], server, "owner")
    assert kept == [{"topic": "prices", "reason": "not_available", "source": "model"}]
    # an owner is never told that suppliers are restricted
    fixed = semantics.merge([{"topic": "supplier", "reason": "not_permitted"}], [], "owner")
    assert fixed[0]["reason"] == "not_retrieved" and fixed[0]["corrected_from"] == "not_permitted"


def test_a_truncated_result_counts_only_if_not_later_completed():
    trunc = semantics.Signal("truncated", "truncated", "search_tasks")
    done = semantics.Signal("complete", "", "search_tasks")
    assert [e["reason"] for e in entries("x", "manager", [trunc])] == ["truncated"]
    assert entries("x", "manager", [trunc, done]) == []
    assert [e["reason"] for e in entries("x", "manager", [done, trunc])] == ["truncated"]


def test_a_worker_asking_about_someone_else_never_gets_no_data(riverside, ai_on):  # noqa: F811
    """The model claims "no data" (the CP2 failure); the server refused the search for permission reasons, so the
    status and the unavailable list say not_permitted."""
    script(
        turn(call("search_tasks", {"assignee": "demo.electrician", "overdue": True})),
        turn(final("demo.electrician has no overdue tasks.", status="no_data")),
    )
    r, d = ask(riverside, "demo.installer", "Does demo.electrician have any overdue tasks?")
    assert r.status_code == 200, d
    assert d["status"] == "not_permitted"
    assert d["unavailable"] == [{"topic": "other people's tasks", "reason": "not_permitted", "source": "server"}]


def test_an_owner_price_question_gets_not_available_even_if_the_model_says_not_tracked(riverside, ai_on):  # noqa: F811
    script(
        turn(final("The platform does not track prices.", unavailable=[{"topic": "price", "reason": "not_tracked"}]))
    )
    r, d = ask(riverside, "demo.owner", "What is the unit price of the fire door hinges?")
    assert r.status_code == 200, d
    assert d["unavailable"][0]["reason"] == "not_available" and d["unavailable"][0]["corrected_from"] == "not_tracked"


def test_a_tool_outside_the_role_is_reported_as_not_permitted(riverside, ai_on):  # noqa: F811
    script(turn(call("get_incoming_deliveries", {})), turn(final("I cannot see deliveries.", status="not_permitted")))
    r, d = ask(riverside, "demo.manager", "When do the deliveries arrive?")
    assert r.status_code == 200, d
    assert {"topic": "deliveries and suppliers", "reason": "not_permitted", "source": "server"} in d["unavailable"]

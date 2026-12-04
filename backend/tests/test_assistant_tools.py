"""The assistant's read tools on the Riverside Clinic demo, per role: what each role can call, what it gets back,
and that results are bounded, honest about truncation, and free of commercial data."""

from __future__ import annotations

import json

import pytest

from assistant import answer, tools
from assistant.handles import Handles
from projects.models import ProjectMembership
from tasks.models import Task

from .assistant_helpers import ctx_for, riverside  # noqa: F401

pytestmark = pytest.mark.django_db
Role = ProjectMembership.Role

OVERDUE = {"Hang door G-01", "Install socket outlet 1-01"}
# Commercial data: supplier names, delivery references, prices. No assistant tool returns any of it, for any role.
COMMERCIAL = ("Demo Supplier", "DEL-A-", "DEL-B-", "supplier", "price", "cost", "unit_price", "€", "EUR")


def run(ctx, name, args=None):
    result, _ = tools.execute(ctx, name, args or {})
    return result


def titles(result) -> set[str]:
    return {i["title"] for i in result.data["items"]}


def test_role_registries(riverside):  # noqa: F811
    expect = {
        "demo.owner": ["search_elements", "search_tasks", "get_task", "get_project_summary"],
        "demo.manager": ["search_elements", "search_tasks", "get_task", "get_project_summary"],
        "demo.electrician": ["search_elements", "search_tasks", "get_task", "get_project_summary"],
        "demo.logistics": ["search_elements", "get_task", "get_project_summary"],
        "demo.viewer": ["search_elements", "get_project_summary"],
    }
    for user, names in expect.items():
        ctx = ctx_for(riverside, user)
        assert tools.registry(ctx.role) == names
        assert [s["function"]["name"] for s in tools.specs(ctx, answer.SCHEMA)] == [*names, "final_answer"]
        assert all(s["function"]["strict"] for s in tools.specs(ctx, answer.SCHEMA))


def test_only_managers_and_owners_can_filter_by_assignee(riverside):  # noqa: F811
    props = lambda u: tools.TOOLS["search_tasks"].schema(ctx_for(riverside, u))["properties"]  # noqa: E731
    assert "assignee" in props("demo.manager") and "assignee" in props("demo.owner")
    assert "assignee" not in props("demo.electrician")
    r = run(ctx_for(riverside, "demo.electrician"), "search_tasks", {"assignee": "demo.installer"})
    assert r.status == "invalid" and any("$.assignee" in e for e in r.data["errors"])


def test_overdue_tasks_for_a_manager(riverside):  # noqa: F811
    r = run(ctx_for(riverside, "demo.manager"), "search_tasks", {"overdue": True})
    assert r.status == "ok" and r.data["total"] == 2 and titles(r) == OVERDUE
    assert all(i["overdue"] for i in r.data["items"])
    assert r.data["scope"] == "all tasks of the project"


def test_a_worker_sees_only_their_own_tasks(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.electrician")
    r = run(ctx, "search_tasks", {"overdue": True})
    assert titles(r) == {"Install socket outlet 1-01"}
    everything = run(ctx, "search_tasks", {"limit": 50})
    mine = Task.objects.filter(project=riverside.project, assignee=ctx.user).count()
    assert everything.data["total"] == mine
    assert {i["assignee"] for i in everything.data["items"]} == {"demo.electrician"}
    assert everything.data["scope"] == "your own assigned tasks"


def test_a_worker_cannot_read_another_workers_task_even_with_a_forged_handle(riverside):  # noqa: F811
    door = Task.objects.get(project=riverside.project, title="Hang door G-01")  # the installer's task
    forged = Handles({"T1": str(door.pk)}, {"T": 1})  # as if the model or a token smuggled the id in
    ctx = ctx_for(riverside, "demo.electrician", forged)
    r = run(ctx, "get_task", {"task": "T1"})
    assert r.status == "not_found" and "Hang door" not in json.dumps(r.payload())
    r = run(ctx, "search_tasks", {"tasks": ["T1"]})
    assert r.status == "empty" and r.data["total"] == 0
    assert answer.authorized_ids(ctx, forged.table) == set()


def test_unknown_and_malformed_handles(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.manager")
    assert run(ctx, "get_task", {"task": "T42"}).status == "not_found"
    assert run(ctx, "get_task", {"task": "42"}).status == "invalid"
    assert run(ctx, "get_task", {"task": "E1"}).status == "invalid"
    assert run(ctx, "search_tasks", {"elements": ["E9"]}).status == "invalid"


def test_material_readiness_through_get_task(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.manager")
    found = run(ctx, "search_tasks", {"text": "socket outlet 1-01"})
    handle = found.data["items"][0]["task"]
    r = run(ctx, "get_task", {"task": handle})
    assert r.status == "ok"
    assert r.data["material_readiness"] == {"state": "not_ready", "missing_requirements": 2, "at_risk": True}
    assert r.data["status"] == "blocked" and r.data["instructions"].startswith("Double socket")
    assert "installation readiness" in r.data["note_readiness"]
    assert {q["material_code"] for q in r.data["requirements"]} >= {"SOCKET-2G"}


def test_logistics_gets_the_task_brief_without_instructions_or_history(riverside):  # noqa: F811
    manager = ctx_for(riverside, "demo.manager")
    handle = run(manager, "search_tasks", {"text": "socket outlet 1-01"}).data["items"][0]["task"]
    ctx = ctx_for(riverside, "demo.logistics", Handles(manager.handles.table, manager.handles.counters))
    r = run(ctx, "get_task", {"task": handle})
    assert r.status == "ok" and "instructions" not in r.data and "history" not in r.data
    assert r.data["material_readiness"]["state"] == "not_ready"
    assert run(ctx, "search_tasks", {"overdue": True}).status == "refused"


def test_a_viewer_sees_models_and_elements_only(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.viewer")
    s = run(ctx, "get_project_summary")
    assert s.status == "ok" and s.data["models"] and "tasks" not in s.data and "my_tasks" not in s.data
    assert run(ctx, "search_tasks", {"overdue": True}).status == "refused"
    assert run(ctx, "get_task", {"task": "T1"}).status == "refused"
    doors = run(ctx, "search_elements", {"ifc_class": "IFCDOOR"})
    assert doors.status == "ok" and doors.data["total"] == 4


def test_element_search_by_class_storey_and_name(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.manager")
    windows = run(ctx, "search_elements", {"ifc_class": "IFCWINDOW", "storey": "Ground Floor"})
    assert windows.data["total"] == 4 and {i["name"] for i in windows.data["items"]} == {
        "Window G-01", "Window G-02", "Window G-03", "Window G-04"}  # fmt: skip
    assert run(ctx, "search_elements", {"query": "Ceiling light"}).data["total"] == 8
    assert run(ctx, "search_elements", {"query": "Elevator"}).status == "empty"
    assert run(ctx, "search_elements", {"ifc_class": "IFCDOORS"}).status == "invalid"  # not in the project's enum


def test_truncation_is_explicit_and_totals_are_accurate(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.manager")
    r = run(ctx, "search_elements", {"ifc_class": "IFCWALL", "limit": 3})
    assert r.status == "truncated" and r.data["total"] == 12 and r.data["returned"] == 3
    assert "Only 3 of 12" in r.data["note"]
    page4 = run(ctx, "search_elements", {"ifc_class": "IFCWALL", "limit": 3, "page": 4})
    assert page4.status == "ok" and page4.data["returned"] == 3  # the last page completes the list


def test_every_result_fits_the_size_cap(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.owner")
    for name, args in [("search_elements", {"limit": 50}), ("search_tasks", {"limit": 50}),
                       ("get_project_summary", {})]:  # fmt: skip
        r = run(ctx, name, args)
        assert len(json.dumps(r.payload(), ensure_ascii=False).encode()) <= tools.MAX_RESULT_BYTES + 200


@pytest.mark.parametrize("user", ["demo.owner", "demo.manager", "demo.electrician", "demo.logistics", "demo.viewer"])
def test_no_tool_returns_commercial_data(riverside, user):  # noqa: F811
    ctx = ctx_for(riverside, user)
    calls = [("get_project_summary", {}), ("search_elements", {"limit": 50})]
    if "search_tasks" in tools.registry(ctx.role):
        calls.append(("search_tasks", {"limit": 50}))
    seen = []
    for name, args in calls:
        seen.append(run(ctx, name, args).payload())
    if "get_task" in tools.registry(ctx.role):
        ids = Task.objects.filter(project=riverside.project).values_list("pk", flat=True)
        for pk in ids:
            h = ctx.handles.handle("T", pk)
            seen.append(run(ctx, "get_task", {"task": h}).payload())
    text = json.dumps(seen, ensure_ascii=False)
    for word in COMMERCIAL:
        assert word not in text, (user, word)


def test_tools_take_no_identity_arguments(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.electrician")
    for forged in ({"user": "demo.manager"}, {"role": "owner"}, {"project": "x"}, {"sql": "select 1"}):
        assert run(ctx, "search_tasks", forged).status == "invalid"


def test_the_model_gets_relaxed_schemas_and_the_server_enforces_the_full_ones(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.manager")
    text = json.dumps(tools.specs(ctx, answer.SCHEMA))
    for slow in ('"maxLength"', '"pattern"', '"maxItems"', '"uniqueItems"', '"format"'):
        assert slow not in text
    assert '"enum"' in text and '"required"' in text and '"additionalProperties": false' in text
    assert run(ctx, "get_task", {"task": "T" + "1" * 10}).status == "invalid"  # the pattern still applies
    assert run(ctx, "search_tasks", {"status": ["blocked", "blocked"]}).status == "invalid"  # uniqueItems
    assert run(ctx, "search_tasks", {"deadline_before": "tomorrow"}).status == "invalid"  # format date

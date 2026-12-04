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
# Prices and delivery values: no assistant tool returns them, for any role (the demo's unit prices included).
PRICES = ("unit_price", "currency", "€", "EUR", "14.50", "32.00", "6.80", "48.00")
# Suppliers and delivery references: owners and logistics only (get_incoming_deliveries), as in the interface.
SUPPLY = ("Demo Supplier", "DEL-A-", "DEL-B-")
FULL_TOOLS = ["search_elements", "get_element", "search_tasks", "get_task", "get_project_summary", "search_materials",
              "get_material_risks", "get_incoming_deliveries", "list_assignable_workers"]  # fmt: skip


def run(ctx, name, args=None):
    result, _ = tools.execute(ctx, name, args or {})
    return result


def titles(result) -> set[str]:
    return {i["title"] for i in result.data["items"]}


def test_role_registries(riverside):  # noqa: F811
    """The approved tool matrix (ADR-005, CP2)."""
    expect = {
        "demo.owner": FULL_TOOLS,
        "demo.manager": [t for t in FULL_TOOLS if t != "get_incoming_deliveries"],
        "demo.electrician": ["search_elements", "get_element", "search_tasks", "get_task", "get_project_summary"],
        "demo.logistics": ["search_elements", "get_element", "get_task", "get_project_summary", "search_materials",
                           "get_material_risks", "get_incoming_deliveries"],
        "demo.viewer": ["search_elements", "get_element", "get_project_summary"],
    }  # fmt: skip
    for user, names in expect.items():
        ctx = ctx_for(riverside, user)
        assert tools.registry(ctx.role) == names
        assert [s["function"]["name"] for s in tools.specs(ctx, answer.SCHEMA)] == [*names, "final_answer"]
        assert all(s["function"]["strict"] for s in tools.specs(ctx, answer.SCHEMA))
        for other in set(FULL_TOOLS) - set(names):  # never executed, whatever the arguments
            assert run(ctx, other, {}).status == "refused"


def test_only_managers_and_owners_can_filter_by_any_assignee(riverside):  # noqa: F811
    props = lambda u: tools.TOOLS["search_tasks"].schema(ctx_for(riverside, u))["properties"]  # noqa: E731
    assert "enum" in props("demo.manager")["assignee"] and "enum" in props("demo.owner")["assignee"]
    # CP2: a worker may name a person, and is told that other people's tasks are not visible to the role.
    r = run(ctx_for(riverside, "demo.electrician"), "search_tasks", {"assignee": "demo.installer"})
    assert r.status == "refused" and r.data["reason"] == "not_permitted"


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
    assert everything.data["scope"].startswith("your own assigned tasks only")


def test_a_worker_asking_for_another_persons_tasks_is_told_it_is_not_permitted(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.electrician")
    other = run(ctx, "search_tasks", {"assignee": "demo.installer", "overdue": True})
    assert other.status == "refused" and other.data["reason"] == "not_permitted" and "items" not in other.data
    nobody = run(ctx, "search_tasks", {"assignee": "no.such.user"})  # the same answer: nothing about who exists
    assert nobody.status == "refused" and nobody.data == other.data
    own = run(ctx, "search_tasks", {"assignee": "demo.electrician", "overdue": True})
    assert titles(own) == {"Install socket outlet 1-01"}
    schema = tools.search_tasks_schema(ctx)["properties"]["assignee"]
    assert "enum" not in schema  # a worker's schema does not list the members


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
    assert "installation readiness" in r.data["readiness"]["note"]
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


REPRESENTATIVE = [  # every tool with argument sets that reach every field it can return
    ("get_project_summary", {}), ("search_elements", {"limit": 50}), ("search_tasks", {"limit": 50}),
    ("search_materials", {"limit": 50}), ("search_materials", {"shortage_only": True}),
    ("get_material_risks", {"limit": 50}), ("get_material_risks", {"material_code": "SOCKET-2G"}),
    ("get_incoming_deliveries", {"limit": 50}), ("get_incoming_deliveries", {"overdue_only": True}),
    ("list_assignable_workers", {}),
]  # fmt: skip


@pytest.mark.parametrize("user", ["demo.owner", "demo.manager", "demo.electrician", "demo.logistics", "demo.viewer"])
def test_commercial_data_value_scan(riverside, user):  # noqa: F811
    """Every tool x role x representative argument set, every task and element detail, and the reference cards
    built from all of it: prices never appear; suppliers and delivery references only for owners and logistics."""
    from bim.models import BimObject

    ctx = ctx_for(riverside, user)
    seen = [run(ctx, name, args).payload() for name, args in REPRESENTATIVE]
    for pk in Task.objects.filter(project=riverside.project).values_list("pk", flat=True):
        seen.append(run(ctx, "get_task", {"task": ctx.handles.handle("T", pk)}).payload())
    for pk in BimObject.objects.filter(model__project=riverside.project).values_list("pk", flat=True)[:80]:
        seen.append(run(ctx, "get_element", {"element": ctx.handles.handle("E", pk)}).payload())
    seen.append(answer.cards(ctx, list(answer.authorized_ids(ctx, ctx.handles.table))))
    text = json.dumps(seen, ensure_ascii=False)
    for word in PRICES:
        assert word not in text, (user, word)
    for word in SUPPLY:
        assert (word in text) == (ctx.role in (Role.OWNER, Role.LOGISTICS)), (user, word)


def test_delivery_and_material_references_are_reauthorized_per_role(riverside):  # noqa: F811
    """A D or M handle smuggled into another role's conversation is not visible and gets no card."""
    owner = ctx_for(riverside, "demo.owner")
    line = run(owner, "get_incoming_deliveries", {}).data["items"][0]
    material = run(owner, "search_materials", {"query": "SOCKET"}).data["items"][0]
    table = {"D1": owner.handles.table[line["delivery_line"]], "M1": owner.handles.table[material["material"]]}
    for user, visible in (("demo.manager", {"M1"}), ("demo.logistics", {"D1", "M1"}), ("demo.electrician", set()),
                          ("demo.viewer", set())):  # fmt: skip
        ctx = ctx_for(riverside, user, Handles(table, {"D": 1, "M": 1}))
        assert answer.authorized_ids(ctx, table) == visible, user
        assert set(answer.cards(ctx, ["D1", "M1"])) == visible, user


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


# --- the CP2 tools ---------------------------------------------------------------------------------------------


def _element(riverside, name):  # noqa: F811
    from bim.models import BimObject

    return BimObject.objects.get(model__project=riverside.project, snapshots__name=name,
                                 snapshots__version=riverside.project.ifc_models.get().current_version)  # fmt: skip


def test_get_element_details_and_role_scoped_tasks(riverside):  # noqa: F811
    board = _element(riverside, "Main distribution board")  # two electrician tasks
    door = _element(riverside, "Door G-01")  # one installer task
    manager = ctx_for(riverside, "demo.manager")
    r = run(manager, "get_element", {"element": board.global_id})
    assert r.status == "ok" and r.data["identity"] == "verified" and r.data["in_current_version"]
    assert r.data["ifc_class"] == board.ifc_class and r.data["name"] == "Main distribution board"
    assert len(r.data["properties"]) <= tools.MAX_PROPERTIES and r.data["properties_total"] >= len(r.data["properties"])
    assert {t["title"] for t in r.data["tasks"]} == {"Install main distribution board", "Commission and test circuits"}
    assert r.data["tasks_total"] == 2 and r.data["tasks_scope"] == "all tasks of the project"
    by_handle = run(manager, "get_element", {"element": r.data["element"]})
    assert by_handle.data["global_id"] == board.global_id

    electrician = ctx_for(riverside, "demo.electrician")
    r = run(electrician, "get_element", {"element": door.global_id})
    assert r.data["tasks"] == [] and r.data["tasks_total"] == 0 and "own" in r.data["tasks_scope"]
    assert "Hang door" not in json.dumps(r.payload())
    for user in ("demo.logistics", "demo.viewer"):
        r = run(ctx_for(riverside, user), "get_element", {"element": door.global_id})
        assert r.status == "ok" and r.data["tasks"] is None and "not_permitted" in r.data["tasks_note"]
        assert "Hang door" not in json.dumps(r.payload())


def test_get_element_refuses_unknown_and_foreign_elements(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.manager")
    assert run(ctx, "get_element", {"element": "E9"}).status == "not_found"
    assert run(ctx, "get_element", {"element": "0" * 22}).status == "not_found"
    assert run(ctx, "get_element", {"element": "x' OR 1=1"}).status in ("not_found", "invalid")
    assert run(ctx, "get_element", {}).status == "invalid"


def test_search_materials_stock_figures_without_commercial_fields(riverside):  # noqa: F811
    r = run(ctx_for(riverside, "demo.manager"), "search_materials", {"query": "SOCKET"})
    assert r.status == "ok" and r.data["total"] == 1
    item = r.data["items"][0]
    assert item["code"] == "SOCKET-2G" and item["material"].startswith("M")
    assert set(item) == {"material", "code", "name", "unit", "category", *tools.STOCK_FIELDS}
    assert item["incoming"] == "10" and item["overdue_incoming"] == "10" and item["available"] == "0"
    short = run(ctx_for(riverside, "demo.logistics"), "search_materials", {"shortage_only": True})
    assert "SOCKET-2G" in {i["code"] for i in short.data["items"]}
    assert all(i["shortage"] != "0" for i in short.data["items"])


def test_material_risks_and_shortages(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.manager")
    r = run(ctx, "get_material_risks", {"material_code": "SOCKET-2G"})
    assert r.status == "ok" and [i["title"] for i in r.data["items"]] == ["Install socket outlet 1-01"]
    reqs = {q["code"]: q for q in r.data["items"][0]["requirements"]}
    assert reqs["SOCKET-2G"]["missing"] == "1" and reqs["BACKBOX-01"]["missing"] == "2"
    assert reqs["SOCKET-2G"]["availability_estimate"]["source"] == "overdue"
    missing = run(ctx, "get_material_risks", {"missing_only": True, "limit": 50})
    assert "Install window 1-01" not in titles(missing)  # fully reserved
    assert "Install socket outlet 1-01" in titles(missing)
    assert run(ctx, "get_material_risks", {"material_code": "NOPE-1"}).status == "empty"
    pending = run(ctx_for(riverside, "demo.logistics"), "get_material_risks", {"review_status": ["pending_review"]})
    assert titles(pending) == {"Commission and test circuits"}


def test_incoming_deliveries_for_logistics(riverside):  # noqa: F811
    ctx = ctx_for(riverside, "demo.logistics")
    r = run(ctx, "get_incoming_deliveries", {"limit": 50})
    assert r.status == "ok"
    refs = {(i["reference"], i["code"]) for i in r.data["items"]}
    assert ("DEL-B-2001", "SOCKET-2G") in refs and ("DEL-A-1002", "HANDLE-01") in refs
    hinges = next(i for i in r.data["items"] if i["code"] == "HINGE-EI30")
    assert (hinges["ordered"], hinges["received"], hinges["remaining"], hinges["status"]) == (
        "30", "20", "10", "partially_received")  # fmt: skip
    late = run(ctx, "get_incoming_deliveries", {"overdue_only": True, "limit": 50})
    assert all(i["overdue"] for i in late.data["items"]) and {i["code"] for i in late.data["items"]} >= {"SOCKET-2G"}
    assert "HANDLE-01" not in {i["code"] for i in late.data["items"]}
    only = run(ctx, "get_incoming_deliveries", {"material_code": "light-cl1"})
    assert [i["reference"] for i in only.data["items"]] == ["DEL-B-2002"]


def test_assignable_workers(riverside):  # noqa: F811
    r = run(ctx_for(riverside, "demo.manager"), "list_assignable_workers")
    assert [i["username"] for i in r.data["items"]] == ["demo.electrician", "demo.installer"]
    assert all(i["open_tasks"] > 0 for i in r.data["items"])

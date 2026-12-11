"""The assistant for the service roles (v0.6.0 CP1, ADR-006): the IFC data every member may read, and nothing else.
There are no service tools yet. Everything runs with the scripted provider, playing a model that tries too much."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from assistant import context, extraction, providers, tools
from assistant.models import AiProposal
from assistant.providers.fake import ScriptedProvider, call, turn
from projects import members
from projects.models import ProjectMembership
from tasks.models import Task

from .assistant_helpers import ai_on, ctx_for, riverside  # noqa: F401
from .test_assistant_orchestrator import _fresh_sessions, _sessions, ask, final, script  # noqa: F401
from .test_assistant_proposals import extracted, op, snapshot_business

pytestmark = pytest.mark.django_db
ROLES = {"svc.manager": "facility_manager", "svc.tech": "technician"}
IFC_TOOLS = ["search_elements", "get_element", "get_project_summary"]


@pytest.fixture
def world(riverside, ai_on):  # noqa: F811
    for name, role in ROLES.items():
        riverside.users[name] = get_user_model().objects.create_user(name, password="x" * 20)
        ProjectMembership.objects.create(project=riverside.project, user=riverside.users[name], role=role)
    yield riverside
    for name in ROLES:
        riverside.users.pop(name)


def status(world, who):
    from django.test import Client

    c = Client()
    c.force_login(world.users[who])
    return c.get(f"/api/projects/{world.project.pk}/assistant/").json()


@pytest.mark.parametrize("who", ROLES)
def test_the_registry_and_the_context_hold_ifc_tools_only(world, who):
    role = ROLES[who]
    assert tools.registry(role) == tools.registry(role, operations=True) == IFC_TOOLS == tools.registry("viewer")
    body = status(world, who)
    assert body["enabled"] and body["tools"] == IFC_TOOLS and body["proposal_tools"] == []
    ctx = ctx_for(world, who)
    sent = context.system_message(ctx, "en", IFC_TOOLS)["content"]
    server = json.loads(sent.split("Server context (trusted):\n")[1])
    assert server["you_can_see"] == "the BIM models and their elements"
    assert "work orders" in server["not_available_to_the_assistant_yet"]
    assert all(k not in server for k in ("you_can_propose",))


def test_every_role_has_a_decision_in_every_assistant_role_map():
    for role in ProjectMembership.Role.values:
        assert role in tools.ROLE_TOOLS and role in tools.PROPOSAL_TOOLS, role
        assert role in context.ROLE_SCOPE and role in context.PROPOSE_SCOPE, role


@pytest.mark.parametrize("who", ROLES)
def test_no_business_data_reaches_the_model_or_the_user(world, who):
    """The "model" calls every tool of the platform. Titles, people, materials, suppliers and totals stay out."""
    secrets = [*Task.objects.filter(project=world.project).values_list("title", flat=True),
               *(u for u in world.users if u.startswith("demo.")), "Demo Supplier", "DEL-A-", "HINGE-EI30"]  # fmt: skip
    attempts = [
        call("search_tasks", {}), call("get_task", {"task": "T1"}), call("search_materials", {}),
        call("get_material_risks", {}), call("get_incoming_deliveries", {}), call("list_assignable_workers", {}),
        call("propose_create_task", {"element": "E1", "title": "x"}),
        call("propose_update_task", {"task": "T1", "status": "completed"}),
        call("propose_reservation", {"task": "T1", "material": "M1", "quantity": "1"}),
    ]  # fmt: skip
    p = script(
        *(turn(a) for a in attempts[:3]),
        turn(call("search_elements", {"query": "Door G-01"}), call("get_project_summary", {})),
        turn(call("get_element", {"element": "E1"})),
        turn(final("Door G-01 is a door.", ["E1"])),
    )
    r, d = ask(world, who, "What is Door G-01, and what work is planned on it?")
    assert r.status_code == 200, d
    # the constant prompt has an example sentence that names a demo task; everything after it is data
    sent = [m["content"].replace(context.PROMPT, "") for r in p.requests for m in r["messages"] if m.get("content")]
    everything = "\n".join([json.dumps(d), *sent, json.dumps([r["tools"] for r in p.requests])])
    for secret in secrets:
        assert secret not in everything, secret
    ctx = ctx_for(world, who)
    for a in attempts:
        result, _ = tools.execute(ctx, a.name, json.loads(a.arguments) if isinstance(a.arguments, str) else a.arguments)
        assert result.status == "refused", a.name
    assert not AiProposal.objects.filter(user=world.users[who]).exists()


@pytest.mark.parametrize("who", ROLES)
def test_an_elements_tasks_are_withheld_and_the_summary_has_no_counts(world, who):
    ctx = ctx_for(world, who)
    found, _ = tools.execute(ctx, "search_elements", {"query": "Door G-01"})
    handle = next(iter(ctx.handles.table))
    element, _ = tools.execute(ctx, "get_element", {"element": handle})
    assert found.status == "ok" and element.data["tasks"] is None and "tasks_total" not in element.data
    summary, _ = tools.execute(ctx, "get_project_summary", {})
    assert not {"tasks", "my_tasks", "logistics", "material_readiness_of_open_tasks", "readiness"} & set(summary.data)
    assert "Service page" in summary.data["note"]


@pytest.mark.parametrize("who", ROLES)
def test_asking_for_a_change_is_refused_and_prepares_nothing(world, who):
    before = snapshot_business()
    script(extracted(op("update_task", "Hang door G-01", ("status", "completed", "completed"))))
    r, d = ask(world, who, 'Mark the task "Hang door G-01" as completed')
    assert r.status_code == 200, d
    assert not AiProposal.objects.filter(user=world.users[who]).exists()
    assert [o["state"] for o in d["operations"]] == ["not_permitted"] and snapshot_business() == before
    assert "demo.installer" not in json.dumps(d) and "demo.electrician" not in json.dumps(d)
    assert "nothing" in json.dumps(extraction.messages(ctx_for(world, who), "x", [], [], None))


def test_a_manager_who_becomes_a_facility_manager_loses_refs_and_proposals(world):
    """Signed conversations and pending proposals belong to the role they were made in."""
    manager = world.users["demo.manager"]
    owner = world.users["demo.owner"]
    task = Task.objects.filter(project=world.project, status="not_started").first()
    script(turn(call("search_tasks", {})), turn(final("These are the tasks.", ["T1"])))
    r, d = ask(world, "demo.manager")
    assert r.status_code == 200 and d["conversation"]
    now = timezone.now()
    import uuid

    p = AiProposal.objects.create(
        project=world.project, user=manager, role="manager", kind="update_task", run_ref=uuid.uuid4(), sequence=1,
        args={"task_id": str(task.pk), "fields": {"priority": "high"}, "status": None, "comment": ""}, preview={},
        expected={"task_row_version": task.row_version}, provider="fake", model="scripted", created_at=now,
        expires_at=now + timedelta(minutes=15),
    )  # fmt: skip
    members.change_role(owner, world.project, manager.pk, "facility_manager")
    client = _sessions["demo.manager"]
    base = f"/api/projects/{world.project.pk}/assistant/"

    r = client.post(f"{base}targets/", {"conversation": d["conversation"], "refs": ["T1"]},
                    content_type="application/json")  # fmt: skip
    assert (r.status_code, r.json()["code"], r.json()["reason"]) == (409, "conversation_reset", "role_changed")
    r, body = ask(world, "demo.manager", "And who does the first one?", conversation=d["conversation"])
    assert (r.status_code, body["code"]) == (409, "conversation_reset")
    assert client.get(f"{base}proposals/").json() == {"proposals": []}
    r = client.post(f"/api/assistant/proposals/{p.pk}/confirm/", {}, content_type="application/json")
    assert (r.status_code, r.json()["code"]) == (403, "access_changed")
    before = task.row_version
    task.refresh_from_db()
    assert task.row_version == before


def test_a_role_change_while_the_model_is_running_stops_the_run(world):
    owner, manager = world.users["demo.owner"], world.users["demo.manager"]

    class Demoting(ScriptedProvider):
        def generate(self, *args, **kwargs):
            out = super().generate(*args, **kwargs)
            members.change_role(owner, world.project, manager.pk, "technician")
            return out

    p = Demoting([turn(call("search_tasks", {})), turn(final("Leaked."))])
    providers.install_for_tests(p)
    r, d = ask(world, "demo.manager")
    assert (r.status_code, d["code"]) == (409, "ai_access_changed")
    assert "answer" not in d


def test_a_role_without_tools_is_refused_before_any_model_call(world, monkeypatch):
    monkeypatch.delitem(tools.ROLE_TOOLS, "technician")
    p = script(turn(final("Should not run.")))
    r, d = ask(world, "svc.tech", "Hello?")
    assert (r.status_code, d["code"]) == (403, "ai_role_unsupported") and not p.requests
    body = status(world, "svc.tech")
    assert (body["enabled"], body["code"], body["tools"]) == (False, "ai_role_unsupported", [])

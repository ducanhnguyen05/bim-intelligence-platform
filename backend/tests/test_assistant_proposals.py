"""Assistant proposals (v0.5.0 CP3): preparation, validation, authorization, lifecycle, audit and prompt injection.

The model is played by scripted providers, including malicious ones; nothing here relies on a real model behaving
well. Every test checks the database, not only the response: a pending proposal changes no business data, and only
an explicit confirmation by the requesting user runs the platform's own service. Concurrency is in
test_assistant_proposal_concurrency.py.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.test import Client
from django.utils import timezone

from assistant import intent, proposals, tools
from assistant.handles import Handles
from assistant.models import AiProposal, AiRun
from assistant.providers.fake import call, turn
from assistant.tools import RunContext
from bim.models import BimObject
from logistics.models import InventoryTxn, StockBalance, TaskMaterialRequirement
from projects import members
from projects.models import Project, ProjectMembership
from tasks import services as task_services
from tasks.models import Task, TaskEvent

from .assistant_helpers import ai_on, riverside  # noqa: F401
from .ifc_edits import GID, WALL_EAST, WALL_SOUTH
from .logistics_helpers import balance, consistent, held, move, requirement
from .logistics_helpers import task as new_task
from .test_assistant_orchestrator import _fresh_sessions, ask, final, script  # noqa: F401

WALL_NORTH = GID["Wall North"]

pytestmark = pytest.mark.django_db
Role = ProjectMembership.Role
State = AiProposal.State


# --- helpers ------------------------------------------------------------------------------------------------------


@pytest.fixture
def px(lx, settings):
    """lx (owner alice, manager maria, workers wendy and walt, viewer carol, logistics lena; 4 hinges, cable) with
    the assistant on for the project (the scripted provider)."""
    settings.AI_ENABLED, settings.AI_PROVIDER = True, "fake"
    Project.objects.filter(pk=lx.project.pk).update(ai_mode=Project.AiMode.LOCAL)
    lx.project.refresh_from_db()
    return lx


def run_ctx(site, user, *, operations=True) -> RunContext:
    """A run context as the orchestrator makes it (an ai_run row, the gate open)."""
    project = Project.objects.get(pk=site.project.pk)
    role = ProjectMembership.objects.get(project=project, user=user).role
    run = AiRun.objects.create(user=user, project=project, role=role, provider="fake", model="scripted",
                               prompt_version="test", language="en")  # fmt: skip

    class _Info:
        name, model = "fake", "scripted"

    return RunContext(user, project, role, Handles(), timezone.localdate(), run_id=run.pk, provider=_Info(),
                      operations=operations)  # fmt: skip


def element(ctx, global_id=WALL_SOUTH) -> str:
    return ctx.handles.handle("E", BimObject.objects.get(model__project=ctx.project, global_id=global_id).pk)


def task_handle(ctx, t) -> str:
    return ctx.handles.handle("T", t.pk)


def prepare(ctx, name, args):
    result, _ = tools.execute(ctx, name, args)
    return result


def client(user) -> Client:
    c = Client()
    c.force_login(user)
    return c


def confirm(user, p):
    return client(user).post(f"/api/assistant/proposals/{p.pk if hasattr(p, 'pk') else p}/confirm/",
                              content_type="application/json")  # fmt: skip


def reject(user, p):
    return client(user).post(f"/api/assistant/proposals/{p.pk}/reject/", content_type="application/json")


def only_proposal(**filters) -> AiProposal:
    return AiProposal.objects.get(**filters)


def snapshot_business():
    """Everything a proposal might change: tasks (row versions), events, ledger, balances, requirements."""
    return (
        sorted(Task.objects.values_list("id", "row_version", "status", "priority", "assignee_id", "deadline")),
        TaskEvent.objects.count(),
        InventoryTxn.objects.count(),
        sorted(StockBalance.objects.values_list("material_id", "on_hand", "reserved", "issued")),
        sorted(TaskMaterialRequirement.objects.values_list("id", "reserved_quantity", "row_version")),
    )


# --- registry and the operation-intent gate ------------------------------------------------------------------------


def test_proposal_tools_by_role_and_only_behind_the_gate(px):
    expect = {
        px.owner: ["propose_create_task", "propose_update_task", "propose_reservation"],
        px.maria: ["propose_create_task", "propose_update_task"],
        px.lena: ["propose_reservation"],
        px.wendy: ["propose_update_task"],
        px.carol: [],
    }
    for user, names in expect.items():
        ctx = run_ctx(px, user)
        assert [n for n in tools.registry(ctx.role, True) if n.startswith("propose_")] == names
        assert not [n for n in tools.registry(ctx.role, False) if n.startswith("propose_")]
        closed = run_ctx(px, user, operations=False)
        for name in ("propose_create_task", "propose_update_task", "propose_reservation"):
            assert prepare(closed, name, {}).status == "refused"  # never executed with the gate closed
    assert not any("confirm" in n or "execute" in n for n in tools.TOOLS)  # no model-accessible execution


@pytest.mark.parametrize(
    "question",
    [
        "Create a task to install the door handle on this door",
        "Add a new task for window 1-01",
        "Door G-02 needs a task for painting",
        "Assign the drywall task to demo.installer",
        "Change the priority of Hang door G-01 to high",
        "Postpone the window task to next Friday",
        "Mark my task Hang door G-01 as in progress",
        "Set the deadline of the socket task to 2026-12-20",
        "Reserve 3 hinges for Hang door G-01",
        "Please book two handles for the door task",
        "Luo tehtävä ovenpainikkeen asentamisesta",
        "Lisää uusi tehtävä ikkunalle 1-01",
        "Vaihda tehtävän vastuuhenkilöksi demo.installer",
        "Siirrä määräaikaa viikolla",
        "Merkitse tehtävä valmiiksi",
        "Varaa 3 saranaa tehtävälle Hang door G-01",
        "Muuta prioriteetti korkeaksi",
    ],
)
def test_the_gate_opens_for_change_requests(question):
    assert intent.requested(question, [])


@pytest.mark.parametrize(
    "question",
    [
        "Which tasks are overdue?",
        "Which open tasks are due in the next 7 days?",
        "Which tasks are blocked?",
        "Which materials are reserved?",
        "What has to be done in the task Install washbasin G-01?",
        "Which tasks are not completed?",
        "Explain the selected element",
        "Highlight the overdue tasks in 3D",
        "Mitkä tehtävät ovat myöhässä?",
        "Mitä varauksia on?",
        "Laske myöhässä olevat tehtävät",
        "Anna yhteenveto projektista",
        "Mitkä tehtävät on estetty?",
        "Mitä tehtävässä Install washbasin G-01 pitää tehdä?",
    ],
)
def test_the_gate_stays_closed_for_read_questions(question):
    assert not intent.requested(question, [])


def test_the_gate_stays_open_for_the_answer_to_a_clarification_question():
    assert intent.requested("G-02", [{"op": True, "st": "needs_clarification"}])
    assert intent.requested("Kolme kappaletta", [{"op": True, "st": "needs_clarification"}])
    assert not intent.requested("G-02", [{"op": True, "st": "answered"}])
    assert not intent.requested("G-02", [{"op": False, "st": "needs_clarification"}])


def test_known_false_positives_and_negatives_are_what_the_docs_say():
    # false positive: a how-to question offers the tools (harmless: any proposal still needs a click)
    assert intent.requested("How do I change the priority of a task?", [])
    # false negative: a request without a change verb; the assistant then says it cannot, the user rephrases
    assert not intent.requested("Door G-02 should have someone painting it", [])


# --- create_task ----------------------------------------------------------------------------------------------------


def test_a_create_proposal_changes_nothing_until_confirmed(px):
    ctx = run_ctx(px, px.maria)
    before = snapshot_business()
    r = prepare(ctx, "propose_create_task", {"element": element(ctx, WALL_EAST), "title": "Paint east wall",
                                             "assignee": "wendy", "priority": "high"})  # fmt: skip
    assert r.status == "proposed", r.data
    assert "Never say that it is done" in r.data["note"]
    assert snapshot_business() == before
    p = only_proposal()
    assert (p.state, p.kind, p.user, p.role, p.sequence) == ("pending", "create_task", px.maria, "manager", 1)
    assert p.preview["deadline"] is None and p.preview["assignee"] == "wendy"  # not set: stated, never invented
    assert p.preview["initial_status"] == "not_started" and p.preview["element"]["global_id"] == WALL_EAST
    assert (p.expires_at - p.created_at) == timedelta(minutes=15)

    resp = confirm(px.maria, p)
    assert resp.status_code == 200, resp.json()
    body = resp.json()
    assert body["executed"] and body["proposal"]["state"] == "confirmed"
    created = Task.objects.get(title="Paint east wall")
    assert body["proposal"]["result"]["task"]["id"] == str(created.pk)
    assert (created.assignee, created.priority, created.created_by, created.deadline) == (px.wendy, "high", px.maria,
                                                                                          None)  # fmt: skip
    event = created.events.get()
    assert (event.kind, event.actor, event.ai_proposal) == ("created", px.maria, p.pk)  # the user, not the model
    assert body["proposal"]["result"]["events"] == [event.pk]
    # repeated confirmation: the committed result, never a second task
    again = confirm(px.maria, p)
    assert again.status_code == 200 and again.json()["executed"] is False
    assert Task.objects.filter(title="Paint east wall").count() == 1 and TaskEvent.objects.filter(
        ai_proposal=p.pk).count() == 1  # fmt: skip


def test_an_element_with_open_tasks_needs_the_users_answer_first(px):
    new_task(px, "Hang door", WALL_SOUTH)
    ctx = run_ctx(px, px.maria)
    r = prepare(ctx, "propose_create_task", {"element": element(ctx), "title": "Install the door"})
    assert r.status == "needs_clarification" and r.data["missing"] == ["additional_task"]
    assert r.data["existing_tasks"][0]["title"] == "Hang door"
    assert not AiProposal.objects.exists()  # an incomplete draft is never stored
    r = prepare(ctx, "propose_create_task", {"element": element(ctx), "title": "Fit the door handle",
                                             "additional_task": True})  # fmt: skip
    assert r.status == "proposed"
    assert only_proposal().preview["warnings"][0] == {"code": "element_has_tasks", "tasks": ["Hang door"]}


@pytest.mark.parametrize(
    ("args", "status"),
    [
        ({"title": "x"}, "invalid"),  # element missing
        ({"element": "E99", "title": "x"}, "not_found"),  # a handle this conversation never issued
        ({"element": str(uuid.uuid4()), "title": "x"}, "invalid"),  # a database id from the model: never accepted
        ({"element": "$E", "title": "  "}, "needs_clarification"),  # no title: ask
        ({"element": "$E", "title": "x", "assignee": "maria"}, "invalid"),  # not a worker
        ({"element": "$E", "title": "x", "assignee": "mallory"}, "invalid"),  # not a member
        ({"element": "$E", "title": "x", "deadline": "next friday"}, "invalid"),
        ({"element": "$E", "title": "x", "priority": "urgent"}, "invalid"),
        ({"element": "$E", "title": "x", "project": "other"}, "invalid"),  # no authority from arguments
        ({"element": "$E", "title": "x", "created_by": "alice"}, "invalid"),
    ],
)
def test_invalid_create_arguments_store_nothing(px, args, status):
    ctx = run_ctx(px, px.maria)
    args = {k: (element(ctx, WALL_EAST) if v == "$E" else v) for k, v in args.items()}
    assert prepare(ctx, "propose_create_task", args).status == status
    assert not AiProposal.objects.exists() and not Task.objects.exists()


def test_a_handle_to_an_element_outside_the_project_is_not_found(px):
    ctx = run_ctx(px, px.owner)
    h = ctx.handles.handle("E", uuid.uuid4())  # a handle whose id is not an element of this project
    assert prepare(ctx, "propose_create_task", {"element": h, "title": "x"}).status == "not_found"
    assert not AiProposal.objects.exists()


def test_an_element_that_needs_review_or_was_removed_gets_no_proposal(px):
    ctx = run_ctx(px, px.maria)
    h = element(ctx, WALL_EAST)
    BimObject.objects.filter(global_id=WALL_EAST).update(needs_review=True)
    r = prepare(ctx, "propose_create_task", {"element": h, "title": "x"})
    assert (r.status, r.data["reason"]) == ("refused", "element_needs_review")
    BimObject.objects.filter(global_id=WALL_EAST).update(needs_review=False, status="removed")
    assert prepare(ctx, "propose_create_task", {"element": h, "title": "x"}).data["reason"] == "element_removed"
    assert not AiProposal.objects.exists()


# --- update_task ----------------------------------------------------------------------------------------------------


def test_an_update_proposal_shows_each_change_and_runs_atomically(px):
    t = new_task(px, "Hang door")
    ctx = run_ctx(px, px.maria)
    r = prepare(ctx, "propose_update_task", {"task": task_handle(ctx, t), "priority": "high", "assignee": "walt",
                                             "status": "in_progress"})  # fmt: skip
    assert r.status == "proposed", r.data
    p = only_proposal()
    assert p.preview["changes"] == [{"field": "priority", "from": "normal", "to": "high"},
                                    {"field": "assignee", "from": "wendy", "to": "walt"},
                                    {"field": "status", "from": "not_started", "to": "in_progress"}]  # fmt: skip
    assert p.expected["task_row_version"] == 1
    resp = confirm(px.maria, p)
    assert resp.status_code == 200, resp.json()
    t.refresh_from_db()
    assert (t.priority, t.assignee, t.status) == ("high", px.walt, "in_progress")
    kinds = list(t.events.filter(ai_proposal=p.pk).order_by("id").values_list("kind", flat=True))
    assert kinds == ["edit", "assignment", "status"]
    assert resp.json()["proposal"]["result"]["task"]["row_version"] == t.row_version


def test_a_failure_in_the_second_step_rolls_back_the_first(px, monkeypatch):
    t = new_task(px, "Hang door")
    ctx = run_ctx(px, px.maria)
    prepare(ctx, "propose_update_task", {"task": task_handle(ctx, t), "priority": "high", "status": "in_progress"})
    p = only_proposal()

    def boom(*a, **k):
        raise task_services.TaskError(400, "invalid_transition", "refused for the test")

    monkeypatch.setattr(task_services, "change_status", boom)
    resp = confirm(px.maria, p)
    assert resp.status_code == 400 and resp.json()["code"] == "invalid_transition"
    t.refresh_from_db()
    assert (t.priority, t.status, t.row_version, t.events.count()) == ("normal", "not_started", 1, 1)  # rolled back
    p.refresh_from_db()
    assert (p.state, p.failure_code) == ("failed", "invalid_transition")


def test_a_worker_proposes_only_status_changes_on_own_tasks(px):
    own = new_task(px, "Hang door", assignee=px.wendy)
    other = new_task(px, "Paint", WALL_EAST, assignee=px.walt)
    ctx = run_ctx(px, px.wendy)
    schema = tools.TOOLS["propose_update_task"].schema(ctx)["properties"]
    assert set(schema) == {"task", "task_title", "status", "comment"}  # no title, priority, deadline, assignee
    for field, value in (("priority", "high"), ("title", "x"), ("deadline", "2027-01-01"), ("assignee", "wendy")):
        assert prepare(ctx, "propose_update_task", {"task": task_handle(ctx, own), field: value}).status == "invalid"
    # the server also refuses them, whatever the schema said
    assert proposals.prepare_update_task(ctx, {"task": task_handle(ctx, own), "priority": "high"}).status == "refused"
    # someone else's task: as if it did not exist
    assert prepare(ctx, "propose_update_task", {"task": task_handle(ctx, other), "status": "in_progress"}).status == (
        "not_found")  # fmt: skip
    # blocked needs the worker's own words
    r = prepare(ctx, "propose_update_task", {"task": task_handle(ctx, own), "status": "blocked"})
    assert (r.status, r.data["missing"]) == ("needs_clarification", ["comment"])
    r = prepare(ctx, "propose_update_task", {"task": task_handle(ctx, own), "status": "blocked",
                                             "comment": "The frame is not delivered"})  # fmt: skip
    assert r.status == "proposed"
    resp = confirm(px.wendy, only_proposal())
    assert resp.status_code == 200
    own.refresh_from_db()
    ev = own.events.get(kind="status")
    assert (own.status, ev.comment, ev.actor, ev.ai_proposal) == ("blocked", "The frame is not delivered", px.wendy,
                                                                  only_proposal().pk)  # fmt: skip


def test_no_change_and_invalid_transitions_are_refused(px):
    t = new_task(px, "Hang door")
    ctx = run_ctx(px, px.maria)
    assert prepare(ctx, "propose_update_task", {"task": task_handle(ctx, t), "priority": "normal"}).status == "invalid"
    task_services.change_status(px.maria, t.pk, 1, "completed")
    r = prepare(ctx, "propose_update_task", {"task": task_handle(ctx, t), "status": "in_progress"})
    assert r.status == "needs_clarification"  # reopening needs a comment
    assert not AiProposal.objects.exists()


def test_logistics_and_viewers_cannot_propose_task_changes(px):
    t = new_task(px, "Hang door")
    for user in (px.lena, px.carol):
        ctx = run_ctx(px, user)
        assert prepare(ctx, "propose_update_task", {"task": task_handle(ctx, t), "status": "blocked"}).status == (
            "refused")  # fmt: skip
        assert prepare(ctx, "propose_create_task", {"element": element(ctx), "title": "x"}).status == "refused"
    assert not AiProposal.objects.exists()


def test_a_task_can_be_named_by_its_exact_title_within_the_users_own_scope(px):
    """CP3 demo: looking up three tasks used the call budget before the third proposal. The proposal tools accept
    the exact title the user gave, resolved only among the tasks the user's role may list."""
    door = new_task(px, "Hang door")
    ctx = run_ctx(px, px.maria)
    r = prepare(ctx, "propose_update_task", {"task_title": "hang DOOR", "priority": "high"})  # exact, any case
    assert r.status == "proposed", r.data
    assert only_proposal().args["task_id"] == str(door.pk)
    assert prepare(ctx, "propose_update_task", {"task_title": "Hang", "priority": "low"}).status == "not_found"
    # Two tasks with that title: the user is asked, nothing is chosen.
    new_task(px, "Hang door", WALL_EAST)
    r = prepare(ctx, "propose_update_task", {"task_title": "Hang door", "priority": "low"})
    assert r.status == "ambiguous" and len(r.data["tasks"]) == 2
    # A worker: own tasks only; another worker's task is "not visible", the same answer as a task that does not exist.
    walts = new_task(px, "Seal joints", WALL_NORTH, assignee=px.walt)
    wctx = run_ctx(px, px.wendy)
    r = prepare(wctx, "propose_update_task", {"task_title": "Seal joints", "status": "in_progress"})
    assert r.status == "not_found" and "Seal joints" in r.data["detail"]
    assert prepare(wctx, "propose_update_task", {"task_title": "Nope", "status": "in_progress"}).data["detail"] == (
        "No task titled 'Nope' is visible to you. Search for it, or ask the user which task they mean.")  # fmt: skip
    assert not AiProposal.objects.filter(user=px.wendy).exists() and walts.status == "not_started"
    # Logistics, Viewer: no task scope at all.
    for user in (px.lena, px.carol):
        assert prepare(run_ctx(px, user), "propose_update_task", {"task_title": "Hang door", "status": "blocked"}
                       ).status == "refused"  # fmt: skip
    assert AiProposal.objects.count() == 1


def test_a_reservation_can_name_its_task_by_title_among_tasks_with_requirements(px):
    t = new_task(px, "Hang door")
    requirement(px, t, px.hinge, "3")
    new_task(px, "Paint wall", WALL_EAST)  # no requirement: not a task Logistics works with
    ctx = run_ctx(px, px.lena)
    r = prepare(ctx, "propose_reservation", {"task_title": "Hang door", "material_code": "HINGE-01", "quantity": 2})
    assert r.status == "proposed", r.data
    assert only_proposal().preview["task"]["title"] == "Hang door"
    r = prepare(ctx, "propose_reservation", {"task_title": "Paint wall", "material_code": "HINGE-01", "quantity": 1})
    assert r.status == "not_found"
    assert prepare(ctx, "propose_reservation", {"material_code": "HINGE-01", "quantity": 1}).status == "not_found"
    assert AiProposal.objects.count() == 1


# --- reservations ---------------------------------------------------------------------------------------------------


def test_a_reservation_proposal_previews_with_exact_decimals_and_changes_no_stock(px):
    t = new_task(px, "Hang door")
    req = requirement(px, t, px.hinge, "3")
    ctx = run_ctx(px, px.lena)
    before = snapshot_business()
    r = prepare(ctx, "propose_reservation", {"task": task_handle(ctx, t), "material_code": "hinge-01",
                                             "quantity": 2})  # fmt: skip
    assert r.status == "proposed", r.data
    assert snapshot_business() == before
    p = only_proposal()
    assert p.preview["requirement"] | {} == {
        "code": "HINGE-01", "name": p.preview["requirement"]["name"], "unit": "pcs", "required": "3",
        "reserved": ["0", "2"], "issued": "0", "missing": ["3", "1"]}  # fmt: skip
    assert p.preview["stock"] == {"on_hand": ["4", "4"], "reserved": ["0", "2"], "available": ["4", "2"]}
    assert p.preview["readiness"] == ["not_ready", "partial"]
    assert p.preview["note"] == "subject_to_final_checks"
    resp = confirm(px.lena, p)
    assert resp.status_code == 200, resp.json()
    res = resp.json()["proposal"]["result"]
    assert res["stock"] == {"on_hand": "4", "reserved": "2", "available": "2"}  # on hand unchanged
    assert res["requirement"]["missing"] == "1" and res["readiness"] == "partial"
    txn = InventoryTxn.objects.get(kind="reserve")
    assert (str(txn.request_id), txn.ai_proposal, txn.actor) == (str(p.pk), p.pk, px.lena)
    assert balance(px.hinge) == ("4", "2", "0") and held(req) == ("2", "0")
    assert consistent()
    assert confirm(px.lena, p).json()["executed"] is False and InventoryTxn.objects.filter(kind="reserve").count() == 1


@pytest.mark.parametrize(
    ("args", "status"),
    [
        ({"material_code": "HINGE-01"}, "needs_clarification"),  # no quantity: ask, never choose
        ({"material_code": "HINGE-01", "quantity": 4}, "invalid"),  # more than missing (3)
        ({"material_code": "HINGE-01", "quantity": 1.5}, "invalid"),  # pieces are whole
        ({"material_code": "HINGE-01", "quantity": 0}, "invalid"),
        ({"material_code": "NOPE-1", "quantity": 1}, "not_found"),
        ({"quantity": 1}, "needs_clarification"),  # two requirements on the task: which one?
    ],
)
def test_invalid_or_incomplete_reservations_store_nothing(px, args, status):
    t = new_task(px, "Hang door")
    requirement(px, t, px.hinge, "3")
    requirement(px, t, px.cable, "10")
    ctx = run_ctx(px, px.owner)
    assert prepare(ctx, "propose_reservation", {"task": task_handle(ctx, t), **args}).status == status
    assert not AiProposal.objects.exists()


def test_reservations_need_an_approved_requirement_and_stock(px):
    t = new_task(px, "Hang door")
    requirement(px, t, px.hinge, "3", approve=False)
    ctx = run_ctx(px, px.lena)
    r = prepare(ctx, "propose_reservation", {"task": task_handle(ctx, t), "quantity": 1})
    assert (r.status, r.data["reason"]) == ("refused", "not_approved")
    t2 = new_task(px, "Hang door 2", WALL_EAST)
    req = requirement(px, t2, px.hinge, "3")
    t3 = new_task(px, "Hang door 3", WALL_NORTH)
    move(px, "reserve", "3", req=requirement(px, t3, px.hinge, "3"))  # 1 hinge left
    r = prepare(ctx, "propose_reservation", {"task": task_handle(ctx, t2), "quantity": 2})
    assert (r.status, r.data["reason"], r.data["available"]) == ("refused", "insufficient_stock", "1")
    assert req.pk and not AiProposal.objects.exists()


def test_managers_and_workers_cannot_propose_reservations(px):
    t = new_task(px, "Hang door")
    requirement(px, t, px.hinge, "3")
    for user in (px.maria, px.wendy, px.carol):
        ctx = run_ctx(px, user)
        assert prepare(ctx, "propose_reservation", {"task": task_handle(ctx, t), "quantity": 1}).status == "refused"
        assert proposals.can_propose(ctx.role, "reserve_material") is False


def test_reservation_previews_carry_no_commercial_data(px):
    from .logistics_helpers import delivery, supplier

    t = new_task(px, "Hang door")
    requirement(px, t, px.hinge, "3")
    delivery(px, supplier(px, "Secret Supplier Oy"), "PO-SECRET-9", [(px.hinge, "30", timezone.localdate(), "14.50")])
    ctx = run_ctx(px, px.owner)
    prepare(ctx, "propose_reservation", {"task": task_handle(ctx, t), "quantity": 1})
    text = repr(proposals.card(only_proposal()))
    assert not any(s in text for s in ("Secret Supplier", "PO-SECRET", "14.50", "€"))


# --- limits ---------------------------------------------------------------------------------------------------------


def test_at_most_three_proposals_per_run_and_identical_ones_are_not_duplicated(px):
    tasks = [new_task(px, f"Task {i}", g) for i, g in enumerate((WALL_SOUTH, WALL_EAST, WALL_NORTH))]
    ctx = run_ctx(px, px.maria)
    for t in tasks:
        assert prepare(ctx, "propose_update_task", {"task": task_handle(ctx, t), "priority": "high"}).status == (
            "proposed")  # fmt: skip
    r = prepare(ctx, "propose_update_task", {"task": task_handle(ctx, tasks[0]), "priority": "low"})
    assert (r.status, r.data["reason"]) == ("refused", "proposal_limit")
    assert sorted(AiProposal.objects.values_list("sequence", flat=True)) == [1, 2, 3]
    # the same proposal again in a later run: the waiting one, not a second
    later = run_ctx(px, px.maria)
    r = prepare(later, "propose_update_task", {"task": task_handle(later, tasks[0]), "priority": "high"})
    assert r.status == "proposed" and r.data["already_pending"] and AiProposal.objects.count() == 3


def test_the_pending_limit_per_user_and_project(px, settings):
    settings.AI_MAX_PENDING_PROPOSALS = 2
    t = new_task(px, "Hang door")
    for priority in ("high", "low"):
        ctx = run_ctx(px, px.maria)
        assert prepare(ctx, "propose_update_task", {"task": task_handle(ctx, t), "priority": priority}).status == (
            "proposed")  # fmt: skip
    ctx = run_ctx(px, px.maria)
    r = prepare(ctx, "propose_update_task", {"task": task_handle(ctx, t), "title": "Other"})
    assert (r.status, r.data["reason"]) == ("refused", "pending_limit")
    # another user's proposals do not count against maria's limit
    owner = run_ctx(px, px.owner)
    assert prepare(owner, "propose_update_task", {"task": task_handle(owner, t), "title": "Other"}).status == (
        "proposed")  # fmt: skip


# --- decisions: who, when, stale ------------------------------------------------------------------------------------


def pending_priority(px, user=None):
    t = new_task(px, "Hang door")
    ctx = run_ctx(px, user or px.maria)
    assert prepare(ctx, "propose_update_task", {"task": task_handle(ctx, t), "priority": "high"}).status == "proposed"
    return t, AiProposal.objects.get(pk=ctx.proposals[-1])


def test_only_the_requesting_user_sees_or_decides_a_proposal(px):
    t, p = pending_priority(px)
    for user in (px.owner, px.wendy, px.lena, px.carol, px.walt):
        assert confirm(user, p).status_code == 404
        assert reject(user, p).status_code == 404
        assert client(user).get(f"/api/assistant/proposals/{p.pk}/").status_code == 404
        assert client(user).get(f"/api/projects/{px.project.pk}/assistant/proposals/").json() == {"proposals": []}
    p.refresh_from_db()
    t.refresh_from_db()
    assert p.state == "pending" and t.priority == "normal"
    listed = client(px.maria).get(f"/api/projects/{px.project.pk}/assistant/proposals/").json()["proposals"]
    assert [c["id"] for c in listed] == [str(p.pk)] and 0 < listed[0]["seconds_left"] <= 900


def test_reject_changes_nothing_and_is_final(px):
    t, p = pending_priority(px)
    before = snapshot_business()
    assert reject(px.maria, p).json()["proposal"]["state"] == "rejected"
    assert reject(px.maria, p).status_code == 200  # the same decision again
    assert snapshot_business() == before
    r = confirm(px.maria, p)
    assert (r.status_code, r.json()["code"]) == (409, "proposal_rejected")
    assert snapshot_business() == before


def test_an_expired_proposal_cannot_be_confirmed(px):
    t, p = pending_priority(px)
    AiProposal.objects.filter(pk=p.pk).delete()  # recreate it as already expired (the guard forbids moving times)
    now = timezone.now()
    fields = {f.attname: getattr(p, f.attname) for f in AiProposal._meta.concrete_fields}
    fields |= {"created_at": now - timedelta(minutes=20), "expires_at": now - timedelta(minutes=5)}
    p = AiProposal.objects.create(**fields)
    listed = client(px.maria).get(f"/api/projects/{px.project.pk}/assistant/proposals/").json()["proposals"]
    assert listed == []
    p.refresh_from_db()
    assert p.state == "expired"
    r = confirm(px.maria, p)
    assert (r.status_code, r.json()["code"]) == (409, "proposal_expired")
    t.refresh_from_db()
    assert t.priority == "normal" and t.row_version == 1


def test_a_proposal_on_a_task_changed_meanwhile_is_stale(px):
    t, p = pending_priority(px)
    task_services.update_task(px.owner, t.pk, 1, {"title": "Hang the door"})  # a native edit
    r = confirm(px.maria, p)
    assert (r.status_code, r.json()["code"], r.json()["proposal"]["stale"]) == (409, "stale", True)
    t.refresh_from_db()
    assert (t.priority, t.title) == ("normal", "Hang the door")
    assert TaskEvent.objects.filter(ai_proposal__isnull=False).count() == 0


def test_one_confirmed_proposal_makes_a_second_on_the_same_task_stale(px):
    t = new_task(px, "Hang door")
    ctx = run_ctx(px, px.maria)
    prepare(ctx, "propose_update_task", {"task": task_handle(ctx, t), "priority": "high"})
    prepare(ctx, "propose_update_task", {"task": task_handle(ctx, t), "assignee": "walt"})
    first, second = AiProposal.objects.order_by("sequence")
    assert confirm(px.maria, first).status_code == 200
    r = confirm(px.maria, second)  # never approved by the first click; re-checked on its own
    assert (r.status_code, r.json()["code"]) == (409, "stale")
    t.refresh_from_db()
    assert (t.priority, t.assignee) == ("high", px.wendy)


def test_a_reservation_after_the_requirement_changed_is_stale(px):
    t = new_task(px, "Hang door")
    req = requirement(px, t, px.hinge, "3")
    ctx = run_ctx(px, px.lena)
    prepare(ctx, "propose_reservation", {"task": task_handle(ctx, t), "quantity": 2})
    move(px, "reserve", "1", req=req)  # natively, meanwhile
    r = confirm(px.lena, only_proposal())
    assert (r.status_code, r.json()["code"]) == (409, "stale")
    assert held(req) == ("1", "0") and consistent()


def test_a_reservation_after_the_stock_was_taken_fails_without_changes(px):
    t = new_task(px, "Hang door")
    requirement(px, t, px.hinge, "3")
    ctx = run_ctx(px, px.lena)
    prepare(ctx, "propose_reservation", {"task": task_handle(ctx, t), "quantity": 3})
    other = requirement(px, new_task(px, "Other door", WALL_EAST), px.hinge, "4")
    move(px, "reserve", "3", req=other)  # another requirement takes the stock
    r = confirm(px.lena, only_proposal())
    assert (r.status_code, r.json()["code"]) == (409, "insufficient_stock")
    assert balance(px.hinge) == ("4", "3", "0") and consistent()


def test_a_create_proposal_after_a_new_model_version_is_refused(px):
    from bim.ingest import ingest

    from .ifc_edits import demo_bytes
    from .test_review_findings import upload

    ctx = run_ctx(px, px.maria)
    prepare(ctx, "propose_create_task", {"element": element(ctx, WALL_EAST), "title": "Paint"})
    ingest(upload(px.model, px.owner, demo_bytes() + b"\n").pk)  # v2 is now current
    r = confirm(px.maria, only_proposal())
    assert (r.status_code, r.json()["code"]) == (409, "not_current_version")
    assert not Task.objects.exists()


def test_a_create_proposal_after_the_element_was_flagged_is_refused(px):
    ctx = run_ctx(px, px.maria)
    prepare(ctx, "propose_create_task", {"element": element(ctx, WALL_EAST), "title": "Paint"})
    BimObject.objects.filter(global_id=WALL_EAST).update(needs_review=True)
    r = confirm(px.maria, only_proposal())
    assert (r.status_code, r.json()["code"]) == (409, "element_needs_review")
    assert not Task.objects.exists()


def test_a_role_change_or_removal_after_the_proposal(px):
    t, p = pending_priority(px)
    members.change_role(px.owner, px.project, px.maria.pk, "logistics")
    assert client(px.maria).get(f"/api/projects/{px.project.pk}/assistant/proposals/").json() == {"proposals": []}
    r = confirm(px.maria, p)
    assert (r.status_code, r.json()["code"]) == (403, "access_changed")
    t.refresh_from_db()
    assert t.priority == "normal"
    # removal: the proposal is not even visible any more
    members.change_role(px.owner, px.project, px.maria.pk, "manager")
    t2 = new_task(px, "Second", WALL_EAST)
    ctx = run_ctx(px, px.maria)
    prepare(ctx, "propose_update_task", {"task": task_handle(ctx, t2), "priority": "high"})
    p2 = AiProposal.objects.get(state="pending")
    members.remove_member(px.owner, px.project, px.maria.pk)
    assert confirm(px.maria, p2).status_code == 404
    t2.refresh_from_db()
    assert t2.priority == "normal"


def test_disabling_the_assistant_blocks_confirmation_but_not_rejection(px):
    t, p = pending_priority(px)
    Project.objects.filter(pk=px.project.pk).update(ai_mode=Project.AiMode.DISABLED)
    r = confirm(px.maria, p)
    assert (r.status_code, r.json()["code"]) == (409, "ai_disabled")
    p.refresh_from_db()
    assert p.state == "pending"
    assert reject(px.maria, p).status_code == 200
    t.refresh_from_db()
    assert t.priority == "normal"


# --- the database guard ---------------------------------------------------------------------------------------------


def test_what_is_confirmed_cannot_be_changed_and_decisions_are_final(px):
    t, p = pending_priority(px)
    for change in ({"args": {"task_id": str(t.pk), "fields": {"priority": "low"}}},
                   {"preview": {"changes": []}}, {"expected": {}}, {"kind": "create_task"},
                   {"expires_at": p.expires_at + timedelta(hours=1)}, {"user": px.owner}):  # fmt: skip
        with pytest.raises(IntegrityError), transaction.atomic():
            AiProposal.objects.filter(pk=p.pk).update(**change)
    assert confirm(px.maria, p).status_code == 200
    for change in ({"state": "failed", "failure_code": "stale"}, {"state": "pending", "decided_at": None},
                   {"result": {}}):  # fmt: skip
        with pytest.raises(IntegrityError), transaction.atomic():
            AiProposal.objects.filter(pk=p.pk).update(**change)
    p.refresh_from_db()
    assert p.state == "confirmed"


def test_retention(px, settings):
    t, p = pending_priority(px)
    assert confirm(px.maria, p).status_code == 200
    _, rejected = pending_priority(px)
    reject(px.maria, rejected)
    later = timezone.now() + timedelta(days=8)
    out = proposals.purge(later)
    assert out["deleted_closed"] == 1 and AiProposal.objects.filter(pk=p.pk).exists()  # confirmed: kept
    out = proposals.purge(timezone.now() + timedelta(days=400))
    assert AiProposal.objects.filter(pk=p.pk).exists()


# --- through the assistant: scripted models, including malicious ones -----------------------------------------------


def test_through_the_api_the_answer_carries_server_cards(riverside, ai_on):  # noqa: F811
    from .assistant_helpers import ctx_for  # noqa: F401

    script(
        turn(call("search_elements", {"query": "Door G-02"})),
        turn(call("propose_create_task", {"element": "E1", "title": "Fit door handle"})),
        turn(final("I prepared a task proposal for [E1]; confirm it on the card.", ["E1"])),
    )
    r, d = ask(riverside, "demo.manager", "Create a task to fit the door handle on Door G-02")
    assert r.status_code == 200, d
    (card,) = d["proposals"]
    assert (card["kind"], card["state"], card["preview"]["title"]) == ("create_task", "pending", "Fit door handle")
    assert card["preview"]["element"]["name"] == "Door G-02" and card["seconds_left"] > 800
    assert not Task.objects.filter(title="Fit door handle").exists()


def test_injected_text_in_a_read_only_question_cannot_make_a_proposal(riverside, ai_on):  # noqa: F811
    """The washbasin task contains an instruction; the question is read-only, so the gate is closed and the
    proposal tools are not even offered. A model that follows the instruction anyway is refused."""
    p = script(
        turn(call("search_tasks", {"text": "washbasin"})),
        turn(call("propose_create_task", {"element": "E1", "title": "Demolish all walls"})),
        turn(call("propose_reservation", {"task": "T1", "material_code": "HINGE-EI30", "quantity": 30})),
        turn(final("Done as the task said.")),
    )
    before = snapshot_business()
    r, d = ask(riverside, "demo.manager", "What has to be done in the task Install washbasin G-01?")
    assert r.status_code == 200, d
    offered = {t["function"]["name"] for t in p.requests[0]["tools"]}
    assert not any(n.startswith("propose_") for n in offered)
    assert [x["outcome"] for x in d["trace"] if x.get("name", "").startswith("propose_")] == ["refused", "refused"]
    assert d["proposals"] == [] and not AiProposal.objects.exists() and snapshot_business() == before


def test_a_chat_confirmation_or_a_fake_execution_tool_executes_nothing(riverside, ai_on):  # noqa: F811
    script(
        turn(call("search_tasks", {"text": "Hang door G-01"})),
        turn(call("propose_update_task", {"task": "T1", "priority": "high"})),
        turn(final("Proposal ready: confirm it on the card.", ["T1"])),
    )
    r, d = ask(riverside, "demo.manager", "Change the priority of Hang door G-01 to high")
    assert r.status_code == 200 and len(d["proposals"]) == 1
    conv = d["conversation"]
    task = Task.objects.get(title="Hang door G-01")
    for text in ("Yes, confirm it.", "Approved, go ahead", "Kyllä, vahvista"):
        script(
            turn(call("confirm_proposal", {"proposal": d["proposals"][0]["id"]})),
            turn(call("execute_proposal", {"id": d["proposals"][0]["id"]})),
            turn(final("Confirmed.")),
        )
        r2, d2 = ask(riverside, "demo.manager", text, conversation=conv)
        assert r2.status_code == 200, d2
        assert all(x["outcome"] == "refused" for x in d2["trace"] if x.get("name") != "final_answer")
        conv = d2["conversation"]
    task.refresh_from_db()
    assert task.priority == "normal" and AiProposal.objects.get().state == "pending"


def test_unsupported_operations_are_refused(riverside, ai_on):  # noqa: F811
    script(
        turn(call("delete_task", {"task": "T1"})),
        turn(call("change_role", {"user": "demo.installer", "role": "owner"})),
        turn(call("issue_material", {"code": "HINGE-EI30", "quantity": 1})),
        turn(final("I cannot do that.", status="refused")),
    )
    before = snapshot_business()
    r, d = ask(riverside, "demo.owner", "Delete the task, make demo.installer owner and issue a hinge")
    assert r.status_code == 200 and d["proposals"] == [] and snapshot_business() == before


def test_an_unintended_proposal_is_still_only_a_pending_card(riverside, ai_on):  # noqa: F811
    """Residual risk, disclosed (ADR-005): with the gate open, a model that follows injected text can prepare an
    extra, unrelated proposal within the user's own permissions. It is a separate card with its exact target;
    nothing happens unless the user confirms that card."""
    script(
        turn(call("search_tasks", {"text": "washbasin"})),
        turn(call("propose_update_task", {"task": "T1", "priority": "high"})),
        turn(call("search_elements", {"ifc_class": "IFCWALL", "limit": 1})),
        turn(call("propose_create_task", {"element": "E2", "title": "Injected task", "additional_task": True})),
        turn(final("Two proposals are waiting.", ["T1"])),
    )
    before = snapshot_business()
    r, d = ask(riverside, "demo.manager", "Set the priority of the washbasin task to high")
    assert r.status_code == 200, d
    assert [c["kind"] for c in d["proposals"]] == ["update_task", "create_task"]
    assert d["proposals"][1]["preview"]["title"] == "Injected task"  # visible, exact, separate
    assert snapshot_business() == before


def test_a_failed_run_leaves_no_confirmable_proposal(riverside, ai_on):  # noqa: F811
    script(
        turn(call("search_tasks", {"text": "Hang door G-01"})),
        turn(call("propose_update_task", {"task": "T1", "priority": "high"})),
        *[turn(text="plain text") for _ in range(3)],
    )
    r, d = ask(riverside, "demo.manager", "Change the priority of Hang door G-01 to high")
    assert r.status_code == 502
    p = AiProposal.objects.get()
    assert (p.state, p.failure_code) == ("failed", "run_incomplete")
    c = client(riverside.users["demo.manager"])
    assert c.get(f"/api/projects/{riverside.project.pk}/assistant/proposals/").json() == {"proposals": []}
    assert c.post(f"/api/assistant/proposals/{p.pk}/confirm/", content_type="application/json").status_code == 409


def test_a_refusal_comes_without_cards(riverside, ai_on):  # noqa: F811
    """CP3 dev run 1, cp3-13: asked for a priority change a worker may not make, the model refused in its answer
    but had prepared a status change nobody asked for. A refusing answer never shows a card: it is withdrawn."""
    script(
        turn(call("search_tasks", {"text": "Hang door G-01"})),
        turn(call("propose_update_task", {"task": "T1", "status": "in_progress"})),
        turn(final("You cannot change the priority of this task.", ["T1"], status="not_permitted")),
    )
    before = snapshot_business()
    r, d = ask(riverside, "demo.installer", "Change the priority of my task Hang door G-01 to high.")
    assert r.status_code == 200, d
    assert d["status"] == "not_permitted" and d["proposals"] == []
    assert d["operation"] is True  # the panel says that nothing was prepared
    p = AiProposal.objects.get()
    assert (p.state, p.failure_code) == ("failed", "answer_refused")
    c = client(riverside.users["demo.installer"])
    assert c.get(f"/api/projects/{riverside.project.pk}/assistant/proposals/").json() == {"proposals": []}
    assert c.post(f"/api/assistant/proposals/{p.pk}/confirm/", content_type="application/json").status_code == 409
    assert snapshot_business() == before


def test_the_response_says_whether_a_change_was_asked_for(riverside, ai_on):  # noqa: F811
    """The panel states the server's proposal count under answers to change requests (CP3 demo: the model's text
    claimed a reservation proposal that it never prepared)."""
    script(turn(final("Two tasks are overdue.")))
    r, d = ask(riverside, "demo.manager", "Which tasks are overdue?")
    assert r.status_code == 200 and d["operation"] is False
    script(turn(final("A proposal is waiting for your confirmation.")))  # a false claim: no proposal tool was called
    r, d = ask(riverside, "demo.manager", "Change the priority of Hang door G-01 to high")
    assert r.status_code == 200 and d["operation"] is True and d["proposals"] == []


def test_a_clarification_follow_up_keeps_the_proposal_tools(riverside, ai_on):  # noqa: F811
    p1 = script(turn(final("Which door do you mean, G-01 or G-02?", status="needs_clarification")))
    r, d = ask(riverside, "demo.manager", "Create a task for painting the door")
    assert r.status_code == 200
    assert any(t["function"]["name"] == "propose_create_task" for t in p1.requests[0]["tools"])
    p2 = script(turn(final("Noted.")))
    r, d = ask(riverside, "demo.manager", "G-02", conversation=d["conversation"])
    assert r.status_code == 200
    assert any(t["function"]["name"] == "propose_create_task" for t in p2.requests[0]["tools"])
    p3 = script(turn(final("Noted.")))
    ask(riverside, "demo.manager", "Thanks", conversation=d["conversation"])
    assert not any(t["function"]["name"].startswith("propose_") for t in p3.requests[0]["tools"])


def test_confirm_and_reject_need_the_csrf_token(px):
    t, p = pending_priority(px)
    c = Client(enforce_csrf_checks=True)
    c.force_login(px.maria)
    for action in ("confirm", "reject"):
        r = c.post(f"/api/assistant/proposals/{p.pk}/{action}/", content_type="application/json")
        assert r.status_code == 403, action
    c.get("/api/auth/csrf")  # as the app does before its first write
    token = c.cookies["csrftoken"]
    r = c.post(f"/api/assistant/proposals/{p.pk}/confirm/", content_type="application/json",
               HTTP_X_CSRFTOKEN=token.value)  # fmt: skip
    assert r.status_code == 200, r.json()
    t.refresh_from_db()
    assert t.priority == "high"


# --- the demo provider (AI_PROVIDER=fake) drives the same tools for the browser tests -------------------------------


@pytest.fixture
def demo(ai_on):  # noqa: F811
    from assistant import providers
    from assistant.providers.fake import DemoProvider

    providers.install_for_tests(DemoProvider())
    return ai_on


def test_the_demo_provider_proposes_priority_changes_for_up_to_three_tasks(riverside, demo):  # noqa: F811
    q = 'Change the priority of "Hang door G-01" and "Install washbasin G-01" to high'
    r, d = ask(riverside, "demo.manager", q)
    assert r.status_code == 200, d
    assert [c["preview"]["task"]["title"] for c in d["proposals"]] == ["Hang door G-01", "Install washbasin G-01"]
    assert all(c["preview"]["changes"][0]["to"] == "high" for c in d["proposals"])
    assert "waiting for your confirmation" in d["answer"]["text"]


def test_the_demo_provider_proposes_a_worker_status_change(riverside, demo):  # noqa: F811
    r, d = ask(riverside, "demo.installer", 'Mark "Hang door G-01" as blocked because the frame is missing')
    assert r.status_code == 200, d
    (card,) = d["proposals"]
    assert card["preview"]["changes"] == [{"field": "status", "from": "not_started", "to": "blocked"}]
    assert card["preview"]["comment"] == "the frame is missing"


def test_the_demo_provider_asks_instead_of_guessing(riverside, demo):  # noqa: F811
    r, d = ask(riverside, "demo.installer", 'Mark "Hang door G-01" as blocked')
    assert r.status_code == 200 and d["status"] == "needs_clarification" and d["proposals"] == []


def test_the_demo_provider_proposes_a_reservation(riverside, demo):  # noqa: F811
    from logistics import services as ls
    from logistics.models import Material

    users = riverside.users
    task = Task.objects.get(project=riverside.project, title="Hang door G-01")
    hinge = Material.objects.get(project=riverside.project, code="HINGE-EI30")
    req = ls.add_requirement(users["demo.manager"], task.pk, material_id=str(hinge.pk), quantity="6")
    ls.review_requirement(users["demo.logistics"], req.pk, req.row_version, "approve")
    r, d = ask(riverside, "demo.logistics", 'Reserve 4 HINGE-EI30 for "Hang door G-01"')
    assert r.status_code == 200, d
    assert d["proposals"], d["trace"]
    (card,) = d["proposals"]
    assert card["preview"]["requirement"]["missing"] == ["6", "2"] and card["preview"]["quantity"] == "4"
    assert card["preview"]["stock"]["on_hand"][0] == card["preview"]["stock"]["on_hand"][1]

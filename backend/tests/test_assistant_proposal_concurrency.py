"""Confirming assistant proposals concurrently (v0.5.0 CP3, ADR-005 §9; lock order in projects/locks.py).

As in test_task_concurrency: one operation is held inside its transaction after it has taken its locks, the other
starts in a thread with its own connection, PostgreSQL must show it waiting for a lock, and only then is the first
released. Each test therefore proves that the two operations overlapped on the intended lock, not that they ran one
after the other by chance.
"""

from __future__ import annotations

import pytest
from django.utils import timezone

from assistant import proposals
from assistant.handles import Handles
from assistant.models import AiProposal, AiRun
from assistant.tools import RunContext
from logistics import services as logistics_services
from logistics.models import InventoryTxn
from projects import members
from projects.models import Project, ProjectMembership
from tasks import services as task_services
from tasks.models import Task, TaskEvent

from .ifc_edits import WALL_EAST
from .logistics_helpers import balance, consistent, held, requirement
from .logistics_helpers import task as new_task
from .test_task_concurrency import code, in_thread, pause_in, race, wait_for_a_blocked_session

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def px(lx, settings):
    settings.AI_ENABLED, settings.AI_PROVIDER = True, "fake"
    Project.objects.filter(pk=lx.project.pk).update(ai_mode=Project.AiMode.LOCAL)
    return lx


def run_ctx(site, user) -> RunContext:
    project = Project.objects.get(pk=site.project.pk)
    role = ProjectMembership.objects.get(project=project, user=user).role
    run = AiRun.objects.create(user=user, project=project, role=role, provider="fake", model="scripted",
                               prompt_version="test", language="en")  # fmt: skip
    return RunContext(user, project, role, Handles(), timezone.localdate(), run_id=run.pk, operations=True)


def propose(site, user, name, **args) -> AiProposal:
    ctx = run_ctx(site, user)
    for key in ("task",):
        if key in args:
            args[key] = ctx.handles.handle("T", args[key].pk)
    result = getattr(proposals, name)(ctx, args)
    assert result.status == "proposed", result.data
    return AiProposal.objects.get(pk=ctx.proposals[-1])


def state(p) -> tuple[str, str]:
    p.refresh_from_db()
    return p.state, p.failure_code


def test_two_confirmations_of_one_update_execute_it_once(px, monkeypatch):
    t = new_task(px, "Hang door")
    p = propose(px, px.maria, "prepare_update_task", task=t, priority="high")
    r1, r2 = race(monkeypatch, task_services, "event",
                  lambda: proposals.confirm(px.maria, p.pk), lambda: proposals.confirm(px.maria, p.pk))  # fmt: skip
    assert code(r1) == code(r2) == "ok"
    assert (r1["value"][1], r2["value"][1]) == (True, False)  # executed now, then the committed result
    assert r1["value"][0]["result"] == r2["value"][0]["result"]
    t.refresh_from_db()
    assert (t.priority, t.row_version) == ("high", 2)
    assert TaskEvent.objects.filter(ai_proposal=p.pk).count() == 1 and state(p) == ("confirmed", "")


def test_two_confirmations_of_one_reservation_post_one_ledger_row(px, monkeypatch):
    t = new_task(px, "Hang door")
    req = requirement(px, t, px.hinge, "3")
    p = propose(px, px.lena, "prepare_reservation", task=t, quantity=2)
    r1, r2 = race(monkeypatch, logistics_services, "insert_txn",
                  lambda: proposals.confirm(px.lena, p.pk), lambda: proposals.confirm(px.lena, p.pk))  # fmt: skip
    assert code(r1) == code(r2) == "ok" and (r1["value"][1], r2["value"][1]) == (True, False)
    assert InventoryTxn.objects.filter(kind="reserve", ai_proposal=p.pk).count() == 1
    assert balance(px.hinge) == ("4", "2", "0") and held(req) == ("2", "0") and consistent()


def test_a_confirmation_and_a_rejection_race_and_one_decision_wins(px, monkeypatch):
    t = new_task(px, "Hang door")
    p = propose(px, px.maria, "prepare_update_task", task=t, priority="high")
    r1, r2 = race(monkeypatch, task_services, "event",
                  lambda: proposals.confirm(px.maria, p.pk), lambda: proposals.reject(px.maria, p.pk))  # fmt: skip
    assert code(r1) == "ok" and code(r2) == "proposal_confirmed"  # the rejection waited and saw the decision
    assert state(p) == ("confirmed", "")


def test_two_proposals_on_one_task_the_second_is_stale(px, monkeypatch):
    """Different proposals (two users) on the same task: the second waits for the task lock, then fails as stale
    on the committed row version; it never overwrites the first."""
    t = new_task(px, "Hang door")
    a = propose(px, px.maria, "prepare_update_task", task=t, priority="high")
    b = propose(px, px.owner, "prepare_update_task", task=t, priority="low", title="Hang the door")
    r1, r2 = race(monkeypatch, task_services, "event",
                  lambda: proposals.confirm(px.maria, a.pk), lambda: proposals.confirm(px.owner, b.pk))  # fmt: skip
    assert code(r1) == "ok" and code(r2) == "stale"
    t.refresh_from_db()
    assert (t.priority, t.title, t.row_version) == ("high", "Hang door", 2)
    assert state(a) == ("confirmed", "") and state(b) == ("failed", "stale")
    assert TaskEvent.objects.filter(ai_proposal=b.pk).count() == 0


def test_two_reservations_for_the_last_stock(px, monkeypatch):
    """4 hinges, two proposals of 3 on different tasks: the second waits for the balance lock, then finds 1."""
    r_a = requirement(px, new_task(px, "Hang door"), px.hinge, "3")
    r_b = requirement(px, new_task(px, "Hang door 2", WALL_EAST), px.hinge, "3")
    a = propose(px, px.lena, "prepare_reservation", task=r_a.task, quantity=3)
    b = propose(px, px.owner, "prepare_reservation", task=r_b.task, quantity=3)
    r1, r2 = race(monkeypatch, logistics_services, "insert_txn",
                  lambda: proposals.confirm(px.lena, a.pk), lambda: proposals.confirm(px.owner, b.pk))  # fmt: skip
    assert code(r1) == "ok" and code(r2) == "insufficient_stock"
    assert state(a) == ("confirmed", "") and state(b) == ("failed", "insufficient_stock")
    assert balance(px.hinge) == ("4", "3", "0") and held(r_a) == ("3", "0") and held(r_b) == ("0", "0")
    assert InventoryTxn.objects.filter(kind="reserve").count() == 1 and consistent()


def test_a_role_change_waits_for_a_confirmation_in_progress(px, monkeypatch):
    t = new_task(px, "Hang door")
    p = propose(px, px.maria, "prepare_update_task", task=t, priority="high")
    r1, r2 = race(monkeypatch, task_services, "event",
                  lambda: proposals.confirm(px.maria, p.pk),
                  lambda: members.change_role(px.owner, px.project, px.maria.pk, "logistics"))  # fmt: skip
    assert code(r1) == code(r2) == "ok"
    assert state(p) == ("confirmed", "")  # decided under the role the user had when they clicked
    assert ProjectMembership.objects.get(project=px.project, user=px.maria).role == "logistics"


def test_a_confirmation_waits_for_a_role_change_in_progress(px, monkeypatch):
    t = new_task(px, "Hang door")
    p = propose(px, px.maria, "prepare_update_task", task=t, priority="high")
    r1, r2 = race(monkeypatch, members, "_member",
                  lambda: members.change_role(px.owner, px.project, px.maria.pk, "logistics"),
                  lambda: proposals.confirm(px.maria, p.pk))  # fmt: skip
    assert code(r1) == "ok" and code(r2) == "access_changed"
    assert state(p) == ("failed", "access_changed")
    t.refresh_from_db()
    assert (t.priority, t.row_version) == ("normal", 1)


def test_a_confirmation_waits_for_a_removal_in_progress(px, monkeypatch):
    t = new_task(px, "Hang door", assignee=px.wendy)
    p = propose(px, px.wendy, "prepare_update_task", task=t, status="in_progress")
    r1, r2 = race(monkeypatch, members, "_member",
                  lambda: members.remove_member(px.owner, px.project, px.wendy.pk),
                  lambda: proposals.confirm(px.wendy, p.pk))  # fmt: skip
    assert code(r1) == "ok" and code(r2) == "not_found"
    assert state(p) == ("failed", "access_changed")
    t.refresh_from_db()
    assert (t.status, t.assignee) == ("not_started", None)  # unassigned by the removal, not started by the proposal


def test_the_pending_limit_holds_under_concurrent_proposals(px, monkeypatch, settings):
    """Two runs of the same user propose at once with one slot left: the advisory lock serializes the count."""
    settings.AI_MAX_PENDING_PROPOSALS = 1
    t = new_task(px, "Hang door")
    contexts = [run_ctx(px, px.maria), run_ctx(px, px.maria)]
    handles = [c.handles.handle("T", t.pk) for c in contexts]
    paused, release = pause_in(monkeypatch, proposals, "lifetime")  # inside the locked section, before the insert
    t1, r1 = in_thread(lambda: proposals.prepare_update_task(contexts[0], {"task": handles[0], "priority": "high"}))
    assert paused.wait(30), r1
    t2, r2 = in_thread(lambda: proposals.prepare_update_task(contexts[1], {"task": handles[1], "priority": "low"}))
    wait_for_a_blocked_session()
    release.set()
    t1.join(60)
    t2.join(60)
    assert r1["value"].status == "proposed"
    assert (r2["value"].status, r2["value"].data["reason"]) == ("refused", "pending_limit")
    assert AiProposal.objects.filter(state="pending").count() == 1
    assert Task.objects.get(pk=t.pk).priority == "normal"

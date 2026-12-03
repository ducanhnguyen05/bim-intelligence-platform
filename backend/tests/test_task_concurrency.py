"""Concurrent task, membership, identity and ingestion operations (ADR-003 lock order).

Each test holds one operation inside its transaction (after it has taken its locks), starts the other in a
thread with its own connection, waits until PostgreSQL shows that one blocked on a lock, then releases the
first. The second must then decide on the committed state.
"""

from __future__ import annotations

import threading
import time

import pytest
from django.db import connection, connections

from bim import ingest as ingest_module
from bim import review
from bim.ingest import ingest
from bim.models import BimObject
from projects import members
from projects.models import ProjectMembership
from tasks import services
from tasks.models import Task, TaskEvent

from .ifc_edits import WALL_SOUTH, demo_bytes, revised_demo
from .test_review_findings import reassigned_wall_south, upload

pytestmark = pytest.mark.django_db(transaction=True)
NOTE = "Checked on site: this is still the south wall."


def in_thread(fn):
    result = {}

    def run():
        try:
            result["value"] = fn()
        except BaseException as e:  # noqa: BLE001 - reported by the test
            result["error"] = e
        finally:
            connections.close_all()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, result


def wait_for_a_blocked_session(timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with connection.cursor() as c:
            c.execute("SELECT count(*) FROM pg_locks WHERE NOT granted")
            if c.fetchone()[0]:
                return
        time.sleep(0.02)
    raise AssertionError("no session is waiting for a lock")


def pause_in(monkeypatch, module, name):
    """Make the first call of module.name stop until released (the caller's transaction keeps its locks)."""
    paused, release = threading.Event(), threading.Event()
    original = getattr(module, name)
    calls = {"n": 0}

    def wrapper(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            paused.set()
            assert release.wait(30)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, wrapper)
    return paused, release


def race(monkeypatch, module, name, first, second):
    """Run first() until it reaches module.name, then second() until it blocks, then let both finish."""
    paused, release = pause_in(monkeypatch, module, name)
    t1, r1 = in_thread(first)
    assert paused.wait(30), r1
    t2, r2 = in_thread(second)
    wait_for_a_blocked_session()
    release.set()
    t1.join(60)
    t2.join(60)
    assert not t1.is_alive() and not t2.is_alive()
    return r1, r2


def new_task(site, assignee=None) -> Task:
    return services.create_task(
        site.maria, site.project, version_id=site.v1.pk, global_id=WALL_SOUTH, title="Plaster",
        assignee_id=(assignee or site.wendy).pk,
    )  # fmt: skip


def code(result):
    e = result.get("error")
    return getattr(e, "code", type(e).__name__) if e else "ok"


def test_task_creation_waits_for_an_ingestion_that_flags_the_element(site, monkeypatch):
    """An older version finishing late does not change the current version but flags Wall South; a task
    creation that started while it was being stored must see the flag."""
    older = upload(site.model, site.owner, reassigned_wall_south(site.tmp))  # v2: duplicates Wall South
    newer = ingest(upload(site.model, site.owner, demo_bytes() + b"\n").pk)  # v3 is current
    BimObject.objects.filter(global_id=WALL_SOUTH).update(needs_review=False)
    r1, r2 = race(
        monkeypatch, ingest_module, "duplicated_global_ids",
        lambda: ingest(older.pk),
        lambda: services.create_task(site.maria, site.project, version_id=newer.pk, global_id=WALL_SOUTH,
                                     title="Plaster"),
    )  # fmt: skip
    assert code(r1) == "ok"
    assert code(r2) == "element_needs_review"
    assert not Task.objects.exists()


def test_task_creation_waits_for_an_ingestion_that_changes_the_current_version(site, monkeypatch):
    revised = upload(site.model, site.owner, revised_demo(site.tmp))
    r1, r2 = race(
        monkeypatch, ingest_module, "duplicated_global_ids",
        lambda: ingest(revised.pk),
        lambda: new_task(site),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "not_current_version")


def test_confirmation_waits_for_a_new_version_and_is_then_refused(site, monkeypatch):
    ingest(upload(site.model, site.owner, reassigned_wall_south(site.tmp)).pk)
    v3 = ingest(upload(site.model, site.owner, demo_bytes() + b"\n").pk)
    v4 = upload(site.model, site.owner, demo_bytes() + b"\n\n")
    r1, r2 = race(
        monkeypatch, ingest_module, "duplicated_global_ids",
        lambda: ingest(v4.pk),
        lambda: review.confirm_identity(site.maria, site.model, WALL_SOUTH, str(v3.pk), NOTE),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "version_changed")
    assert BimObject.objects.get(global_id=WALL_SOUTH).needs_review


def test_reassignment_waits_for_the_removal_of_its_new_assignee(site, monkeypatch):
    task = new_task(site)
    r1, r2 = race(
        monkeypatch, members, "unassign_open_tasks",
        lambda: members.remove_member(site.owner, site.project, site.walt.pk),
        lambda: services.update_task(site.maria, task.pk, 1, {"assignee_id": site.walt.pk}),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "assignee_not_worker")
    task.refresh_from_db()
    assert task.assignee == site.wendy


def test_a_status_update_waits_for_the_removal_of_its_worker(site, monkeypatch):
    task = new_task(site)
    r1, r2 = race(
        monkeypatch, members, "unassign_open_tasks",
        lambda: members.remove_member(site.owner, site.project, site.wendy.pk),
        lambda: services.change_status(site.wendy, task.pk, 1, "in_progress"),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "Http404")
    task.refresh_from_db()
    assert (task.assignee, task.status) == (None, "not_started")


def test_two_status_updates_from_the_same_row_version(site, monkeypatch):
    task = new_task(site)
    r1, r2 = race(
        monkeypatch, services, "event",
        lambda: services.change_status(site.wendy, task.pk, 1, "in_progress"),
        lambda: services.change_status(site.maria, task.pk, 1, "blocked", "Scaffold missing"),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "stale")
    task.refresh_from_db()
    assert (task.status, task.row_version) == ("in_progress", 2)
    assert TaskEvent.objects.filter(task=task, kind="status").count() == 1


def test_two_concurrent_owner_demotions_leave_one_owner(site, monkeypatch):
    """Two owners; one request demotes each. Unserialized, both would see two owners and both would pass."""
    ProjectMembership.objects.filter(user=site.maria).update(role="owner")
    r1, r2 = race(
        monkeypatch, members, "_is_last_owner",
        lambda: members.change_role(site.owner, site.project, site.maria.pk, "manager"),
        lambda: members.change_role(site.owner, site.project, site.owner.pk, "manager"),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "last_owner")
    owners = ProjectMembership.objects.filter(project=site.project, role="owner")
    assert list(owners.values_list("user__username", flat=True)) == ["alice"]


def test_a_status_update_waits_for_a_reassignment_and_the_previous_worker_gets_404(site, monkeypatch):
    task = new_task(site)
    r1, r2 = race(
        monkeypatch, services, "event",
        lambda: services.update_task(site.maria, task.pk, 1, {"assignee_id": site.walt.pk}),
        lambda: services.change_status(site.wendy, task.pk, 1, "completed"),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "Http404")  # not a 409 with the task: wendy must not see it any more
    task.refresh_from_db()
    assert (task.assignee, task.status) == (site.walt, "not_started")

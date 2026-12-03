"""Tasks on BIM objects (v0.3.0, ADR-003): lifecycle, history and its privacy, read models, database guards."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.db import IntegrityError, connection, transaction
from django.test import Client

from bim.ingest import ingest
from bim.models import BimObject
from tasks.models import Task, TaskEvent
from tasks.read import PRECEDENCE, aggregate

from .ifc_edits import COLUMN, WALL_EAST, WALL_SOUTH, demo_bytes, revised_demo
from .test_review_findings import reassigned_wall_south, upload

pytestmark = pytest.mark.django_db


def client(user) -> Client:
    c = Client()
    c.force_login(user)
    return c


def create(site, by=None, global_id=WALL_SOUTH, version=None, **body):
    body = {"version_id": str((version or site.v1).pk), "global_id": global_id, "title": "Plaster", **body}
    return client(by or site.maria).post(
        f"/api/projects/{site.project.pk}/tasks/", body, content_type="application/json"
    )


def task_for(site, assignee=None, **body) -> dict:
    r = create(site, assignee_id=(assignee or site.wendy).pk, **body)
    assert r.status_code == 201, r.json()
    return r.json()


def set_status(user, task, status, comment="", row_version=None):
    body = {"row_version": row_version or task["row_version"], "status": status, "comment": comment}
    return client(user).post(f"/api/tasks/{task['id']}/status/", body, content_type="application/json")


def patch(user, task, **body):
    body = {"row_version": task["row_version"], **body}
    return client(user).patch(f"/api/tasks/{task['id']}/", body, content_type="application/json")


# --- creation ---------------------------------------------------------------------------------------------------


def test_a_manager_creates_a_task_on_an_element_and_it_is_recorded(site):
    t = task_for(site, instructions="Two coats.", deadline="2030-01-31", priority="high")
    assert t["status"] == "not_started" and t["row_version"] == 1
    assert t["assignee"] == {"id": site.wendy.pk, "username": "wendy"}
    assert t["element"]["global_id"] == WALL_SOUTH and t["element"]["name"] == "Wall South"
    assert t["element"]["storey"] and t["element"]["status"] == "active"
    assert t["model"]["name"] == site.model.name and t["created_on_version"] == str(site.v1.pk)
    assert [e["kind"] for e in t["history"]] == ["created"]
    assert t["history"][0]["actor"] == "maria"
    assert t["history"][0]["changes"]["assignee"] == [None, {"id": site.wendy.pk, "username": "wendy"}]
    assert Task.objects.get(pk=t["id"]).bim_object == BimObject.objects.get(model=site.model, global_id=WALL_SOUTH)


def test_several_tasks_can_point_at_one_element(site):
    task_for(site)
    task_for(site, assignee=site.walt, title="Paint")
    assert Task.objects.filter(bim_object__global_id=WALL_SOUTH).count() == 2


@pytest.mark.parametrize("who", ["owner", "maria", "carol"])
def test_tasks_can_only_be_assigned_to_workers(site, who):
    r = create(site, assignee_id=getattr(site, who).pk)
    assert (r.status_code, r.json()["code"]) == (400, "assignee_not_worker")


def test_an_unassigned_task_can_be_created(site):
    assert create(site).json()["assignee"] is None


def test_a_task_cannot_be_created_on_an_element_that_is_not_in_the_version(site):
    r = create(site, global_id="0000000000000000000000")
    assert (r.status_code, r.json()["code"]) == (404, "element_not_found")


def test_a_task_cannot_be_created_from_a_historical_version(site):
    ingest(upload(site.model, site.owner, revised_demo(site.tmp)).pk)
    r = create(site, version=site.v1)
    assert (r.status_code, r.json()["code"]) == (409, "not_current_version")


def test_a_task_cannot_be_created_on_an_element_whose_identity_needs_review(site):
    v2 = ingest(upload(site.model, site.owner, reassigned_wall_south(site.tmp)).pk)
    r = create(site, version=v2, assignee_id=site.wendy.pk)
    assert (r.status_code, r.json()["code"]) == (409, "element_needs_review")


def test_a_version_of_another_project_is_refused(site, make_project, bob):
    from projects.models import IfcModel

    other_model = IfcModel.objects.create(project=make_project(bob, "Other"), name="Other", created_by=bob)
    other = ingest(upload(other_model, bob, demo_bytes()).pk)
    r = create(site, version=other)
    assert (r.status_code, r.json()["code"]) == (404, "version_not_found")


@pytest.mark.parametrize(
    "body",
    [
        {"title": ""},
        {"title": 5},
        {"title": "x" * 201},
        {"title": "a\x00b"},
        {"global_id": None},
        {"version_id": "not-an-id"},
        {"assignee_id": "5"},
        {"assignee_id": True},
        {"deadline": "31.12.2030"},
        {"deadline": 20301231},
        {"priority": "urgent"},
        {"instructions": ["x"]},
    ],
)
def test_malformed_task_bodies_are_400(site, body):
    assert create(site, **body).status_code == 400


def test_a_non_object_body_is_400(site):
    r = client(site.maria).post(f"/api/projects/{site.project.pk}/tasks/", [1], content_type="application/json")
    assert r.status_code == 400


# --- status lifecycle -----------------------------------------------------------------------------------------

ALLOWED = {
    ("not_started", "in_progress"), ("not_started", "blocked"), ("not_started", "completed"),
    ("in_progress", "not_started"), ("in_progress", "blocked"), ("in_progress", "completed"),
    ("blocked", "in_progress"), ("blocked", "not_started"), ("blocked", "completed"),
    ("completed", "in_progress"), ("completed", "not_started"),
}  # fmt: skip
STATUSES = ["not_started", "in_progress", "blocked", "completed"]


def put_in(site, task, status) -> dict:
    if status == "not_started":
        return task
    r = set_status(site.maria, task, status, comment="Setting up the test")
    assert r.status_code == 200, r.json()
    return r.json()


@pytest.mark.parametrize(("start", "target"), [(a, b) for a in STATUSES for b in STATUSES])
def test_every_transition(site, start, target):
    task = put_in(site, task_for(site), start)
    r = set_status(site.wendy, task, target, comment="A reason that explains it")
    if start == target:
        assert (r.status_code, r.json()["code"]) == (400, "no_change")
    elif (start, target) in ALLOWED:
        assert r.status_code == 200, r.json()
        assert r.json()["status"] == target and r.json()["row_version"] == task["row_version"] + 1
    else:  # pragma: no cover - every distinct pair is allowed today; kept so a stricter table is tested too
        assert (r.status_code, r.json()["code"]) == (400, "invalid_transition")


def test_blocking_and_reopening_need_a_comment(site):
    task = task_for(site)
    r = set_status(site.wendy, task, "blocked", comment="   ")
    assert (r.status_code, r.json()["code"]) == (400, "comment_required")
    done = set_status(site.wendy, task, "completed").json()  # completing needs no comment
    r = set_status(site.wendy, done, "in_progress")
    assert (r.status_code, r.json()["code"]) == (400, "comment_required")
    r = set_status(site.wendy, done, "in_progress", comment="Crack found after drying")
    assert r.status_code == 200
    assert r.json()["history"][-1]["comment"] == "Crack found after drying"


def test_completed_at_is_set_on_completion_and_cleared_on_reopening(site):
    task = task_for(site)
    done = set_status(site.wendy, task, "completed").json()
    assert done["completed_at"]
    reopened = set_status(site.wendy, done, "not_started", comment="Wrong wall, redo").json()
    assert reopened["completed_at"] is None


def test_an_unknown_status_is_400(site):
    task = task_for(site)
    assert set_status(site.wendy, task, "done").status_code == 400


def test_a_stale_row_version_is_409_with_the_current_task(site):
    task = task_for(site)
    assert set_status(site.wendy, task, "in_progress").status_code == 200
    r = set_status(site.maria, task, "blocked", comment="Scaffold missing")  # still row_version 1
    assert (r.status_code, r.json()["code"]) == (409, "stale")
    assert r.json()["task"]["status"] == "in_progress" and r.json()["task"]["row_version"] == 2
    r = patch(site.maria, task, title="Other")
    assert (r.status_code, r.json()["code"]) == (409, "stale")


def test_row_version_is_required(site):
    task = task_for(site)
    r = client(site.wendy).post(
        f"/api/tasks/{task['id']}/status/", {"status": "in_progress"}, content_type="application/json"
    )
    assert r.status_code == 400


def test_every_change_writes_one_event(site):
    task = task_for(site)
    task = patch(site.maria, task, title="Plaster twice", priority="high", deadline="2030-02-01").json()
    task = patch(site.maria, task, assignee_id=site.walt.pk).json()
    set_status(site.walt, task, "in_progress")
    task = client(site.maria).get(f"/api/tasks/{task['id']}/").json()
    kinds = [e["kind"] for e in task["history"]]
    assert kinds == ["created", "edit", "assignment", "status"]
    edit = task["history"][1]["changes"]
    assert edit == {
        "title": ["Plaster", "Plaster twice"],
        "priority": ["normal", "high"],
        "deadline": [None, "2030-02-01"],
    }
    assert task["history"][2]["changes"]["assignee"] == [
        {"id": site.wendy.pk, "username": "wendy"},
        {"id": site.walt.pk, "username": "walt"},
    ]
    assert TaskEvent.objects.filter(task_id=task["id"]).count() == 4


def test_a_patch_that_changes_nothing_keeps_the_row_version(site):
    task = task_for(site)
    r = patch(site.maria, task, title="Plaster")
    assert r.status_code == 200 and r.json()["row_version"] == 1 and len(r.json()["history"]) == 1


# --- who sees what ----------------------------------------------------------------------------------------------


def test_a_worker_sees_and_changes_only_their_own_tasks(site):
    mine = task_for(site)
    theirs = task_for(site, assignee=site.walt, global_id=WALL_EAST)
    c = client(site.wendy)
    listed = c.get(f"/api/projects/{site.project.pk}/tasks/?assignee={site.walt.pk}").json()
    assert [t["id"] for t in listed["results"]] == [mine["id"]]  # the assignee filter cannot widen the list
    assert c.get(f"/api/tasks/{theirs['id']}/").status_code == 404
    assert set_status(site.wendy, theirs, "in_progress").status_code == 404
    assert patch(site.wendy, mine, title="Mine now").status_code == 403
    assert c.get(f"/api/projects/{site.project.pk}/tasks/summary/").status_code == 403
    assert c.get(f"/api/versions/{site.v1.pk}/task-overlay/?scope=project").status_code == 403


def test_a_viewer_has_no_task_access(site):
    task = task_for(site)
    c = client(site.carol)
    assert c.get(f"/api/projects/{site.project.pk}/tasks/").status_code == 403
    assert c.get(f"/api/tasks/{task['id']}/").status_code == 403


def test_after_reassignment_the_previous_worker_gets_404(site):
    task = task_for(site)
    set_status(site.wendy, task, "blocked", comment="Wendy's private note about the wall")
    task = client(site.maria).get(f"/api/tasks/{task['id']}/").json()
    patch(site.maria, task, assignee_id=site.walt.pk)
    assert client(site.wendy).get(f"/api/tasks/{task['id']}/").status_code == 404
    listed = client(site.wendy).get(f"/api/projects/{site.project.pk}/tasks/").json()
    assert listed["count"] == 0


def test_a_new_assignee_sees_history_from_their_assignment_without_the_previous_assignee(site):
    task = task_for(site)
    task = set_status(site.wendy, task, "blocked", comment="Wendy's private note about the wall").json()
    task = patch(site.maria, task, assignee_id=site.walt.pk).json()
    task = patch(site.maria, task, instructions="Use the new scaffold.").json()
    seen = client(site.walt).get(f"/api/tasks/{task['id']}/").json()
    assert [e["kind"] for e in seen["history"]] == ["assignment", "edit"]
    assert seen["earlier_events"] == 2
    assert seen["history"][0]["changes"]["assignee"] == [{"redacted": True}, {"id": site.walt.pk, "username": "walt"}]
    assert "wendy" not in str(seen) and "private note" not in str(seen)
    assert seen["created_by"] is None
    full = client(site.maria).get(f"/api/tasks/{task['id']}/").json()
    assert len(full["history"]) == 4 and full["earlier_events"] == 0 and "wendy" in str(full["history"])


def test_a_worker_assigned_twice_sees_events_from_the_latest_assignment(site):
    task = task_for(site)
    task = patch(site.maria, task, assignee_id=site.walt.pk).json()
    task = set_status(site.walt, task, "in_progress").json()
    task = patch(site.maria, task, assignee_id=site.wendy.pk).json()
    seen = client(site.wendy).get(f"/api/tasks/{task['id']}/").json()
    assert [e["kind"] for e in seen["history"]] == ["assignment"] and seen["earlier_events"] == 3
    assert "walt" not in str(seen)


# --- edit and reassignment rules ---------------------------------------------------------------------------------


def test_status_updates_stay_possible_but_reassignment_is_refused_when_the_element_needs_review(site):
    task = task_for(site)
    ingest(upload(site.model, site.owner, reassigned_wall_south(site.tmp)).pk)
    r = set_status(site.wendy, task, "in_progress")
    assert r.status_code == 200
    task = r.json()
    assert task["element"]["needs_review"] is True
    r = patch(site.maria, task, assignee_id=site.walt.pk)
    assert (r.status_code, r.json()["code"]) == (409, "element_needs_review")
    r = patch(site.maria, task, assignee_id=None)  # taking work away from a doubtful element is allowed
    assert r.status_code == 200 and r.json()["assignee"] is None


def test_a_task_on_a_removed_element_is_kept_and_reports_status(site):
    task = task_for(site, global_id=WALL_EAST)
    ingest(upload(site.model, site.owner, revised_demo(site.tmp)).pk)  # Wall East deleted
    r = set_status(site.wendy, task, "completed")
    assert r.status_code == 200
    element = r.json()["element"]
    assert element["status"] == "removed" and element["name"] == "Wall East"  # from the last version it was in
    r = patch(site.maria, r.json(), assignee_id=site.walt.pk)
    assert (r.status_code, r.json()["code"]) == (409, "element_removed")


# --- read models ------------------------------------------------------------------------------------------------


def test_the_summary_with_no_tasks(site):
    s = client(site.maria).get(f"/api/projects/{site.project.pk}/tasks/summary/").json()
    assert s["total"] == 0 and s["completion_pct"] is None and s["verified_completion_pct"] is None
    assert s["by_status"] == dict.fromkeys(STATUSES, 0)


def test_the_summary_separates_reported_from_verified_progress(site):
    past = (date.today() - timedelta(days=3)).isoformat()
    a = task_for(site, deadline=past)  # Wall South: will need review
    b = task_for(site, global_id=WALL_EAST)
    task_for(site, global_id=COLUMN, deadline=past)
    create(site, global_id=COLUMN, title="Unassigned")
    set_status(site.wendy, a, "completed")
    set_status(site.wendy, b, "completed")
    v2 = ingest(upload(site.model, site.owner, reassigned_wall_south(site.tmp)).pk)
    assert v2.status.startswith("ready")
    s = client(site.owner).get(f"/api/projects/{site.project.pk}/tasks/summary/").json()
    assert s["total"] == 4 and s["by_status"]["completed"] == 2
    assert s["completion_pct"] == 50.0
    assert s["verified_completion_pct"] == round(100 * 1 / 3, 1)  # Wall South's task is not verifiable
    assert (s["unverified_completed"], s["unverified_open"]) == (1, 0)
    assert s["overdue"] == 1  # the completed overdue task does not count
    assert s["unassigned"] == 1
    assert s["needs_attention"]["needs_review"] == 1


def test_a_task_without_a_deadline_is_never_overdue(site):
    task_for(site)
    s = client(site.maria).get(f"/api/projects/{site.project.pk}/tasks/summary/").json()
    assert s["overdue"] == 0


def test_the_worker_summary_counts_only_their_tasks(site):
    soon = (date.today() + timedelta(days=2)).isoformat()
    task_for(site, deadline=soon)
    task_for(site, assignee=site.walt, global_id=WALL_EAST)
    s = client(site.wendy).get(f"/api/projects/{site.project.pk}/tasks/mine/summary/").json()
    assert s["total"] == 1 and s["next_deadlines"][0]["deadline"] == soon
    assert client(site.maria).get(f"/api/projects/{site.project.pk}/tasks/mine/summary/").status_code == 403


def test_list_filters(site):
    past = (date.today() - timedelta(days=1)).isoformat()
    a = task_for(site, priority="high", deadline=past)
    b = task_for(site, assignee=site.walt, global_id=WALL_EAST, deadline="2031-06-01")
    c = create(site, global_id=COLUMN, title="Nobody").json()
    set_status(site.walt, b, "in_progress")
    base = f"/api/projects/{site.project.pk}/tasks/"
    m = client(site.maria)

    def ids(query):
        r = m.get(base + query)
        assert r.status_code == 200, r.json()
        return {t["id"] for t in r.json()["results"]}

    assert ids("") == {a["id"], b["id"], c["id"]}
    assert ids("?status=in_progress") == {b["id"]}
    assert ids("?status=not_started,in_progress") == {a["id"], b["id"], c["id"]}
    assert ids(f"?assignee={site.walt.pk}") == {b["id"]}
    assert ids("?assignee=none") == {c["id"]}
    assert ids("?priority=high") == {a["id"]}
    assert ids("?overdue=1") == {a["id"]}
    assert ids("?deadline_after=2031-01-01") == {b["id"]}
    assert ids("?deadline_before=2031-01-01") == {a["id"]}
    assert ids(f"?model={site.model.pk}") == {a["id"], b["id"], c["id"]}
    assert ids(f"?global_id={COLUMN}") == {c["id"]}
    storey = a["element"]["storey"]
    assert a["id"] in ids(f"?storey={storey}") and ids("?storey=Nowhere") == set()
    for bad in ("?status=done", "?priority=x", "?assignee=me", "?model=1", "?deadline_before=x", "?storey=a%00b"):
        assert m.get(base + bad).status_code == 400, bad


def test_the_storey_filter_uses_the_current_version(site):
    task = task_for(site, global_id=WALL_EAST)
    ingest(upload(site.model, site.owner, revised_demo(site.tmp)).pk)  # Wall East no longer in the current version
    r = client(site.maria).get(f"/api/projects/{site.project.pk}/tasks/?storey={task['element']['storey']}")
    assert r.json()["count"] == 0


# --- 3D overlay -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("statuses", "shown"),
    [
        (["completed"], "completed"),
        (["completed", "completed"], "completed"),
        (["completed", "not_started"], "not_started"),
        (["not_started", "in_progress"], "in_progress"),
        (["completed", "in_progress", "blocked"], "blocked"),
        (["blocked"], "blocked"),
    ],
)
def test_overlay_precedence(statuses, shown):
    assert aggregate(statuses) == shown
    assert PRECEDENCE == ("blocked", "in_progress", "not_started", "completed")


def test_the_overlay_per_scope(site):
    a = task_for(site)
    task_for(site, assignee=site.walt, title="Second on the wall")
    b = task_for(site, assignee=site.walt, global_id=WALL_EAST)
    set_status(site.walt, b, "blocked", comment="No access to the east side")
    set_status(site.wendy, a, "completed")
    url = f"/api/versions/{site.v1.pk}/task-overlay/"
    project = client(site.maria).get(url + "?scope=project").json()
    assert project["available"] is True
    assert {e["global_id"]: e["status"] for e in project["elements"]} == {
        WALL_SOUTH: "not_started",
        WALL_EAST: "blocked",
    }
    south = next(e for e in project["elements"] if e["global_id"] == WALL_SOUTH)
    assert south["counts"] == {"not_started": 1, "completed": 1} and len(south["task_ids"]) == 2
    mine = client(site.wendy).get(url + "?scope=mine").json()
    assert mine["elements"] == [{"global_id": WALL_SOUTH, "status": "completed", "counts": {"completed": 1},
                                 "task_ids": [a["id"]]}]  # fmt: skip
    assert client(site.maria).get(url + "?scope=mine").status_code == 403
    assert client(site.maria).get(url).status_code == 400


def test_the_overlay_is_unavailable_on_historical_versions(site):
    task_for(site)
    ingest(upload(site.model, site.owner, revised_demo(site.tmp)).pk)
    r = client(site.maria).get(f"/api/versions/{site.v1.pk}/task-overlay/?scope=project").json()
    assert r["available"] is False and r["reason"] == "historical_version" and r["elements"] == []


def test_the_overlay_suppresses_doubtful_elements_and_lists_removed_ones(site):
    task_for(site)  # Wall South
    task_for(site, global_id=WALL_EAST)
    v2 = ingest(upload(site.model, site.owner, revised_demo(site.tmp)).pk)  # Wall East removed
    BimObject.objects.filter(global_id=WALL_SOUTH).update(needs_review=True)
    r = client(site.maria).get(f"/api/versions/{v2.pk}/task-overlay/?scope=project").json()
    assert r["elements"] == []
    assert [(e["global_id"], e["reason"]) for e in r["suppressed"]] == [(WALL_SOUTH, "needs_review")]
    assert [e["global_id"] for e in r["removed"]] == [WALL_EAST]


# --- database guards ------------------------------------------------------------------------------------------


def raw(sql, params):
    with transaction.atomic(), connection.cursor() as c:
        c.execute(sql, params)


def test_the_database_refuses_a_task_on_another_projects_element(site, make_project, bob):
    other = make_project(bob, "Other")
    obj = BimObject.objects.get(model=site.model, global_id=WALL_SOUTH)
    with pytest.raises(IntegrityError, match="must belong to one model of its project"):
        raw(
            "INSERT INTO task (id, project_id, bim_object_id, created_on_version_id, title, instructions, priority,"
            " status, row_version, created_at, updated_at) VALUES (gen_random_uuid(), %s, %s, %s, 'x', '', 'normal',"
            " 'not_started', 1, now(), now())",
            [other.pk, obj.pk, site.v1.pk],
        )


def test_the_database_keeps_a_tasks_element_project_and_version_fixed(site, make_project, bob):
    task = task_for(site)
    v2 = ingest(upload(site.model, site.owner, revised_demo(site.tmp)).pk)
    other = BimObject.objects.get(model=site.model, global_id=WALL_EAST)
    for column, value in (
        ("bim_object_id", other.pk),
        ("project_id", make_project(bob, "Other").pk),
        ("created_on_version_id", v2.pk),
    ):
        with pytest.raises(IntegrityError, match="cannot change"):
            raw(f"UPDATE task SET {column} = %s WHERE id = %s", [value, task["id"]])  # noqa: S608 - fixed names


def test_the_database_refuses_a_non_worker_assignee(site):
    task = task_for(site)
    with pytest.raises(IntegrityError, match="must be a worker"):
        raw("UPDATE task SET assignee_id = %s WHERE id = %s", [site.maria.pk, task["id"]])


def test_the_database_requires_completed_at_exactly_for_completed_tasks(site):
    task = task_for(site)
    with pytest.raises(IntegrityError, match="task_completed_at_iff_completed"):
        raw("UPDATE task SET status = 'completed' WHERE id = %s", [task["id"]])


def test_task_history_cannot_be_changed(site):
    task = task_for(site)
    with pytest.raises(IntegrityError, match="history cannot be changed"):
        raw("UPDATE task_event SET comment = 'rewritten' WHERE task_id = %s", [task["id"]])


def test_deleting_an_account_keeps_the_history_readable(site):
    task = task_for(site)
    site.maria.delete()
    event = TaskEvent.objects.get(task_id=task["id"])
    assert event.actor_id is None and event.actor_name == "maria"


def test_deleting_a_project_deletes_its_tasks(site):
    task_for(site)
    site.project.delete()
    assert not Task.objects.exists() and not TaskEvent.objects.exists()

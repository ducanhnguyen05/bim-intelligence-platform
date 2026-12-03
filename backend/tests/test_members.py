"""Project roles and membership management (v0.3.0, ADR-003)."""

import pytest
from django.db import IntegrityError, connection

from bim.ingest import ingest
from bim.models import BimObject
from projects.models import ProjectMembership
from tasks.models import Task

from .ifc_edits import WALL_EAST, WALL_SOUTH, demo_bytes
from .test_review_findings import reassigned_wall_south, upload
from .test_tasks import client, create, set_status, task_for

pytestmark = pytest.mark.django_db


def test_the_database_refuses_an_unknown_role(project, bob):
    with pytest.raises(IntegrityError, match="membership_role_valid"), connection.cursor() as c:
        c.execute(
            "INSERT INTO project_membership (project_id, user_id, role, created_at) VALUES (%s, %s, 'admin', now())",
            [project.pk, bob.pk],
        )


@pytest.mark.parametrize("role", ["owner", "manager", "worker", "viewer", "logistics"])
def test_every_role_can_be_stored(project, bob, role):
    ProjectMembership.objects.create(project=project, user=bob, role=role)


# --- members API --------------------------------------------------------------------------------------------------


def members_url(site, user=None):
    base = f"/api/projects/{site.project.pk}/members/"
    return base if user is None else f"{base}{user.pk}/"


def add(site, username, role, by=None):
    return client(by or site.owner).post(
        members_url(site), {"username": username, "role": role}, content_type="application/json"
    )


def change(site, user, role, by=None):
    return client(by or site.owner).patch(members_url(site, user), {"role": role}, content_type="application/json")


def remove(site, user, by=None):
    return client(by or site.owner).delete(members_url(site, user))


def test_the_member_list_with_open_task_counts(site):
    task_for(site)
    done = task_for(site, global_id=WALL_EAST)
    set_status(site.wendy, done, "completed")
    listed = client(site.maria).get(members_url(site)).json()
    assert [(m["username"], m["role"], m["open_task_count"]) for m in listed] == [
        ("alice", "owner", 0), ("carol", "viewer", 0), ("maria", "manager", 0), ("walt", "worker", 0),
        ("wendy", "worker", 1),
    ]  # fmt: skip


def test_an_owner_adds_an_existing_user(site, make_user):
    make_user("newbie")
    r = add(site, "newbie", "worker")
    assert r.status_code == 201 and r.json()["role"] == "worker"
    assert (add(site, "newbie", "viewer").status_code, add(site, "newbie", "viewer").json()["code"]) == (
        409,
        "already_member",
    )
    r = add(site, "nobody-by-this-name", "worker")
    assert (r.status_code, r.json()["code"]) == (404, "user_not_found")
    assert add(site, "newbie", "admin").status_code == 400
    assert add(site, "", "worker").status_code == 400


def test_member_lookups_are_throttled(site, settings, make_user):
    from rest_framework.throttling import ScopedRateThrottle

    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "m"}}
    original = ScopedRateThrottle.THROTTLE_RATES
    ScopedRateThrottle.THROTTLE_RATES = {**original, "members": "2/min"}
    try:
        codes = [add(site, f"guess{i}", "worker").status_code for i in range(3)]
    finally:
        ScopedRateThrottle.THROTTLE_RATES = original
    assert codes == [404, 404, 429]


def test_changing_a_workers_role_unassigns_their_open_tasks_only(site):
    open_task = task_for(site)
    done = task_for(site, global_id=WALL_EAST)
    set_status(site.wendy, done, "completed")
    r = change(site, site.wendy, "viewer")
    assert r.status_code == 200 and r.json()["unassigned_tasks"] == 1
    assert Task.objects.get(pk=open_task["id"]).assignee is None
    assert Task.objects.get(pk=done["id"]).assignee == site.wendy  # kept for the record
    history = client(site.maria).get(f"/api/tasks/{open_task['id']}/").json()["history"]
    assert history[-1]["kind"] == "assignment" and "role changed from worker to viewer" in history[-1]["comment"]
    assert history[-1]["actor"] == "alice"


def test_removing_a_worker_unassigns_their_open_tasks(site):
    task = task_for(site)
    r = remove(site, site.wendy)
    assert r.status_code == 200 and r.json() == {"unassigned_tasks": 1}
    t = Task.objects.get(pk=task["id"])
    assert t.assignee is None and t.row_version == 2
    s = client(site.maria).get(f"/api/projects/{site.project.pk}/tasks/summary/").json()
    assert s["unassigned"] == 1


def test_reopening_a_completed_task_of_a_former_worker_unassigns_it(site):
    task = task_for(site)
    done = set_status(site.wendy, task, "completed").json()
    remove(site, site.wendy)
    r = set_status(site.maria, done, "in_progress", comment="Inspection failed, redo the joint")
    assert r.status_code == 200 and r.json()["assignee"] is None
    assert "no longer a worker" in r.json()["history"][-1]["comment"]


def test_the_last_owner_cannot_leave_or_be_demoted(site, make_user):
    r = change(site, site.owner, "manager")
    assert (r.status_code, r.json()["code"]) == (409, "last_owner")
    r = remove(site, site.owner)
    assert (r.status_code, r.json()["code"]) == (409, "last_owner")
    assert change(site, site.maria, "owner").status_code == 200
    assert change(site, site.owner, "manager", by=site.maria).status_code == 200  # two owners: allowed


def test_any_member_can_leave(site):
    assert remove(site, site.walt, by=site.walt).status_code == 200
    assert remove(site, site.carol, by=site.carol).status_code == 200
    assert remove(site, site.wendy, by=site.maria).status_code == 403  # managers cannot remove others
    assert client(site.walt).get(f"/api/projects/{site.project.pk}/").status_code == 404


def test_an_unknown_member_is_404(site, bob):
    r = change(site, bob, "worker")
    assert (r.status_code, r.json()["code"]) == (404, "member_not_found")


def test_the_project_list_reports_the_role(site):
    roles = {u: client(getattr(site, u)).get("/api/projects/").json()[0]["role"] for u in ("maria", "wendy")}
    assert roles == {"maria": "manager", "wendy": "worker"}


# --- confirming an element's identity ---------------------------------------------------------------------------

NOTE = "Checked on site: this is still the south wall."


def confirm(site, version, global_id=WALL_SOUTH, note=NOTE, by=None):
    return client(by or site.maria).post(
        f"/api/models/{site.model.pk}/objects/{global_id}/confirm-identity/",
        {"version_id": str(version.pk), "note": note},
        content_type="application/json",
    )


@pytest.fixture
def flagged(site):
    """Wall South was duplicated in v2 and is clean again in v3 (still flagged): the reviewable case."""
    v2 = ingest(upload(site.model, site.owner, reassigned_wall_south(site.tmp)).pk)
    v3 = ingest(upload(site.model, site.owner, demo_bytes() + b"\n").pk)
    return v2, v3


def test_confirming_an_identity_is_audited_and_reenables_tasks(site, flagged):
    _, v3 = flagged
    before = BimObject.objects.get(global_id=WALL_SOUTH).review_reasons
    r = confirm(site, v3)
    assert r.status_code == 200, r.json()
    obj = BimObject.objects.get(global_id=WALL_SOUTH)
    assert obj.needs_review is False
    assert obj.review_reasons[: len(before)] == before  # nothing removed
    entry = obj.review_reasons[-1]
    assert (entry["code"], entry["by"], entry["by_id"], entry["version"], entry["note"]) == (
        "reviewed", "maria", site.maria.pk, 3, NOTE,
    )  # fmt: skip
    assert entry["previous_reasons"] == before and entry["at"]
    assert create(site, version=v3, assignee_id=site.wendy.pk).status_code == 201


def test_confirmation_does_not_move_tasks(site, flagged):
    _, v3 = flagged
    old = Task.objects.create(
        project=site.project, bim_object=BimObject.objects.get(global_id=WALL_SOUTH),
        created_on_version=site.v1, title="Earlier",
    )  # fmt: skip
    confirm(site, v3)
    old.refresh_from_db()
    assert old.bim_object.global_id == WALL_SOUTH and old.created_on_version == site.v1


def test_a_confirmation_needs_a_real_note(site, flagged):
    _, v3 = flagged
    for note in ("", "ok", " " * 30, "short note here", None, 5):
        assert confirm(site, v3, note=note).status_code == 400, note
    assert BimObject.objects.get(global_id=WALL_SOUTH).needs_review


def test_a_confirmation_of_an_older_version_is_refused(site, flagged):
    v2, _ = flagged
    r = confirm(site, v2)
    assert (r.status_code, r.json()["code"]) == (409, "version_changed")


def test_a_duplicate_in_the_current_version_cannot_be_confirmed(site):
    v2 = ingest(upload(site.model, site.owner, reassigned_wall_south(site.tmp)).pk)
    r = confirm(site, v2)
    assert (r.status_code, r.json()["code"]) == (409, "duplicate_unresolved")


def test_a_removed_element_cannot_be_confirmed(site):
    from .ifc_edits import revised_demo

    BimObject.objects.filter(global_id=WALL_EAST).update(needs_review=True)
    v2 = ingest(upload(site.model, site.owner, revised_demo(site.tmp)).pk)  # Wall East deleted
    r = confirm(site, v2, global_id=WALL_EAST)
    assert (r.status_code, r.json()["code"]) == (409, "element_removed")


def test_an_element_that_is_not_flagged_cannot_be_confirmed(site):
    r = confirm(site, site.v1)
    assert (r.status_code, r.json()["code"]) == (409, "not_flagged")


def test_workers_and_viewers_cannot_confirm(site, flagged):
    _, v3 = flagged
    assert confirm(site, v3, by=site.wendy).status_code == 403
    assert confirm(site, v3, by=site.carol).status_code == 403
    assert confirm(site, v3, by=site.owner).status_code == 200


def test_a_nul_in_the_global_id_is_404(site):
    r = client(site.maria).post(
        f"/api/models/{site.model.pk}/objects/a%00b/confirm-identity/",
        {"version_id": str(site.v1.pk), "note": NOTE},
        content_type="application/json",
    )
    assert r.status_code == 404

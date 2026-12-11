"""Concurrent service operations (ADR-006, lock order 1, 3, 4a-4e). As in test_task_concurrency: the first operation
stops inside its transaction, the second is seen waiting for a lock, then both finish. No test relies on luck."""

from __future__ import annotations

import uuid

import pytest

from bim import ingest as ingest_module
from bim.ingest import ingest
from projects import members
from projects.models import ProjectMembership
from service import services
from service.models import CompletionRecord, ServiceAsset, ServiceRequest, WorkOrder

from .ifc_edits import COLUMN, WALL_EAST, revised_demo
from .service_helpers import DONE, today
from .test_review_findings import upload
from .test_task_concurrency import code, race

pytestmark = pytest.mark.django_db(transaction=True)


def test_two_registrations_of_one_element(sv, monkeypatch):
    r = race(monkeypatch, services, "event", lambda: sv.register(COLUMN, "C-1"),
             lambda: sv.register(COLUMN, "C-2", user=sv.frank))  # fmt: skip
    assert [code(x) for x in r] == ["ok", "asset_exists"]
    assert ServiceAsset.objects.filter(bim_object__global_id=COLUMN).count() == 1


def test_two_registrations_with_one_code(sv, monkeypatch):
    r = race(monkeypatch, services, "event", lambda: sv.register(COLUMN, "C-1"),
             lambda: sv.register(WALL_EAST, "C-1", user=sv.frank))  # fmt: skip
    assert [code(x) for x in r] == ["ok", "code_exists"]


def test_two_bulk_registrations_in_opposite_order(sv, monkeypatch):
    items = [{"global_id": g, "code": c, "name": c} for g, c in ((COLUMN, "C-1"), (WALL_EAST, "E-1"))]
    bulk = lambda user, rows: lambda: services.register_assets(user, sv.project, sv.v1.pk, rows)  # noqa: E731
    r = race(monkeypatch, services, "event", bulk(sv.fiona, items), bulk(sv.frank, items[::-1]))
    assert [code(x) for x in r] == ["ok", "items_refused"]  # no deadlock, and nothing registered twice
    assert ServiceAsset.objects.count() == 3


def test_registration_waits_for_an_ingestion(sv, monkeypatch):
    revised = upload(sv.model, sv.owner, revised_demo(sv.tmp))
    r = race(monkeypatch, ingest_module, "duplicated_global_ids", lambda: ingest(revised.pk),
             lambda: sv.register(WALL_EAST, "E-1"))  # fmt: skip
    assert [code(x) for x in r] == ["ok", "not_current_version"]


def test_two_new_orders_get_different_numbers(sv, monkeypatch):
    r1, r2 = race(monkeypatch, services, "event", sv.order, lambda: sv.order(user=sv.frank))
    assert (r1["value"].number, r2["value"].number) == (1, 2)


def test_an_order_against_a_retirement(sv, monkeypatch):
    retire = lambda: services.retire_asset(sv.frank, sv.asset.pk, 1, "Gone")  # noqa: E731
    r = race(monkeypatch, services, "event", sv.order, retire)
    assert [code(x) for x in r] == ["ok", "open_work_orders"]


def test_a_retirement_against_an_order(sv, monkeypatch):
    r = race(monkeypatch, services, "event", lambda: services.retire_asset(sv.frank, sv.asset.pk, 1, "Gone"), sv.order)
    assert [code(x) for x in r] == ["ok", "asset_retired"]
    assert not WorkOrder.objects.exists()


def test_two_starts_of_one_order(sv, monkeypatch):
    w = sv.order()
    r = race(monkeypatch, services, "event", lambda: sv.start(w), lambda: sv.start(w))
    assert [code(x) for x in r] == ["ok", "stale"]


def test_a_start_against_a_reassignment(sv, monkeypatch):
    w = sv.order()
    reassign = lambda: services.update_order(sv.fiona, w.pk, 1, {"assignee_id": sv.theo.pk})  # noqa: E731
    r = race(monkeypatch, services, "event", reassign, lambda: sv.start(w))
    assert [code(x) for x in r] == ["ok", "Http404"]  # no longer theirs, and no hint why


def test_two_submissions(sv, monkeypatch):
    w = sv.start(sv.order())
    r = race(monkeypatch, services, "event", lambda: sv.submit(w), lambda: sv.submit(w))
    assert [code(x) for x in r] == ["ok", "stale"]
    assert CompletionRecord.objects.count() == 1


def test_two_reviewers_decide_at_once(sv, monkeypatch):
    w, record = sv.submitted()
    r = race(monkeypatch, services, "event", lambda: sv.review(w),
             lambda: sv.review(w, sv.frank, "rejected", "No"))  # fmt: skip
    assert [code(x) for x in r] == ["ok", "stale"]
    record.refresh_from_db()
    assert record.review == "approved" and record.reviewed_by == sv.fiona


def test_two_reviews_on_one_asset_keep_the_newer_condition(sv, monkeypatch):
    older, _ = sv.submitted(condition="poor")
    newer, _ = sv.submitted(sv.order(assignee="theo"), condition="good")
    r = race(monkeypatch, services, "event", lambda: sv.review(newer), lambda: sv.review(older, sv.frank))
    assert [code(x) for x in r] == ["ok", "ok"]
    sv.asset.refresh_from_db()
    assert sv.asset.condition == "good"


def test_the_same_request_sent_twice_at_once(sv, monkeypatch):
    w, rid = sv.start(sv.order()), uuid.uuid4()
    r1, r2 = race(monkeypatch, services, "event", lambda: sv.request(w, request_id=rid),
                  lambda: sv.request(w, request_id=rid))  # fmt: skip
    (a, first), (b, second) = r1["value"], r2["value"]
    assert a.pk == b.pk and (first, second) == (True, False) and ServiceRequest.objects.count() == 1


def test_two_managers_accept_one_defect(sv, monkeypatch):
    r, _ = sv.request(sv.start(sv.order()))
    accept = lambda user: lambda: services.decide(user, r.pk, 1, "accept")  # noqa: E731
    result = race(monkeypatch, services, "event", accept(sv.fiona), accept(sv.frank))
    assert [code(x) for x in result] == ["ok", "stale"]
    assert WorkOrder.objects.filter(request=r).count() == 1


def test_a_decision_against_a_withdrawal(sv, monkeypatch):
    r, _ = sv.request(sv.start(sv.order()))
    result = race(monkeypatch, services, "event", lambda: services.withdraw(sv.tess, r.pk, 1),
                  lambda: services.decide(sv.fiona, r.pk, 1, "accept"))  # fmt: skip
    assert [code(x) for x in result] == ["ok", "stale"]
    assert not WorkOrder.objects.filter(request=r).exists()


def test_a_role_change_waits_for_a_start_and_then_releases_the_work(sv, monkeypatch):
    w = sv.order()
    r = race(monkeypatch, services, "event", lambda: sv.start(w),
             lambda: members.change_role(sv.owner, sv.project, sv.tess.pk, "viewer"))  # fmt: skip
    assert [code(x) for x in r] == ["ok", "ok"]
    w.refresh_from_db()
    assert (w.status, w.assignee) == ("open", None)


def test_a_submission_waits_for_a_role_change_and_is_refused(sv, monkeypatch):
    w = sv.start(sv.order())
    submit = lambda: services.submit(sv.tess, w.pk, 2, performed_on=today(), **DONE)  # noqa: E731
    r = race(monkeypatch, services, "event",
             lambda: members.change_role(sv.owner, sv.project, sv.tess.pk, "viewer"), submit)  # fmt: skip
    assert [code(x) for x in r] == ["ok", "PermissionDenied"]
    assert not CompletionRecord.objects.exists()


def test_an_assignment_waits_for_a_removal_and_is_refused(sv, monkeypatch):
    sv.order()  # something to release, so the removal writes an event
    r = race(monkeypatch, services, "event", lambda: members.remove_member(sv.owner, sv.project, sv.tess.pk), sv.order)
    assert [code(x) for x in r] == ["ok", "assignee_not_technician"]
    assert not ProjectMembership.objects.filter(user=sv.tess).exists()


def test_a_review_waits_for_the_reviewers_demotion_and_is_refused(sv, monkeypatch):
    w, _ = sv.submitted()
    sv.asset = services.update_asset(sv.frank, sv.asset.pk, 1, {"responsible_id": sv.fiona.pk})
    demote = lambda: members.change_role(sv.owner, sv.project, sv.fiona.pk, "viewer")  # noqa: E731
    r = race(monkeypatch, services, "event", demote, lambda: sv.review(w))
    assert [code(x) for x in r] == ["ok", "PermissionDenied"]


def test_deleting_the_project_deletes_its_service_records(sv):
    w, record = sv.submitted()
    sv.review(w)
    services.amend(sv.fiona, record.pk, "x", "y")
    r, _ = sv.request(sv.start(sv.order()))
    services.decide(sv.fiona, r.pk, 1, "accept")
    sv.asset.refresh_from_db()
    spare = sv.register(COLUMN, "C-1")
    services.replace_asset(sv.fiona, spare.pk, 1, "Worn", code="C-2", name="New")
    assert sv.client("owner").delete(f"/api/projects/{sv.project.pk}/").status_code == 204
    for model in (ServiceAsset, WorkOrder, ServiceRequest, CompletionRecord):
        assert not model.objects.exists(), model

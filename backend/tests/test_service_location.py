"""Held locations across model versions, their explicit reconfirmation, and the service overlay (v0.6.0 CP2)."""

from __future__ import annotations

from datetime import timedelta

import ifcopenshell
import ifcopenshell.api.root
import pytest
from django.db import IntegrityError, transaction
from rest_framework.exceptions import PermissionDenied

from bim import review
from bim.ingest import ingest
from projects.models import ModelVersion
from service import plans, scheduler, services
from service.models import ServiceAsset

from .conftest import DEMO_IFC
from .ifc_edits import COLUMN, WALL_EAST, demo_bytes, revised_demo
from .service_helpers import today
from .test_review_findings import upload
from .test_service_plans import refused

pytestmark = pytest.mark.django_db


def new_version(sv, data: bytes) -> ModelVersion:
    v = ingest(upload(sv.model, sv.owner, data).pk)
    sv.version_number = v.number
    sv.model.refresh_from_db()
    return v


def column_as_beam(tmp_path) -> bytes:
    """The demo house with Column C1 turned into a beam: same GlobalId, another class."""
    f = ifcopenshell.open(str(DEMO_IFC))
    ifcopenshell.api.root.reassign_class(f, product=f.by_guid(COLUMN), ifc_class="IfcBeam")
    out = tmp_path / "beam.ifc"
    f.write(str(out))
    return out.read_bytes()


def confirm(sv, asset, version, who=None, reason="Checked on site", row_version=None):
    asset.refresh_from_db()
    rv = asset.row_version if row_version is None else row_version
    return services.confirm_location(who or sv.fiona, asset.pk, rv, version.pk, reason)


def location(sv, asset, who="fiona"):
    return sv.get(who, f"/api/assets/{asset.pk}/").json()["location"]


def test_removed_then_returned_needs_an_explicit_confirmation(sv):
    east = sv.register(WALL_EAST, "E-1", "East wall")
    v2 = new_version(sv, revised_demo(sv.tmp))  # Wall East is gone
    assert location(sv, east)["reason"] == "element_removed"
    refused("element_removed", confirm, sv, east, v2)
    v3 = new_version(sv, demo_bytes() + b"\n")  # back, with the same GlobalId: no fuzzy matching, still held
    assert location(sv, east)["reason"] == "element_reappeared"
    detail = sv.get("fiona", f"/api/assets/{east.pk}/").json()
    assert detail["location_confirmable"] is True
    refused("comment_required", confirm, sv, east, v3, reason="")
    refused("stale", confirm, sv, east, v3, row_version=99)
    refused("not_current_version", confirm, sv, east, v2)
    with pytest.raises(PermissionDenied):
        confirm(sv, east, v3, who=sv.tess)
    r = sv.post("tess", f"/api/assets/{east.pk}/confirm-location/", {"version_id": str(v3.pk), "reason": "x",
                                                                     "row_version": 1})  # fmt: skip
    assert r.status_code == 404  # no order of theirs on it: not even visible
    r = sv.post("fiona", f"/api/assets/{east.pk}/confirm-location/",
                {"version_id": str(v3.pk), "reason": "Walked the east side", "row_version": 1})  # fmt: skip
    assert r.status_code == 200, r.json()
    assert r.json()["location"] == {"held": False, "reason": None}
    assert r.json()["confirmed_version"]["number"] == 3
    e = east.events.order_by("id").last()
    assert (e.kind, e.actor_name, e.comment, e.changes) == ("location", "fiona", "Walked the east side",
                                                            {"confirmed_version": [1, 3]})  # fmt: skip
    refused("not_held", confirm, sv, east, v3)


def test_an_identity_review_is_for_owners_and_managers(sv):
    maria = sv.maria  # the site's manager
    column = sv.register(COLUMN, "C-1", "Column")
    v2 = new_version(sv, column_as_beam(sv.tmp))
    assert location(sv, column)["reason"] == "element_needs_review"
    e = refused("identity_review_needed", confirm, sv, column, v2)
    assert e.status == 409 and "owner or manager" in e.detail and "maria" not in e.detail
    r = sv.post("fiona", f"/api/assets/{column.pk}/confirm-location/",
                {"version_id": str(v2.pk), "reason": "x", "row_version": 1})  # fmt: skip
    assert r.json()["code"] == "identity_review_needed"
    review.confirm_identity(maria, sv.model, COLUMN, v2.pk, "It is the same column, modelled as a beam")
    assert location(sv, column) == {"held": False, "reason": None}  # the authorized review settled it


def test_a_held_asset_keeps_its_plan_and_its_orders_are_flagged(sv):
    east = sv.register(WALL_EAST, "E-1", "East wall")
    first = today() + timedelta(days=10)
    p, _ = plans.create_plan(sv.fiona, east.pk, kind="inspection", title="Check", basis="calendar",
                             interval_unit="month", interval_count=1, first_due=first)  # fmt: skip
    new_version(sv, revised_demo(sv.tmp))
    assert scheduler.tick(first)["orders_created"] == 1
    assert p.events.get(kind="generated").changes["location_uncertain"] == [None, True]
    due = sv.get("fiona", f"/api/projects/{sv.project.pk}/service/due/").json()
    assert "location_uncertain" in due["results"][0]["flags"] and due["counts"]["location_uncertain"] == 1


def test_the_overlay_never_colours_an_uncertain_location_or_an_old_version(sv):
    east = sv.register(WALL_EAST, "E-1", "East wall")
    sv.register(COLUMN, "C-1", "Column")
    v1 = sv.model.versions.get(number=1)
    body = sv.get("fiona", f"/api/versions/{v1.pk}/service-overlay/").json()
    assert body["available"] and {e["code"]: e["state"] for e in body["elements"]} == {
        "C-1": "no_plan", "E-1": "no_plan", "W-1": "no_plan"}  # fmt: skip
    v2 = new_version(sv, revised_demo(sv.tmp))
    old = sv.get("fiona", f"/api/versions/{v1.pk}/service-overlay/").json()
    assert (old["available"], old["reason"], old["elements"]) == (False, "historical_version", [])
    body = sv.get("fiona", f"/api/versions/{v2.pk}/service-overlay/").json()
    assert [e["code"] for e in body["uncertain"]] == ["E-1"]
    assert "E-1" not in {e["code"] for e in body["elements"]}
    v3 = new_version(sv, demo_bytes() + b"\n")
    body = sv.get("fiona", f"/api/versions/{v3.pk}/service-overlay/").json()
    assert [(e["code"], e["reason"]) for e in body["uncertain"]] == [("E-1", "element_reappeared")]
    confirm(sv, east, v3)
    body = sv.get("fiona", f"/api/versions/{v3.pk}/service-overlay/").json()
    assert body["uncertain"] == [] and len(body["elements"]) == 3


def test_the_database_refuses_a_confirmation_the_service_would_refuse(sv):
    east = sv.register(WALL_EAST, "E-1", "East wall")
    v2 = new_version(sv, revised_demo(sv.tmp))
    with pytest.raises(IntegrityError), transaction.atomic():  # the element is not in v2
        ServiceAsset.objects.filter(pk=east.pk).update(confirmed_version=v2)
    new_version(sv, demo_bytes() + b"\n")
    v1, v3 = sv.model.versions.get(number=1), sv.model.versions.get(number=3)
    ServiceAsset.objects.filter(pk=sv.asset.pk).update(confirmed_version=v3)  # allowed: newer, element present
    with pytest.raises(IntegrityError), transaction.atomic():  # never backwards
        ServiceAsset.objects.filter(pk=sv.asset.pk).update(confirmed_version=v1)

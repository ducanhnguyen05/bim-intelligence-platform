"""The due list, the plan API, the service overlay's states and what each role sees of plans (v0.6.0 CP2)."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest

from assistant import tools
from projects.models import ProjectMembership
from service import plans, scheduler, services
from service.recurrence import add_months

from .ifc_edits import COLUMN, WALL_EAST
from .service_helpers import today
from .test_service_plans import F, plan

pytestmark = pytest.mark.django_db
SOON = today() + timedelta(days=5)


def overlay(sv, who="fiona") -> dict:
    v = sv.model.versions.get(number=sv.version_number)
    body = sv.get(who, f"/api/versions/{v.pk}/service-overlay/").json()
    assert body["available"], body
    return {e["code"]: e["state"] for e in body["elements"]}


def test_overlay_states_follow_the_precedence(sv):
    east, column = sv.register(WALL_EAST, "E-1", "East wall"), sv.register(COLUMN, "C-1", "Column")
    assert overlay(sv) == {"C-1": "no_plan", "E-1": "no_plan", "W-1": "no_plan"}  # neutral, never green
    plan(sv, first_due=today() + timedelta(days=90))
    assert overlay(sv)["W-1"] == "up_to_date"
    plan(sv, east, first_due=today() + timedelta(days=20))
    assert overlay(sv)["E-1"] == "due_soon"
    w = sv.order(column, due_date=today() - timedelta(days=1))
    assert overlay(sv)["C-1"] == "overdue"
    services.change_status(sv.tess, w.pk, w.row_version, "in_progress")
    assert overlay(sv)["C-1"] == "overdue"  # overdue before in progress
    services.update_order(sv.fiona, w.pk, w.row_version + 1, {"due_date": today() + timedelta(days=3)})
    assert overlay(sv)["C-1"] == "in_progress"
    services.update_asset(sv.fiona, column.pk, column.row_version, {"status": "out_of_service"})
    assert overlay(sv)["C-1"] == "out_of_service"  # first of all
    body = sv.get("fiona", f"/api/versions/{sv.model.versions.get(number=1).pk}/service-overlay/").json()
    assert body["counts"] == {"out_of_service": 1, "overdue": 0, "in_progress": 0, "due_soon": 1, "up_to_date": 1,
                              "no_plan": 0}  # fmt: skip


def test_retired_assets_have_no_colour(sv):
    east = sv.register(WALL_EAST, "E-1", "East wall")
    services.retire_asset(sv.fiona, east.pk, east.row_version, "Demolished")
    assert "E-1" not in overlay(sv)


def test_a_technician_gets_colours_from_their_own_orders_only(sv):
    east = sv.register(WALL_EAST, "E-1", "East wall")
    plan(sv, first_due=today() + timedelta(days=3))  # due soon for a manager
    sv.order(east, due_date=today() + timedelta(days=60))
    sv.order(sv.asset, assignee="theo", due_date=today() - timedelta(days=2))
    assert overlay(sv)["W-1"] == "overdue"
    assert overlay(sv, "tess") == {"E-1": "up_to_date"}  # not the plan, not theo's order, not W-1 at all
    assert overlay(sv, "theo") == {"W-1": "overdue"}


def test_the_due_list_groups_plans_and_orders(sv):
    east = sv.register(WALL_EAST, "E-1", "East wall")
    p = plan(sv, first_due=SOON)
    scheduler.tick(today())
    plan(sv, east, title="Later", first_due=today() + timedelta(days=200), interval_unit="year")
    paused = plan(sv, east, title="Paused")
    plans.set_state(sv.fiona, paused.pk, 1, "paused", "Winter")
    sv.order(east, assignee=None, due_date=today() - timedelta(days=1), title="Loose")
    body = sv.get("fiona", f"/api/projects/{sv.project.pk}/service/due/").json()
    assert (body["soon_days"], body["today"]) == (30, today().isoformat())
    rows = {(r["type"], (r.get("plan") or r.get("order"))["title"]): r["flags"] for r in body["results"]}
    assert rows == {
        ("order", "Loose"): ["overdue", "unassigned_or_blocked"],
        ("plan", "Monthly check"): ["due_soon"],
        ("plan", "Later"): ["upcoming"],
        ("plan", "Paused"): ["disabled"],
    }
    assert body["counts"]["overdue"] == 1 and body["counts"]["disabled"] == 1
    first = body["results"][0]
    assert first["type"] == "order" and first["asset"]["global_id"]  # enough to show it in 3D
    plan_row = next(r for r in body["results"] if r["type"] == "plan" and r["plan"]["id"] == str(p.pk))
    assert plan_row["plan"]["orders"][0]["occurrence_date"] == SOON.isoformat()
    only = sv.get("fiona", f"/api/projects/{sv.project.pk}/service/due/?flag=upcoming").json()
    assert [r["plan"]["title"] for r in only["results"]] == ["Later"]
    assert sv.get("fiona", f"/api/projects/{sv.project.pk}/service/due/?flag=nope").status_code == 400


def test_the_plan_api(sv):
    base = f"/api/assets/{sv.asset.pk}/plans/"
    body = {"kind": "preventive", "basis": "calendar", "interval_unit": "month", "interval_count": 3,
            "first_due": F.isoformat(), "title": "Quarterly service", "lead_days": 21, "review_required": False,
            "default_assignee_id": sv.tess.pk, "checklist": [{"text": "Filter", "mandatory": True}]}  # fmt: skip
    r = sv.post("fiona", base, body | {"preview": True})
    assert r.status_code == 200
    assert [d["due"] for d in r.json()["preview"]["dates"]][:2] == [F.isoformat(), add_months(F, 3).isoformat()]
    assert r.json()["preview"]["dates"][0]["created_on"] == today().isoformat()  # inside the lead time: at once
    assert r.json()["preview"]["skipped"] == {"count": 0, "dates": [], "more": 0}
    assert sv.get("fiona", base).json()["results"] == []  # a preview writes nothing
    r = sv.post("fiona", base, body)
    assert r.status_code == 201, r.json()
    p = r.json()
    assert (p["number"], p["state"], p["interval"], p["lead_days"]) == (1, "enabled", {"unit": "month", "count": 3}, 21)
    assert [d["due"] for d in p["next_dates"]][0] == F.isoformat() and p["events"][0]["kind"] == "created"
    url = f"/api/maintenance-plans/{p['id']}/"
    assert sv.patch("fiona", url, {"row_version": 1, "interval_count": 1}).status_code == 400  # dates: schedule/
    r = sv.patch("fiona", url, {"row_version": 1, "title": "Quarterly filter change"})
    assert r.status_code == 200 and r.json()["row_version"] == 2
    r = sv.patch("frank", url, {"row_version": 1, "title": "Other"})
    assert (
        r.status_code == 409
        and r.json()["code"] == "stale"
        and r.json()["plan"]["title"] == ("Quarterly filter change")
    )
    r = sv.post("fiona", url + "state/", {"row_version": 2, "state": "paused", "reason": ""})
    assert r.status_code == 400 and r.json()["code"] == "comment_required"
    r = sv.post("fiona", url + "schedule/", {"row_version": 2, "first_due": (F + timedelta(days=7)).isoformat(),
                                             "reason": "Contractor week", "preview": True})  # fmt: skip
    assert r.status_code == 200 and r.json()["preview"]["dates"][0]["due"] == (F + timedelta(days=7)).isoformat()
    listed = sv.get("fiona", f"/api/projects/{sv.project.pk}/maintenance-plans/?state=enabled&q=MP-1").json()
    assert [x["title"] for x in listed["results"]] == ["Quarterly filter change"]
    for bad in ({"interval_count": 0}, {"lead_days": 91}, {"basis": "weekly"}, {"first_due": "2020-02-30"}):
        assert sv.post("fiona", base, body | bad).status_code == 400, bad


def test_technicians_see_dates_of_their_own_orders_and_no_plans(sv):
    p = plan(sv, first_due=SOON)
    scheduler.tick(today())
    for path in (
        f"/api/assets/{sv.asset.pk}/plans/",
        f"/api/maintenance-plans/{p.pk}/",
        f"/api/projects/{sv.project.pk}/maintenance-plans/",
        f"/api/projects/{sv.project.pk}/service/due/",
    ):
        assert sv.get("tess", path).status_code == 403, path
    (order,) = sv.get("tess", f"/api/projects/{sv.project.pk}/work-orders/").json()["results"]
    assert order["occurrence_date"] == SOON.isoformat() and "plan" not in order
    detail = sv.get("tess", f"/api/work-orders/{order['id']}/").json()
    assert "plan" not in detail and all(e["kind"] != "generated" for e in detail["events"])
    asset = sv.get("tess", f"/api/assets/{sv.asset.pk}/").json()
    assert "plans" not in asset and "location_confirmable" not in asset
    summary = sv.get("tess", f"/api/projects/{sv.project.pk}/service/summary/").json()
    assert "plans" not in summary and "scheduler" not in summary and "due" not in summary
    manager = sv.get("fiona", f"/api/work-orders/{order['id']}/").json()
    assert manager["plan"] == {"id": str(p.pk), "number": 1, "title": "Monthly check"}
    created = manager["events"][0]
    assert (created["actor"], created["operation"]) == (None, "service_tick")


def test_the_managers_summary_counts_plans_and_shows_the_scheduler(sv):
    plan(sv)
    paused = plan(sv, title="Paused")
    plans.set_state(sv.fiona, paused.pk, 1, "paused", "Winter")
    s = sv.get("fiona", f"/api/projects/{sv.project.pk}/service/summary/").json()
    assert s["plans"] == {"enabled": 1, "paused": 1, "retired": 0, "reset_needed": 0}
    assert s["scheduler"] == {"last_tick": None, "late": True}
    scheduler.tick(today())
    s = sv.get("fiona", f"/api/projects/{sv.project.pk}/service/summary/").json()
    assert s["scheduler"]["late"] is False and s["due"]["disabled"] == 1


@pytest.mark.parametrize("role", [r for r, _ in ProjectMembership.Role.choices])
def test_the_assistant_has_no_plan_or_service_tools(role):
    names = tools.registry(role, operations=True)
    assert not [n for n in names if any(w in n for w in ("plan", "maint", "service", "asset", "order", "overlay"))]


def test_the_assistant_code_does_not_read_service_data():
    root = Path(tools.__file__).resolve().parent
    for f in root.rglob("*.py"):
        assert not re.search(r"^\s*(from service[ .]|import service\b)", f.read_text(), re.M), f

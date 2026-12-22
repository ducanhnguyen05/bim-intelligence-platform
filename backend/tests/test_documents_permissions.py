"""CP3.1: who sees which document, on every surface, re-checked on every request (ADR-007, policy.py).

A technician sees only the current published revision of an active document for technicians, and only while it is
linked to their unfinished assigned work. Construction and logistics roles see nothing; non-members get 404."""

from __future__ import annotations

import pytest
from django.test import Client

from documents import services
from documents import synthetic as pdfs
from documents.models import DocumentLink, EquipmentType
from service import services as service_services

from .document_helpers import META, extract_all, latest, link, new_document, published, upload_revision
from .service_helpers import today


@pytest.fixture
def setup(dv, make_user):
    """A published technician manual on the asset, tess with an open order on it, and a stranger."""
    dv.doc = published(dv)
    dv.rev = dv.doc.current_revision
    dv.w = dv.order()
    dv.stranger = make_user("stranger")
    return dv


def surfaces(s) -> dict[str, str]:
    p, d, r = s.project.pk, s.doc.pk, s.rev.pk
    return {
        "list": f"/api/projects/{p}/documents/",
        "search": f"/api/projects/{p}/documents/search/?q=filter",
        "detail": f"/api/documents/{d}/",
        "revision": f"/api/document-revisions/{r}/",
        "file": f"/api/document-revisions/{r}/file",
        "pages": f"/api/document-revisions/{r}/pages/",
        "asset": f"/api/assets/{s.asset.pk}/documents/",
        "order": f"/api/work-orders/{s.w.pk}/documents/",
        "summary": f"/api/projects/{p}/documents/summary/",
        "history": f"/api/documents/{d}/history/",
        "types": f"/api/projects/{p}/equipment-types/",
    }


MANAGER_ONLY = {"summary", "history", "types"}


@pytest.mark.parametrize("who", ["owner", "fiona", "frank"])
def test_owners_and_facility_managers_see_every_surface(setup, who):
    for name, url in surfaces(setup).items():
        assert setup.get(who, url).status_code == 200, name


def test_the_assigned_technician_sees_the_document_but_no_management_surface(setup):
    for name, url in surfaces(setup).items():
        assert setup.get("tess", url).status_code == (403 if name in MANAGER_ONLY else 200), name
    assert [d["id"] for d in setup.get("tess", surfaces(setup)["list"]).json()["results"]] == [str(setup.doc.pk)]


@pytest.mark.parametrize("who", ["maria", "wendy", "carol", "lena"])
def test_construction_and_logistics_roles_see_no_document(setup, who):
    for name, url in surfaces(setup).items():
        code = setup.get(who, url).status_code
        assert code in (403, 404), name  # 404 where the asset or order itself is not theirs to see
        if name in ("list", "search", "summary", "types"):
            assert code == 403, name


def test_non_members_get_404_and_anonymous_callers_are_refused(setup):
    for name, url in surfaces(setup).items():
        assert setup.get(setup.stranger, url).status_code == 404, name
        assert Client().get(url).status_code in (401, 403), name


def test_another_technician_without_work_on_it_sees_nothing(setup):
    s = surfaces(setup)
    assert setup.get("theo", s["list"]).json()["results"] == []
    assert setup.get("theo", s["search"]).json()["count"] == 0
    for name in ("detail", "revision", "file", "pages"):
        assert setup.get("theo", s[name]).status_code == 404, name


def test_access_ends_when_the_order_is_completed_and_moves_with_a_reassignment(setup):
    s = surfaces(setup)
    w = service_services.update_order(setup.fiona, setup.w.pk, setup.w.row_version, {"assignee_id": setup.theo.pk})
    assert setup.get("tess", s["file"]).status_code == 404
    assert setup.get("theo", s["file"]).status_code == 200
    _, _ = setup.submitted(w)
    w.refresh_from_db()
    setup.review(w)
    assert setup.get("theo", s["detail"]).status_code == 404
    assert setup.get("theo", s["list"]).json()["results"] == []


def test_a_document_for_managers_only_is_never_shown_to_technicians(dv):
    doc = published(dv, meta=META | {"audience": "managers"})
    dv.order()
    assert dv.get("tess", f"/api/documents/{doc.pk}/").status_code == 404
    assert dv.get("tess", f"/api/projects/{dv.project.pk}/documents/").json()["results"] == []


def test_drafts_and_old_revisions_are_not_visible_to_technicians(setup):
    upload_revision(setup, setup.doc, body=pdfs.manual(revision="C"))
    extract_all()
    draft = latest(setup.doc)
    assert setup.get("tess", f"/api/document-revisions/{draft.pk}/").status_code == 404
    assert setup.get("tess", f"/api/document-revisions/{draft.pk}/file").status_code == 404
    services.publish(setup.fiona, draft.pk, draft.row_version, applies=True, same_product=True)
    assert setup.get("tess", f"/api/document-revisions/{setup.rev.pk}/file").status_code == 404
    assert setup.get("tess", f"/api/document-revisions/{draft.pk}/file").status_code == 200
    body = setup.get("tess", f"/api/documents/{setup.doc.pk}/").json()
    assert "revisions" not in body and "pending_revision" not in body and "row_version" not in body
    assert "uploaded_by" not in body["current_revision"] and "accepted_scope" not in body["current_revision"]


def test_withdrawing_or_unlinking_ends_access_at_once(setup):
    s = surfaces(setup)
    services.add_link(
        setup.fiona, setup.doc.pk, setup.doc.row_version, {"kind": "project"}, applies=True, reason="Building-wide"
    )
    asset_link = DocumentLink.objects.get(document=setup.doc, asset=setup.asset)
    setup.doc.refresh_from_db()
    services.remove_link(setup.fiona, asset_link.pk, setup.doc.row_version, "Wrong asset")
    assert setup.get("tess", s["file"]).status_code == 200  # still reached through the building link
    setup.doc.refresh_from_db()
    services.withdraw(setup.fiona, setup.doc.pk, setup.doc.row_version, "Recalled")
    for name in ("detail", "revision", "file", "pages"):
        assert setup.get("tess", s[name]).status_code == 404, name
    assert setup.get("fiona", s["file"]).status_code == 200  # managers keep the history


def test_a_type_link_reaches_the_technician_through_the_assets_verified_type_only(dv):
    t = services.create_type(
        dv.fiona,
        dv.project.pk,
        {"code": "AHU-H", "name": "Air handling unit", "manufacturer": "Harbour Synthetic", "model_designation": "H"},
    )
    doc = published(dv, target={"kind": "equipment_type", "id": str(t.pk)})
    dv.order()
    url = f"/api/documents/{doc.pk}/"
    assert dv.get("tess", url).status_code == 404  # the asset has no type yet: never inferred
    dv.asset.refresh_from_db()
    services.assign_type(dv.fiona, dv.asset.pk, dv.asset.row_version, t.pk)
    body = dv.get("tess", url).json()
    assert body["links"] == [{"kind": "equipment_type", "id": str(t.pk), "code": "AHU-H", "name": "Air handling unit"}]
    other = EquipmentType.objects.create(
        project=dv.project, code="FCU", name="Fan coil", manufacturer="m", model_designation="d"
    )
    dv.asset.refresh_from_db()
    services.assign_type(dv.fiona, dv.asset.pk, dv.asset.row_version, other.pk)
    assert dv.get("tess", url).status_code == 404


def test_a_technician_sees_only_the_links_that_concern_their_work(setup):
    second = setup.register(gid=__import__("tests.ifc_edits", fromlist=["COLUMN"]).COLUMN, code="C-1", name="Column")
    services.add_link(
        setup.fiona,
        setup.doc.pk,
        setup.doc.row_version,
        {"kind": "asset", "id": str(second.pk)},
        applies=True,
        reason="Same product",
    )
    links = setup.get("tess", f"/api/documents/{setup.doc.pk}/").json()["links"]
    assert [lk["id"] for lk in links] == [str(setup.asset.pk)]
    assert all("link_id" not in lk for lk in links)


def test_the_file_is_served_privately_with_safe_headers(setup):
    r = setup.get("tess", f"/api/document-revisions/{setup.rev.pk}/file")
    assert r.status_code == 200
    assert r["Content-Type"] == "application/pdf"
    assert r["Cache-Control"] == "private, no-store"
    assert r["X-Content-Type-Options"] == "nosniff"
    assert r["Content-Disposition"].startswith("inline; filename=")
    assert b"".join(r.streaming_content) == pdfs.manual()
    d = setup.get("fiona", f"/api/document-revisions/{setup.rev.pk}/file?download=1")
    assert d["Content-Disposition"].startswith('attachment; filename="manual.pdf"')
    assert setup.client("tess").head(f"/api/document-revisions/{setup.rev.pk}/file").status_code == 200


def test_unreadable_files_are_not_served_even_to_managers(dv):
    doc = new_document(dv, pdfs.encrypted(pdfs.manual()))
    extract_all()
    r = dv.get("fiona", f"/api/document-revisions/{latest(doc).pk}/file")
    assert (r.status_code, r.json()["code"]) == (409, "not_viewable")


def test_losing_the_role_or_membership_ends_access_on_the_next_request(setup):
    from projects.models import ProjectMembership

    url = f"/api/document-revisions/{setup.rev.pk}/file"
    c = setup.client("fiona")
    assert c.get(url).status_code == 200
    ProjectMembership.objects.filter(project=setup.project, user=setup.fiona).update(role="viewer")
    assert c.get(url).status_code == 403
    ProjectMembership.objects.filter(project=setup.project, user=setup.fiona).delete()
    assert c.get(url).status_code == 404


def test_due_dates_do_not_matter_only_the_assignment(setup):
    w = service_services.update_order(setup.fiona, setup.w.pk, setup.w.row_version, {"due_date": today()})
    assert w.due_date == today()
    assert setup.get("tess", f"/api/documents/{setup.doc.pk}/").status_code == 200


def test_unknown_ids_and_garbage_get_404(setup):
    for url in (
        "/api/documents/00000000-0000-0000-0000-000000000000/",
        "/api/document-revisions/not-a-uuid/file",
        "/api/document-links/999999/remove/",
    ):
        assert setup.get("fiona", url).status_code in (404, 405)


def test_the_link_used_by_the_order_panel_respects_audience_and_state(setup):
    new_document(setup, meta=META | {"title": "Unpublished draft"})
    titles = [d["title"] for d in setup.get("tess", f"/api/work-orders/{setup.w.pk}/documents/").json()["documents"]]
    assert titles == [META["title"]]
    titles = [d["title"] for d in setup.get("fiona", f"/api/work-orders/{setup.w.pk}/documents/").json()["documents"]]
    assert titles == [META["title"]]


def test_link_helper_targets(setup):
    r = link(setup, setup.doc, {"kind": "work_order", "id": str(setup.w.pk)}, applies=True, reason="For this job")
    assert r.status_code == 200
    kinds = sorted(lk["kind"] for lk in setup.get("tess", f"/api/documents/{setup.doc.pk}/").json()["links"])
    assert kinds == ["asset", "work_order"]


def test_access_ends_when_the_order_is_cancelled_and_the_asset_retired(setup):
    s = surfaces(setup)
    assert setup.get("tess", s["file"]).status_code == 200
    w = service_services.change_status(setup.fiona, setup.w.pk, setup.w.row_version, "cancelled", "Not needed")
    for name in ("detail", "file", "order"):
        assert setup.get("tess", s[name]).status_code == 404, name
    assert setup.get("tess", s["list"]).json()["results"] == []
    setup.asset.refresh_from_db()  # an asset is retired only without open orders: access cannot come back with it
    service_services.retire_asset(setup.fiona, setup.asset.pk, setup.asset.row_version, "Removed from site")
    assert setup.get("tess", s["detail"]).status_code == 404
    assert w.status == "cancelled"


def test_access_ends_when_the_audience_becomes_managers(setup):
    s = surfaces(setup)
    setup.doc.refresh_from_db()
    services.correct(setup.fiona, setup.doc.pk, setup.doc.row_version, {"audience": "managers"}, "Internal only")
    for name in ("detail", "revision", "file", "pages"):
        assert setup.get("tess", s[name]).status_code == 404, name
    assert setup.get("tess", s["search"]).json()["count"] == 0
    assert setup.get("fiona", s["file"]).status_code == 200

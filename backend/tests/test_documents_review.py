"""CP3.1 S4: drafts, review, publication with an accepted scope, supersede, withdraw, archive, corrections and links.
Database guards are tested with direct SQL: they hold even when the application is bypassed."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, connection, transaction

from documents import services
from documents import synthetic as pdfs
from documents.models import Document, DocumentEvent, DocumentLink, DocumentRevision

from .document_helpers import META, extract_all, latest, link, new_document, publish, published, upload_revision

R = DocumentRevision.Review


def asset_target(dv):
    return {"kind": "asset", "id": str(dv.asset.pk)}


def test_publishing_needs_a_readable_file_a_link_and_a_confirmation(dv):
    doc = new_document(dv)
    rev = latest(doc)
    r = publish(dv, rev, applies=True)
    assert (r.status_code, r.json()["code"]) == (409, "extraction_queued")
    extract_all()
    r = publish(dv, rev, applies=True)
    assert (r.status_code, r.json()["code"]) == (409, "no_links")
    assert link(dv, doc, asset_target(dv)).status_code == 200
    r = publish(dv, rev)
    assert (r.status_code, r.json()["code"]) == (400, "confirm_applicability")
    r = publish(dv, rev, applies=True, reason="Checked against the nameplate")
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["review_state"] == "published"
    scope = body["accepted_scope"]
    assert scope["links"] == [{"kind": "asset", "id": str(dv.asset.pk), "code": "W-1", "name": "South wall"}]
    assert scope["title"] == META["title"] and scope["applicability_confirmed_by"] == "fiona"
    assert scope["extraction"] == {"state": "ready", "page_count": 4, "pages_with_text": 4}
    doc.refresh_from_db()
    assert doc.current_revision_id == rev.pk


@pytest.mark.parametrize("body, state", [(pdfs.encrypted(pdfs.manual()), "unsupported"), (b"%PDF-1.7 junk", "failed")])
def test_an_unreadable_file_can_never_be_published(dv, body, state):
    doc = new_document(dv, body)
    extract_all()
    link(dv, doc, asset_target(dv))
    r = publish(dv, latest(doc), applies=True)
    assert (r.status_code, r.json()["code"]) == (409, "extraction_" + state)
    # nor sent for review: there would be nothing a reviewer could accept
    rev = latest(doc)
    r = dv.post("fiona", f"/api/document-revisions/{rev.pk}/submit/", {"row_version": rev.row_version})
    assert (r.status_code, r.json()["code"]) == (409, "extraction_" + state)
    rev.refresh_from_db()
    assert rev.review_state == "draft"


def test_a_scanned_file_can_be_published_but_has_no_searchable_text(dv):
    doc = published(dv, pdfs.scanned())
    assert doc.current_revision.extraction_state == "no_text"


def test_a_new_revision_supersedes_the_old_one_only_when_published_and_confirmed_as_the_same_product(dv):
    doc = published(dv)
    first = doc.current_revision
    r = upload_revision(dv, doc, body=pdfs.manual(revision="C", filter_months=3))
    assert r.status_code == 201
    extract_all()
    second = latest(doc)
    doc.refresh_from_db()
    assert doc.current_revision_id == first.pk  # still the old one while the new one is a draft
    r = publish(dv, second, applies=True)
    assert (r.status_code, r.json()["code"]) == (400, "confirm_same_product")
    assert publish(dv, second, applies=True, same_product=True).status_code == 200
    first.refresh_from_db()
    doc.refresh_from_db()
    assert (first.review_state, doc.current_revision_id) == ("superseded", second.pk)
    assert first.end_reason == "Replaced by revision 2."
    assert first.accepted_scope["links"]  # the old acceptance stays as it was


def test_review_by_another_manager_reject_and_discard(dv):
    doc = new_document(dv)
    extract_all()
    rev = latest(doc)
    assert (
        dv.post(
            "fiona",
            f"/api/document-revisions/{rev.pk}/submit/",
            {"row_version": rev.row_version, "note": "Please check"},
        ).status_code
        == 200
    )
    rev.refresh_from_db()
    r = dv.post("frank", f"/api/document-revisions/{rev.pk}/reject/", {"row_version": rev.row_version})
    assert (r.status_code, r.json()["code"]) == (400, "reason_required")
    r = dv.post(
        "frank", f"/api/document-revisions/{rev.pk}/reject/", {"row_version": rev.row_version, "reason": "Wrong unit"}
    )
    assert r.json()["review_state"] == "rejected"
    rev.refresh_from_db()
    r = publish(dv, rev, who="frank", applies=True)
    assert (r.status_code, r.json()["code"]) == (409, "not_publishable")
    upload_revision(dv, doc)
    draft = latest(doc)
    r = dv.post(
        "fiona",
        f"/api/document-revisions/{draft.pk}/discard/",
        {"row_version": draft.row_version, "reason": "Duplicate"},
    )
    assert r.json()["review_state"] == "discarded"


def test_a_technician_report_needs_a_different_reviewer(dv, monkeypatch):
    real = services._new_revision

    def as_report(user, doc, blob, size, filename, meta):  # reports arrive through S8 (not built); the rule holds
        return real(user, doc, blob, size, filename, meta | {"origin": DocumentRevision.Origin.TECHNICIAN_REPORT})

    monkeypatch.setattr(services, "_new_revision", as_report)
    doc = new_document(dv)
    extract_all()
    link(dv, doc, asset_target(dv))
    rev = latest(doc)
    assert rev.origin == "technician_report"
    r = publish(dv, rev, applies=True)
    assert (r.status_code, r.json()["code"]) == (403, "own_report")
    assert publish(dv, rev, who="frank", applies=True).status_code == 200


def test_metadata_of_a_draft_can_be_edited_but_not_after_publication(dv):
    doc = new_document(dv)
    extract_all()
    rev = latest(doc)
    r = dv.patch(
        "fiona",
        f"/api/document-revisions/{rev.pk}/",
        {"row_version": rev.row_version, "issuer": "Harbour Synthetic Equipment Co.", "issued_on": "2026-12-01"},
    )
    assert r.status_code == 200, r.content
    assert (r.json()["issuer"], r.json()["issued_on"]) == ("Harbour Synthetic Equipment Co.", "2026-12-01")
    r = dv.patch("fiona", f"/api/document-revisions/{rev.pk}/", {"row_version": 0, "title": "x"})
    assert r.status_code == 409 and "revision" in r.json()
    link(dv, doc, asset_target(dv))
    publish(dv, rev, applies=True)
    rev.refresh_from_db()
    r = dv.patch("fiona", f"/api/document-revisions/{rev.pk}/", {"row_version": rev.row_version, "title": "New"})
    assert (r.status_code, r.json()["code"]) == (409, "not_draft")


def test_withdraw_removes_the_current_revision_and_archive_freezes_the_document(dv):
    doc = published(dv)
    rev = doc.current_revision
    r = dv.post("fiona", f"/api/documents/{doc.pk}/withdraw/", {"row_version": doc.row_version, "reason": "Recalled"})
    assert r.status_code == 200 and r.json()["current_revision"] is None
    rev.refresh_from_db()
    assert (rev.review_state, rev.end_reason) == ("withdrawn", "Recalled")
    doc.refresh_from_db()
    upload_revision(dv, doc)
    doc.refresh_from_db()
    r = dv.post("fiona", f"/api/documents/{doc.pk}/archive/", {"row_version": doc.row_version, "reason": "Removed"})
    assert r.json()["status"] == "archived"
    assert latest(doc).review_state == "discarded"
    doc.refresh_from_db()
    r = link(dv, doc, {"kind": "project"}, applies=True, reason="x")
    assert (r.status_code, r.json()["code"]) == (409, "archived")
    with pytest.raises(IntegrityError), transaction.atomic():
        Document.objects.filter(pk=doc.pk).update(title="Changed after archiving")


def test_corrections_need_a_reason_and_widening_the_audience_a_confirmation(dv):
    doc = published(dv, meta=META | {"audience": "managers"})
    url = f"/api/documents/{doc.pk}/"
    r = dv.patch("fiona", url, {"row_version": doc.row_version, "title": "Fixed title"})
    assert (r.status_code, r.json()["code"]) == (400, "reason_required")
    r = dv.patch("fiona", url, {"row_version": doc.row_version, "audience": "technicians", "reason": "Needed on site"})
    assert (r.status_code, r.json()["code"]) == (400, "confirm_applicability")
    r = dv.patch(
        "fiona",
        url,
        {"row_version": doc.row_version, "audience": "technicians", "reason": "Needed on site", "applies": True},
    )
    assert r.status_code == 200 and r.json()["audience"] == "technicians"
    doc.refresh_from_db()
    assert doc.current_revision.accepted_scope["audience"] == "managers"  # the accepted record is unchanged
    r = dv.patch("fiona", url, {"row_version": doc.row_version, "current_revision": None, "reason": "x"})
    assert r.status_code == 400


def test_links_on_a_published_document_need_a_reason_and_the_last_one_stays(dv):
    doc = published(dv)
    r = link(dv, doc, {"kind": "project"})
    assert (r.status_code, r.json()["code"]) == (400, "confirm_applicability")
    r = link(dv, doc, {"kind": "project"}, applies=True)
    assert (r.status_code, r.json()["code"]) == (400, "reason_required")
    assert link(dv, doc, {"kind": "project"}, applies=True, reason="Building-wide").status_code == 200
    r = link(dv, doc, {"kind": "project"}, applies=True, reason="Again")
    assert (r.status_code, r.json()["code"]) == (409, "already_linked")
    doc.refresh_from_db()
    links = list(DocumentLink.objects.filter(document=doc, removed_at__isnull=True).order_by("pk"))
    r = dv.post(
        "fiona",
        f"/api/document-links/{links[0].pk}/remove/",
        {"row_version": doc.row_version, "reason": "Not this asset"},
    )
    assert r.status_code == 200
    doc.refresh_from_db()
    r = dv.post("fiona", f"/api/document-links/{links[1].pk}/remove/", {"row_version": doc.row_version, "reason": "x"})
    assert (r.status_code, r.json()["code"]) == (409, "last_link")
    assert DocumentLink.objects.filter(document=doc).count() == 2  # removed links are kept, marked removed


def test_links_only_reach_targets_of_the_same_project(dv, make_project):
    other = make_project(dv.fiona, name="Elsewhere")
    from documents.models import EquipmentType

    foreign = EquipmentType.objects.create(project=other, code="X-1", name="x", manufacturer="m", model_designation="d")
    doc = new_document(dv)
    for target in (
        {"kind": "equipment_type", "id": str(foreign.pk)},
        {"kind": "asset", "id": str(foreign.pk)},
        {"kind": "work_order", "id": str(foreign.pk)},
        {"kind": "planet", "id": "x"},
    ):
        assert link(dv, doc, target).status_code == 400


def test_history_lists_every_step_with_people_and_reasons(dv):
    doc = published(dv)
    r = dv.get("fiona", f"/api/documents/{doc.pk}/history/")
    kinds = [e["kind"] for e in r.json()["events"]]
    assert kinds == ["published", "linked", "extraction", "uploaded", "created"]
    assert dv.get("tess", f"/api/documents/{doc.pk}/history/").status_code in (403, 404)


def test_the_database_refuses_deletes_and_rewrites_of_history(dv):
    doc = published(dv)
    rev = doc.current_revision
    statements = [
        ("DELETE FROM document_revision WHERE id = %s", [rev.pk]),
        ("DELETE FROM document WHERE id = %s", [doc.pk]),
        ("DELETE FROM document_page WHERE revision_id = %s", [rev.pk]),
        ("DELETE FROM document_event WHERE document_id = %s", [doc.pk]),
        ("DELETE FROM document_link WHERE document_id = %s", [doc.pk]),
        ("DELETE FROM document_blob WHERE id = %s", [rev.blob_id]),
        ("UPDATE document_event SET reason = 'x' WHERE document_id = %s", [doc.pk]),
        ("UPDATE document_revision SET accepted_scope = '{}' WHERE id = %s", [rev.pk]),
        ("UPDATE document_revision SET title = 'x' WHERE id = %s", [rev.pk]),
        ("UPDATE document_revision SET blob_id = blob_id WHERE id = %s AND false", [rev.pk]),
        ("UPDATE document_revision SET review_state = 'draft' WHERE id = %s", [rev.pk]),
        ("UPDATE document_revision SET extraction_state = 'queued' WHERE id = %s", [rev.pk]),
        ("UPDATE document_blob SET sha256 = repeat('0', 64) WHERE id = %s", [rev.blob_id]),
        ("UPDATE document SET project_id = project_id, domain = 'construction' WHERE id = %s", [doc.pk]),
        ("UPDATE document SET current_revision_id = NULL WHERE id = %s", [doc.pk]),  # published but not current
    ]
    refused = 0
    for sql, params in statements:
        try:
            with transaction.atomic(), connection.cursor() as c:
                c.execute(sql, params)
                c.execute("SET CONSTRAINTS ALL IMMEDIATE")
        except IntegrityError:
            refused += 1
    assert refused == len(statements) - 1  # the no-op update (AND false) changes nothing
    assert DocumentEvent.objects.filter(document=doc).count() == 5


def test_a_stale_row_version_is_refused_with_the_current_row(dv):
    doc = published(dv)
    r = dv.post("fiona", f"/api/documents/{doc.pk}/withdraw/", {"row_version": doc.row_version - 1, "reason": "x"})
    assert r.status_code == 409
    assert r.json()["code"] == "stale" and r.json()["document"]["id"] == str(doc.pk)


def test_service_level_operations_recheck_the_role_under_the_lock(dv):
    doc = new_document(dv)
    extract_all()
    rev = latest(doc)
    from django.http import Http404

    from projects.models import ProjectMembership

    ProjectMembership.objects.filter(project=dv.project, user=dv.frank).update(role="technician")
    with pytest.raises(Exception) as e:
        services.discard(dv.frank, rev.pk, rev.row_version, "x")
    assert "documents" in str(e.value).lower() or isinstance(e.value, Http404)
    ProjectMembership.objects.filter(project=dv.project, user=dv.frank).delete()
    with pytest.raises(Http404):
        services.discard(dv.frank, rev.pk, rev.row_version, "x")


def test_ending_a_revision_before_extraction_stops_it_and_frees_the_pending_slot(dv, settings):
    settings.DOCUMENT_MAX_PENDING_PER_USER = 1
    doc = new_document(dv)
    rev = latest(doc)
    services.discard(dv.fiona, rev.pk, rev.row_version, "Wrong file")
    rev.refresh_from_db()
    assert (rev.extraction_state, rev.extraction_code) == ("failed", "cancelled")
    doc2 = new_document(dv, meta=META | {"title": "Second"})  # the slot is free again
    rev2 = latest(doc2)
    services.submit(dv.fiona, rev2.pk, rev2.row_version)
    rev2.refresh_from_db()
    services.reject(dv.frank, rev2.pk, rev2.row_version, "Not needed")
    rev2.refresh_from_db()
    assert (rev2.review_state, rev2.extraction_state) == ("rejected", "failed")
    assert extract_all() == 0

"""CP3.1 S2: PDF uploads. Checks before the body is read, project-isolated storage, logical quota, pending limits,
disk guards, and what an upload leaves behind when it is refused."""

from __future__ import annotations

import json
import os
import stat
from urllib.parse import quote

import pytest
from django.test import Client

from documents import storage
from documents import synthetic as pdfs
from documents.models import Document, DocumentBlob, DocumentEvent, DocumentRevision
from projects.models import Project, ProjectMembership

from .document_helpers import META, extract_all, new_document, upload, upload_revision


def files(root) -> list:
    base = root / "documents"
    return sorted(p for p in base.rglob("*") if p.is_file()) if base.exists() else []


def test_an_upload_creates_a_queued_draft_with_its_bytes_stored_once_read_only(dv, settings):
    r = upload(dv, filename="Käyttöohje AHU-H1.pdf")
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["current_revision"] is None
    rev = body["pending_revision"]
    assert (rev["number"], rev["review_state"], rev["extraction_state"]) == (1, "draft", "queued")
    assert rev["original_filename"] == "Käyttöohje AHU-H1.pdf"
    stored = DocumentRevision.objects.get(pk=rev["id"])
    path = storage.blob_path(stored.blob)
    assert path.read_bytes() == pdfs.manual()
    assert stat.S_IMODE(path.stat().st_mode) == 0o440
    assert str(dv.project.pk) in str(path)
    assert not any(storage.staging_dir().iterdir())  # nothing left in staging
    kinds = list(DocumentEvent.objects.filter(document_id=body["id"]).order_by("pk").values_list("kind", flat=True))
    assert kinds == ["created", "uploaded"]


def test_a_document_upload_taints_a_synthetic_demo_project(dv, alice):
    from projects import provenance
    from projects.services import create_project

    with provenance.trusted_seed():
        demo = create_project(alice, "Synthetic", synthetic_demo=True)
    ProjectMembership.objects.create(project=demo, user=dv.fiona, role="facility_manager")
    assert upload(dv, project=demo).status_code == 201
    demo.refresh_from_db()
    assert (demo.data_provenance, demo.ai_mode) == ("private", "disabled")


@pytest.mark.parametrize(
    "who, status",
    [("tess", 403), ("owner", 201), ("frank", 201), ("maria", 403), ("wendy", 403), ("carol", 403), ("lena", 403)],
)
def test_only_owners_and_facility_managers_upload(dv, who, status):
    assert upload(dv, who).status_code == status
    if status != 201:
        assert not files(dv.tmp / "storage")


def test_a_non_member_gets_404_and_an_anonymous_caller_is_refused(dv, make_user):
    stranger = make_user("stranger")
    url = f"/api/projects/{dv.project.pk}/documents/?meta={quote(json.dumps(META))}"
    c = Client()
    c.force_login(stranger)
    assert c.generic("POST", url, pdfs.manual(), content_type="application/pdf").status_code == 404
    assert Client().generic("POST", url, pdfs.manual(), content_type="application/pdf").status_code in (401, 403)
    assert not files(dv.tmp / "storage")


def test_checks_that_need_no_body_answer_before_it_is_read(dv, settings):
    assert upload(dv, content_type="application/json", body=b"{}").status_code in (400, 415)
    assert upload(dv, content_type="text/plain").status_code == 415
    assert upload(dv, content_type="multipart/form-data; boundary=x").status_code == 415
    r = upload(dv, meta={"title": "", "category": "manual", "language": "en"})
    assert (r.status_code, r.json()["code"]) == (400, "missing_title")
    r = upload(dv, meta={"title": "x", "category": "poem", "language": "en"})
    assert (r.status_code, r.json()["code"]) == (400, "invalid_category")
    r = upload(dv, meta={**META, "category": "om_package", "audience": "technicians"})
    assert (r.status_code, r.json()["code"]) == (400, "package_managers_only")
    settings.DOCUMENT_MAX_UPLOAD_BYTES = 1000
    r = upload(dv)
    assert (r.status_code, r.json()["code"]) == (413, "too_large")
    assert not files(dv.tmp / "storage")
    assert not Document.objects.exists()


@pytest.mark.parametrize(
    "body, code, status",
    [
        (b"<html>not a pdf</html>" * 100, "not_pdf", 415),
        (b"PK\x03\x04" + b"0" * 2000, "not_pdf", 415),
        (b" " * 2000 + b"%PDF-1.7", "not_pdf", 415),  # the header must be within the first 1024 bytes
    ],
)
def test_a_file_that_does_not_start_like_a_pdf_is_refused_and_nothing_is_kept(dv, body, code, status):
    r = upload(dv, body=body)
    assert (r.status_code, r.json()["code"]) == (status, code)
    assert not files(dv.tmp / "storage")
    assert not DocumentRevision.objects.exists()


def test_identical_bytes_are_stored_once_per_project_but_charged_per_revision(dv):
    a = new_document(dv)
    b = new_document(dv, meta=META | {"title": "Second copy"})
    assert DocumentBlob.objects.count() == 1
    assert len(files(dv.tmp / "storage")) == 1
    from documents.services import used_bytes

    assert used_bytes(dv.project.pk) == 2 * len(pdfs.manual())
    assert a.pk != b.pk


def test_another_project_never_shares_or_learns_about_stored_bytes(dv, make_project):
    other = make_project(dv.fiona, name="Other building")
    ProjectMembership.objects.filter(project=other, user=dv.fiona).update(role="owner")
    new_document(dv)
    r = upload(dv, project=other)
    assert r.status_code == 201
    blobs = DocumentBlob.objects.order_by("pk")
    assert blobs.count() == 2
    assert {b.project_id for b in blobs} == {dv.project.pk, other.pk}
    assert len(files(dv.tmp / "storage")) == 2  # same bytes, stored separately per project
    assert r.json()["pending_revision"]["extraction_state"] == "queued"


def test_the_quota_counts_every_revision_even_when_the_bytes_are_shared(dv, settings):
    size = len(pdfs.manual())
    settings.DOCUMENT_PROJECT_QUOTA_BYTES = 2 * size
    new_document(dv)
    new_document(dv, meta=META | {"title": "Copy"})
    r = upload(dv, meta=META | {"title": "Third"})
    assert (r.status_code, r.json()["code"]) == (413, "quota_exceeded")
    assert Document.objects.count() == 2


def test_too_many_pending_uploads_are_refused(dv, settings):
    settings.DOCUMENT_MAX_PENDING_PER_USER = 2
    new_document(dv)
    new_document(dv, body=pdfs.warranty("AHU-H1", "2026-01-01", "2028-12-31"))
    r = upload(dv, body=pdfs.scanned())
    assert (r.status_code, r.json()["code"]) == (429, "too_many_pending")
    extract_all()
    assert upload(dv, body=pdfs.scanned()).status_code == 201


def test_uploads_stop_when_storage_or_the_database_disk_is_short_of_space(dv, settings, monkeypatch):
    settings.DOCUMENT_MIN_FREE_STORAGE_BYTES = 10**18
    r = upload(dv)
    assert (r.status_code, r.json()["code"]) == (507, "storage_full")
    settings.DOCUMENT_MIN_FREE_STORAGE_BYTES = 0
    settings.DOCUMENT_DB_DISK_PATH = str(dv.tmp)
    monkeypatch.setattr(storage, "free_bytes", lambda path: 10 * 1024 * 1024)
    r = upload(dv)
    assert (r.status_code, r.json()["code"]) == (507, "database_full")
    assert not Document.objects.exists()


def test_a_new_revision_needs_the_documents_row_version_and_only_one_pending_at_a_time(dv):
    doc = new_document(dv)
    r = upload_revision(dv, doc)
    assert (r.status_code, r.json()["code"]) == (409, "pending_revision")
    from documents.services import discard
    from tests.document_helpers import latest

    rev = latest(doc)
    discard(dv.fiona, rev.pk, rev.row_version, "Wrong file")
    r = upload_revision(dv, doc, meta={"original_reference": "Rev. C"})
    assert r.status_code == 201, r.content
    revs = {r["number"]: r for r in r.json()["revisions"]}
    assert revs[1]["review_state"] == "discarded"
    assert (revs[2]["review_state"], revs[2]["title"], revs[2]["original_reference"]) == (
        "draft",
        META["title"],
        "Rev. C",
    )
    stale = dv.client("fiona").generic(
        "POST", f"/api/documents/{doc.pk}/revisions/?row_version=0", pdfs.manual(), content_type="application/pdf"
    )
    assert stale.status_code == 409


def test_a_tampered_stored_file_is_set_aside_not_trusted_when_the_same_pdf_is_uploaded_again(dv):
    doc = new_document(dv)
    path = storage.blob_path(doc.revisions.get().blob)
    os.chmod(path, 0o640)
    path.write_bytes(b"%PDF-1.7 damaged")
    new_document(dv, meta=META | {"title": "Again"})
    assert path.read_bytes() == pdfs.manual()
    assert len(list(path.parent.glob("*.damaged-*"))) == 1


def test_deleting_a_project_with_documents_is_refused_and_keeps_everything(dv):
    new_document(dv)
    r = dv.client("owner").delete(f"/api/projects/{dv.project.pk}/")
    assert (r.status_code, r.json()["code"]) == (409, "has_documents")
    assert Project.objects.filter(pk=dv.project.pk).exists()
    assert len(files(dv.tmp / "storage")) == 1

"""Shared steps for the document tests (CP3.1): uploads through the API, extraction run in-process, publishing."""

from __future__ import annotations

import json
from urllib.parse import quote

from documents import extraction, services
from documents import synthetic as pdfs
from documents.models import Document, DocumentRevision

META = {"title": "AHU-H1 O&M manual", "category": "manual", "language": "en", "audience": "technicians"}


def upload(
    sv,
    who="fiona",
    body: bytes | None = None,
    meta: dict | None = None,
    filename="manual.pdf",
    content_type="application/pdf",
    project=None,
):
    """POST a PDF as the raw body. Returns the response."""
    project = project or sv.project
    m = META if meta is None else meta
    url = f"/api/projects/{project.pk}/documents/?meta={quote(json.dumps(m))}"
    return sv.client(who).generic(
        "POST",
        url,
        pdfs.manual() if body is None else body,
        content_type=content_type,
        HTTP_X_FILE_NAME=quote(filename),
    )


def upload_revision(sv, doc, who="fiona", body: bytes | None = None, meta: dict | None = None):
    doc.refresh_from_db()
    url = f"/api/documents/{doc.pk}/revisions/?row_version={doc.row_version}&meta={quote(json.dumps(meta or {}))}"
    return sv.client(who).generic(
        "POST", url, body or pdfs.manual(revision="C"), content_type="application/pdf", HTTP_X_FILE_NAME="rev.pdf"
    )


def extract_all() -> int:
    n = 0
    while extraction.run_next():
        n += 1
    return n


def new_document(sv, body: bytes | None = None, meta: dict | None = None, who="fiona") -> Document:
    r = upload(sv, who, body, meta)
    assert r.status_code == 201, r.content
    return Document.objects.get(pk=r.json()["id"])


def latest(doc: Document) -> DocumentRevision:
    return doc.revisions.order_by("-number").first()


def link(sv, doc, target, who="fiona", applies=None, reason=""):
    doc.refresh_from_db()
    body = {"row_version": doc.row_version, "target": target, "reason": reason}
    if applies is not None:
        body["applies"] = applies
    return sv.post(who, f"/api/documents/{doc.pk}/links/", body)


def publish(sv, rev, who="fiona", **kw):
    rev.refresh_from_db()
    return sv.post(who, f"/api/document-revisions/{rev.pk}/publish/", {"row_version": rev.row_version} | kw)


def published(sv, body: bytes | None = None, meta: dict | None = None, target=None) -> Document:
    """A document uploaded, extracted, linked (to sv.asset by default) and published by fiona."""
    doc = new_document(sv, body, meta)
    extract_all()
    target = target or {"kind": "asset", "id": str(sv.asset.pk)}
    assert link(sv, doc, target).status_code == 200
    r = publish(sv, latest(doc), applies=True)
    assert r.status_code == 200, r.content
    doc.refresh_from_db()
    return doc


def service_publish(sv, doc, user=None, **kw):
    rev = latest(doc)
    return services.publish(user or sv.fiona, rev.pk, rev.row_version, **{"applies": True} | kw)

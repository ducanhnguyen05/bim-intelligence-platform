"""Document write operations (ADR-007). Each runs in one transaction, takes its locks in the documented order
(projects/locks.py: 1, then 4b asset / 4e work order / 4g equipment type, 4h document, 4i revisions, 4j the
project-digest, quota and pending-upload advisory locks), checks the caller's role and the rows' state again under
those locks, and writes its history event in the same transaction.

Decisions (CP3-D3, D4, D8, D10 and the added safeguards):
- Owners and facility managers import PDFs (flow A). They may publish their own imports after confirming that the
  document applies to what it is linked to; there is no second reviewer for imports. Submitting for review is optional.
- A revision's file and identity never change. Its own metadata is edited only as a draft. Publication records what
  it was accepted for (`accepted_scope`) and copies its metadata to the document's effective values.
- A new revision is not current until it is published; publishing it supersedes the previous one in the same
  transaction. Re-publishing an old revision is not possible: upload it again as a new revision.
- After publication, links and effective metadata change only through explicit operations with a reason; adding a
  link or widening the audience of a published document needs a confirmation that it applies.
- The last link of a published document cannot be removed: withdraw it first.
- Nothing is deleted. Discarded, rejected, superseded and withdrawn revisions keep their bytes and history.
- One unpublished revision (draft or in review) per document at a time.
"""

from __future__ import annotations

import re
import uuid
from datetime import date

from django.conf import settings
from django.db import transaction
from django.db.models import Max, Sum
from django.http import Http404
from django.utils import timezone

from projects import access, locks, provenance
from projects.models import Project
from projects.storage import UploadRejected
from service.models import ServiceAsset, ServiceEvent, WorkOrder
from service.services import event as service_event
from service.services import normal_code

from . import storage
from .models import (
    AUDIENCES,
    CATEGORIES,
    LANGUAGES,
    TAGS,
    Audience,
    Category,
    Document,
    DocumentEvent,
    DocumentLink,
    DocumentRevision,
    EquipmentType,
)

R = DocumentRevision.Review
X = DocumentRevision.Extraction
Kind = DocumentEvent.Kind

TEXT_LIMITS = {"title": 200, "issuer": 200, "original_title": 300, "original_reference": 120,
               "source_reference": 500}  # fmt: skip
CHOICES = {"category": CATEGORIES, "language": LANGUAGES, "audience": AUDIENCES, "system_tag": TAGS}
REVISION_FIELDS = (*TEXT_LIMITS, *CHOICES, "issued_on")
EFFECTIVE_FIELDS = ("title", "category", "language", "issuer", "audience", "system_tag")
MAX_REASON = 2000
MAX_FILENAME = 255
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
EARLIEST = date(1900, 1, 1)


class DocumentError(Exception):
    """A refused operation: HTTP status, machine-readable code, message, and the row (if the caller may see it)."""

    def __init__(self, status: int, code: str, detail: str, row=None):
        super().__init__(detail)
        self.status, self.code, self.detail, self.row = status, code, detail, row


# --- shared steps -----------------------------------------------------------------------------------------------------


def event(project_id, actor, kind: str, *, document=None, revision=None, equipment_type=None, changes=None,
          reason: str = "", operation: str = "") -> DocumentEvent:  # fmt: skip
    assert (actor is None) == bool(operation), "an event has a person or an operation"
    return DocumentEvent.objects.create(
        project_id=project_id,
        document=document if document is not None else (revision.document if revision is not None else None),
        revision=revision,
        equipment_type=equipment_type,
        actor=actor,
        actor_name=actor.username if actor is not None else "",
        operation=operation,
        at=timezone.now(),
        kind=kind,
        changes=changes or {},
        reason=reason,
    )


def _begin(user, project_id, capability: str = "documents.manage") -> tuple[Project, str]:
    """Step 1: the membership lock, then the caller's role as it is now (404 non-member, 403 without capability)."""
    locks.membership(project_id, shared=True)
    project = Project.objects.filter(pk=project_id).first()
    if project is None or access.role_in(user, project) is None:
        raise Http404
    return project, access.require(user, project, capability)


def _project_id(model, pk):
    row = model.objects.filter(pk=pk).values("project_id").first()
    if row is None:
        raise Http404
    return row["project_id"]


def _document(pk) -> Document:
    return Document.objects.select_for_update(of=("self",)).get(pk=pk)


def _revision(pk) -> DocumentRevision:
    return DocumentRevision.objects.select_for_update(of=("self",)).select_related("blob").get(pk=pk)


NOUN = {Document: "document", DocumentRevision: "revision", EquipmentType: "equipment type", ServiceAsset: "asset"}


def _check_version(row, row_version) -> None:
    if type(row_version) is not int:
        raise DocumentError(400, "row_version_required", "Send the row_version you saw, as an integer.")
    if row_version != row.row_version:
        raise DocumentError(409, "stale", f"This {NOUN[type(row)]} was changed by someone else. Reload it and try "
                            "again.", row)  # fmt: skip


def _save(row, *fields) -> None:
    row.row_version += 1
    row.save(update_fields=[*fields, "row_version", *(["updated_at"] if hasattr(row, "updated_at") else [])])


def _reason(reason, required: bool = True) -> str:
    reason = (reason or "").strip()
    if required and not reason:
        raise DocumentError(400, "reason_required", "Give a reason.")
    if len(reason) > MAX_REASON or "\x00" in reason:
        raise DocumentError(400, "reason_invalid", f"The reason must be at most {MAX_REASON} characters.")
    return reason


def clean_filename(name: str) -> str:
    name = CONTROL.sub("", re.split(r"[\\/]", name or "")[-1]).strip()
    return name[:MAX_FILENAME] or "document.pdf"


def metadata(fields: dict, *, partial: bool) -> dict:
    """Validated revision metadata. Raises DocumentError (400) naming the field."""
    out = {}
    for name, value in fields.items():
        if name not in REVISION_FIELDS:
            raise DocumentError(400, "unknown_field", f"Unknown field: {name}.")
        if name in TEXT_LIMITS:
            if not isinstance(value, str) or "\x00" in value or len(value.strip()) > TEXT_LIMITS[name]:
                raise DocumentError(400, "invalid_" + name, f"{name}: text of at most {TEXT_LIMITS[name]} characters.")
            value = " ".join(value.split()) if name != "source_reference" else value.strip()
        elif name in CHOICES:
            if value not in CHOICES[name]:
                raise DocumentError(
                    400, "invalid_" + name, f"{name}: one of {', '.join(c or '(none)' for c in CHOICES[name])}."
                )
        elif name == "issued_on":
            value = _date(name, value)
        out[name] = value
    if not partial:
        for name in ("title", "category", "language"):
            if not out.get(name):
                raise DocumentError(400, "missing_" + name, f"{name} is required.")
    if out.get("title") == "" and "title" in out:
        raise DocumentError(400, "missing_title", "title is required.")
    return out


def _date(field, value):
    if value in (None, ""):
        return None
    try:
        d = date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        d = None
    if d is None or d < EARLIEST:
        raise DocumentError(400, "invalid_" + field, f"{field}: a date like 2026-12-31.")
    return d


def _package_rule(category: str, audience: str) -> None:
    if category == Category.OM_PACKAGE and audience != Audience.MANAGERS:
        raise DocumentError(400, "package_managers_only", "A combined O&M package is for owners and facility managers "
                            "only. Upload the part technicians need as its own document.")  # fmt: skip


# --- uploads (S2) -----------------------------------------------------------------------------------------------------


def precheck_upload(user, project: Project, declared: int) -> None:
    """Cheap answers before a byte is read: size, quota, pending uploads and disk space (re-checked under locks)."""
    if declared > settings.DOCUMENT_MAX_UPLOAD_BYTES:
        raise UploadRejected(413, "too_large", f"The file is larger than the "
                             f"{settings.DOCUMENT_MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.")  # fmt: skip
    if used_bytes(project.pk) + declared > settings.DOCUMENT_PROJECT_QUOTA_BYTES:
        raise quota_error()
    _check_pending(user, project)
    storage.check_capacity(declared)


def used_bytes(project_id) -> int:
    """The project's charge: every retained revision, even when identical bytes are stored once."""
    return DocumentRevision.objects.filter(project_id=project_id).aggregate(n=Sum("size_bytes"))["n"] or 0


def quota_error() -> UploadRejected:
    mb = settings.DOCUMENT_PROJECT_QUOTA_BYTES // (1024 * 1024)
    return UploadRejected(413, "quota_exceeded", f"This project's documents would exceed its {mb} MB quota.")


def _check_pending(user, project: Project) -> None:
    pending = DocumentRevision.objects.filter(
        extraction_state__in=DocumentRevision.PENDING_EXTRACTION, review_state__in=DocumentRevision.UNPUBLISHED
    )
    if pending.filter(uploaded_by=user).count() >= settings.DOCUMENT_MAX_PENDING_PER_USER:
        raise UploadRejected(429, "too_many_pending", "You already have documents waiting to be processed. Try "
                             "again when some have finished.")  # fmt: skip
    if pending.filter(project=project).count() >= settings.DOCUMENT_MAX_PENDING_PER_PROJECT:
        raise UploadRejected(429, "too_many_pending", "This project has many documents waiting to be processed. "
                             "Try again later.")  # fmt: skip


def _store(user, project: Project, staged: storage.Staged):
    """Under the locks (4j): quota, pending uploads and disk space again, then the verified blob."""
    storage.project_lock(storage.QUOTA_LOCK_NAMESPACE, project.pk)
    storage.project_lock(storage.PENDING_LOCK_NAMESPACE, user.pk)
    if used_bytes(project.pk) + staged.size > settings.DOCUMENT_PROJECT_QUOTA_BYTES:
        raise quota_error()
    _check_pending(user, project)
    storage.check_capacity(0)
    return storage.install(project.pk, staged)


def _new_revision(user, doc: Document, blob, size: int, filename: str, meta: dict) -> DocumentRevision:
    number = (doc.revisions.aggregate(n=Max("number"))["n"] or 0) + 1
    return DocumentRevision.objects.create(
        document=doc, project_id=doc.project_id, number=number, blob=blob, size_bytes=size,
        original_filename=clean_filename(filename), uploaded_by=user, uploaded_by_name=user.username, **meta,
    )  # fmt: skip


def create_document(user, project_id, meta: dict, staged: storage.Staged, filename: str) -> DocumentRevision:
    """A new document with its first revision (a queued draft). `staged` was streamed before the transaction."""
    meta = metadata(meta, partial=False)
    _package_rule(meta["category"], meta.get("audience", Audience.MANAGERS))
    with transaction.atomic():
        project, _ = _begin(user, project_id)
        blob = _store(user, project, staged)
        doc = Document.objects.create(project=project, created_by=user,
                                      **{f: meta[f] for f in EFFECTIVE_FIELDS if f in meta})  # fmt: skip
        rev = _new_revision(user, doc, blob, staged.size, filename, meta)
        event(project.pk, user, Kind.CREATED, document=doc, changes={"title": [None, doc.title]})
        event(project.pk, user, Kind.UPLOADED, revision=rev, changes={"number": [None, rev.number],
                                                                     "size_bytes": [None, rev.size_bytes]})  # fmt: skip
        provenance.taint(project.pk)  # an upload is private data: a synthetic demo project becomes private (ADR-005)
    return rev


def add_revision(user, doc_id, row_version, meta: dict, staged: storage.Staged, filename: str) -> DocumentRevision:
    """A new draft revision of an existing document. Its metadata starts as the document's effective metadata."""
    meta = metadata(meta, partial=True)
    with transaction.atomic():
        project, _ = _begin(user, _project_id(Document, doc_id))
        doc = _document(doc_id)  # 4h
        _check_version(doc, row_version)
        if doc.status != Document.Status.ACTIVE:
            raise DocumentError(409, "archived", "An archived document cannot get new revisions.", doc)
        if doc.revisions.filter(review_state__in=DocumentRevision.UNPUBLISHED).exists():
            raise DocumentError(409, "pending_revision", "This document already has a revision that is not published. "
                                "Publish, reject or discard it first.", doc)  # fmt: skip
        fields = {f: getattr(doc, f) for f in EFFECTIVE_FIELDS} | meta
        _package_rule(fields["category"], fields["audience"])
        blob = _store(user, project, staged)
        rev = _new_revision(user, doc, blob, staged.size, filename, fields)
        _save(doc)
        event(project.pk, user, Kind.UPLOADED, revision=rev, changes={"number": [None, rev.number],
                                                                     "size_bytes": [None, rev.size_bytes]})  # fmt: skip
        provenance.taint(project.pk)
    return rev


# --- drafts and review (S4) -------------------------------------------------------------------------------------------


def _revision_for_change(user, rev_id, row_version) -> tuple[Project, Document, DocumentRevision]:
    project, _ = _begin(user, _project_id(DocumentRevision, rev_id))
    doc_id = DocumentRevision.objects.filter(pk=rev_id).values_list("document_id", flat=True).first()
    doc = _document(doc_id)  # 4h, then 4i
    rev = _revision(rev_id)
    _check_version(rev, row_version)
    return project, doc, rev


def edit_revision(user, rev_id, row_version, fields: dict, reason: str = "") -> DocumentRevision:
    fields = metadata(fields, partial=True)
    with transaction.atomic():
        project, doc, rev = _revision_for_change(user, rev_id, row_version)
        if rev.review_state != R.DRAFT:
            raise DocumentError(409, "not_draft", "Only a draft's details can be changed.", rev)
        changes = {}
        for name, value in fields.items():
            old = getattr(rev, name)
            if old != value:
                changes[name] = [old.isoformat() if isinstance(old, date) else old,
                                 value.isoformat() if isinstance(value, date) else value]  # fmt: skip
                setattr(rev, name, value)
        if not changes:
            return rev
        _package_rule(rev.category, rev.audience)
        _save(rev, *fields)
        event(project.pk, user, Kind.EDITED, revision=rev, changes=changes, reason=_reason(reason, required=False))
    return rev


def retry_extraction(user, rev_id, row_version) -> DocumentRevision:
    with transaction.atomic():
        project, doc, rev = _revision_for_change(user, rev_id, row_version)
        if rev.review_state not in DocumentRevision.UNPUBLISHED or rev.extraction_state != X.FAILED:
            raise DocumentError(409, "not_failed", "Only a failed extraction of an unpublished revision can be "
                                "retried.", rev)  # fmt: skip
        rev.extraction_state, rev.attempts, rev.extraction_code, rev.extraction_detail = X.QUEUED, 0, "", ""
        _save(rev, "extraction_state", "attempts", "extraction_code", "extraction_detail")
        event(project.pk, user, Kind.RETRIED, revision=rev)
    return rev


def submit(user, rev_id, row_version, note: str = "") -> DocumentRevision:
    """Ask another owner or facility manager to review (optional for imports)."""
    with transaction.atomic():
        project, doc, rev = _revision_for_change(user, rev_id, row_version)
        if rev.review_state != R.DRAFT:
            raise DocumentError(409, "not_draft", "Only a draft can be submitted for review.", rev)
        if rev.extraction_state in (X.FAILED, X.UNSUPPORTED):  # it could never be published: nothing to review
            raise DocumentError(409, "extraction_" + rev.extraction_state, "This file cannot be published, so there is "
                                "nothing to review. Upload a readable PDF as a new revision.", rev)  # fmt: skip
        rev.review_state, rev.submitted_at = R.IN_REVIEW, timezone.now()
        _save(rev, "review_state", "submitted_at")
        event(project.pk, user, Kind.SUBMITTED, revision=rev, reason=_reason(note, required=False))
    return rev


def _stop_pending_extraction(rev: DocumentRevision) -> list[str]:
    """A revision that leaves review (discarded, rejected) stops waiting for extraction, in the same update: its
    extraction results freeze with it, and a worker still running on it finds it no longer owns the job."""
    if rev.extraction_state not in DocumentRevision.PENDING_EXTRACTION:
        return []
    rev.extraction_state, rev.extraction_code = X.FAILED, "cancelled"
    rev.extraction_detail = "Processing stopped: the revision was discarded or rejected."
    rev.claim_token = rev.heartbeat_at = rev.defer_until = None
    return ["extraction_state", "extraction_code", "extraction_detail", "claim_token", "heartbeat_at", "defer_until"]


def _active_links(doc: Document):
    return doc.links.filter(removed_at__isnull=True).select_related("equipment_type", "asset", "work_order")


def link_label(link: DocumentLink) -> dict:
    if link.to_project:
        return {"kind": "project"}
    if link.equipment_type_id:
        t = link.equipment_type
        return {"kind": "equipment_type", "id": str(t.pk), "code": t.code, "name": t.name}
    if link.asset_id:
        a = link.asset
        return {"kind": "asset", "id": str(a.pk), "code": a.code, "name": a.name}
    w = link.work_order
    return {"kind": "work_order", "id": str(w.pk), "number": w.number, "title": w.title}


def publish(user, rev_id, row_version, *, applies: bool, same_product: bool = False, reason: str = "",
            ) -> DocumentRevision:  # fmt: skip
    """Make a draft or reviewed revision the current one. The caller confirms that it applies to every current link,
    and, when the document already had a published revision, that this is a newer version of the same product."""
    with transaction.atomic():
        project, doc, rev = _revision_for_change(user, rev_id, row_version)
        if rev.review_state not in DocumentRevision.UNPUBLISHED:
            raise DocumentError(409, "not_publishable", "Only a draft or a revision in review can be published.", rev)
        if rev.origin != DocumentRevision.Origin.IMPORT and rev.uploaded_by_id == user.pk:
            raise DocumentError(403, "own_report", "Someone else has to review a report you submitted.", rev)
        if doc.status != Document.Status.ACTIVE:
            raise DocumentError(409, "archived", "This document is archived.", rev)
        if rev.extraction_state not in DocumentRevision.PUBLISHABLE_EXTRACTION:
            raise DocumentError(409, "extraction_" + rev.extraction_state, {
                X.QUEUED: "The file is still waiting to be processed.", X.RUNNING: "The file is being processed.",
                X.DEFERRED: "The file is waiting for disk space before it can be processed.",
                X.UNSUPPORTED: "This file is not supported (see the reason). It cannot be published.",
                X.FAILED: "This file could not be read. It cannot be published.",
            }[rev.extraction_state], rev)  # fmt: skip
        _package_rule(rev.category, rev.audience)
        links = list(_active_links(doc))
        if not links:
            raise DocumentError(409, "no_links", "Link the document to the building, an equipment type, an asset or a "
                                "work order before publishing it.", rev)  # fmt: skip
        if not applies:
            raise DocumentError(400, "confirm_applicability", "Confirm that this document applies to what it is "
                                "linked to.", rev)  # fmt: skip
        previous = doc.current_revision_id
        had_any = doc.revisions.filter(review_state__in=[R.PUBLISHED, R.SUPERSEDED, R.WITHDRAWN]).exists()
        if had_any and not same_product:
            raise DocumentError(
                400,
                "confirm_same_product",
                "Confirm that this is a newer version of the same product's document. "
                "A document for another product is a new document.",
                rev,
            )
        now = timezone.now()
        if previous is not None:
            old = _revision(previous)
            old.review_state, old.ended_at, old.ended_by_name = R.SUPERSEDED, now, user.username
            old.end_reason = f"Replaced by revision {rev.number}."
            _save(old, "review_state", "ended_at", "ended_by_name", "end_reason")
            event(
                project.pk, user, Kind.SUPERSEDED, revision=old, changes={"review_state": [R.PUBLISHED, R.SUPERSEDED]}
            )
        rev.accepted_scope = {
            **{f: getattr(rev, f) for f in EFFECTIVE_FIELDS},
            "original_title": rev.original_title, "original_reference": rev.original_reference,
            "issued_on": rev.issued_on.isoformat() if rev.issued_on else None,
            "source_reference": rev.source_reference,
            "links": [link_label(lk) for lk in links],
            "applicability_confirmed_by": user.username,
            "same_product_confirmed": bool(same_product) if had_any else None,
            "extraction": {"state": rev.extraction_state, "page_count": rev.page_count,
                           "pages_with_text": rev.pages_with_text},
        }  # fmt: skip
        old_state = rev.review_state
        rev.review_state, rev.decided_by, rev.decided_by_name, rev.decided_at = R.PUBLISHED, user, user.username, now
        rev.applicability_confirmed_at, rev.decision_reason = now, _reason(reason, required=False)
        _save(rev, "accepted_scope", "review_state", "decided_by", "decided_by_name", "decided_at",
              "applicability_confirmed_at", "decision_reason")  # fmt: skip
        changes = {
            f: [getattr(doc, f), getattr(rev, f)] for f in EFFECTIVE_FIELDS if getattr(doc, f) != getattr(rev, f)
        }
        for f in EFFECTIVE_FIELDS:
            setattr(doc, f, getattr(rev, f))
        doc.current_revision = rev
        _save(doc, *EFFECTIVE_FIELDS, "current_revision")
        event(project.pk, user, Kind.PUBLISHED, revision=rev, reason=rev.decision_reason,
              changes={"review_state": [old_state, R.PUBLISHED], **changes})  # fmt: skip
    return rev


def reject(user, rev_id, row_version, reason: str) -> DocumentRevision:
    reason = _reason(reason)
    with transaction.atomic():
        project, doc, rev = _revision_for_change(user, rev_id, row_version)
        if rev.review_state != R.IN_REVIEW:
            raise DocumentError(409, "not_in_review", "Only a revision in review can be rejected.", rev)
        rev.review_state, rev.decided_by, rev.decided_by_name = R.REJECTED, user, user.username
        rev.decided_at, rev.decision_reason = timezone.now(), reason
        stopped = _stop_pending_extraction(rev)
        _save(rev, "review_state", "decided_by", "decided_by_name", "decided_at", "decision_reason", *stopped)
        event(project.pk, user, Kind.REJECTED, revision=rev, reason=reason)
    return rev


def discard(user, rev_id, row_version, reason: str) -> DocumentRevision:
    """Give up a draft. Its bytes and history are kept (CP3-D10)."""
    reason = _reason(reason)
    with transaction.atomic():
        project, doc, rev = _revision_for_change(user, rev_id, row_version)
        if rev.review_state != R.DRAFT:
            raise DocumentError(409, "not_draft", "Only a draft can be discarded.", rev)
        rev.review_state, rev.ended_at, rev.ended_by_name, rev.end_reason = (
            R.DISCARDED,
            timezone.now(),
            user.username,
            reason,
        )
        stopped = _stop_pending_extraction(rev)
        _save(rev, "review_state", "ended_at", "ended_by_name", "end_reason", *stopped)
        event(project.pk, user, Kind.DISCARDED, revision=rev, reason=reason)
    return rev


def _end_current(user, project, doc: Document, reason: str) -> None:
    rev = _revision(doc.current_revision_id)
    rev.review_state, rev.ended_at, rev.ended_by_name, rev.end_reason = (
        R.WITHDRAWN,
        timezone.now(),
        user.username,
        reason,
    )
    _save(rev, "review_state", "ended_at", "ended_by_name", "end_reason")
    doc.current_revision = None
    _save(doc, "current_revision")
    event(project.pk, user, Kind.WITHDRAWN, revision=rev, reason=reason,
          changes={"review_state": [R.PUBLISHED, R.WITHDRAWN]})  # fmt: skip


def withdraw(user, doc_id, row_version, reason: str) -> Document:
    """The current revision stops being available at once (to search, technicians and links). Copies already
    downloaded cannot be recalled."""
    reason = _reason(reason)
    with transaction.atomic():
        project, _ = _begin(user, _project_id(Document, doc_id))
        doc = _document(doc_id)
        _check_version(doc, row_version)
        if doc.current_revision_id is None:
            raise DocumentError(409, "not_published", "This document has no published revision.", doc)
        _end_current(user, project, doc, reason)
    return doc


def archive(user, doc_id, row_version, reason: str) -> Document:
    """Take a document out of use for good: its current revision is withdrawn and an unpublished one discarded. History,
    bytes and links stay; the document is then frozen."""
    reason = _reason(reason)
    with transaction.atomic():
        project, _ = _begin(user, _project_id(Document, doc_id))
        doc = _document(doc_id)
        _check_version(doc, row_version)
        if doc.status != Document.Status.ACTIVE:
            raise DocumentError(409, "archived", "This document is already archived.", doc)
        if doc.current_revision_id is not None:
            _end_current(user, project, doc, reason)
        for rev in doc.revisions.select_for_update().filter(review_state=R.DRAFT).order_by("pk"):
            rev.review_state, rev.ended_at, rev.ended_by_name, rev.end_reason = (R.DISCARDED, timezone.now(),
                                                                                 user.username, reason)  # fmt: skip
            _save(rev, "review_state", "ended_at", "ended_by_name", "end_reason", *_stop_pending_extraction(rev))
            event(project.pk, user, Kind.DISCARDED, revision=rev, reason=reason)
        for rev in doc.revisions.select_for_update().filter(review_state=R.IN_REVIEW).order_by("pk"):
            rev.review_state, rev.decided_by, rev.decided_by_name = R.REJECTED, user, user.username
            rev.decided_at, rev.decision_reason = timezone.now(), reason
            stopped = _stop_pending_extraction(rev)
            _save(rev, "review_state", "decided_by", "decided_by_name", "decided_at", "decision_reason", *stopped)
            event(project.pk, user, Kind.REJECTED, revision=rev, reason=reason)
        doc.status, doc.archived_at, doc.archived_by = Document.Status.ARCHIVED, timezone.now(), user
        _save(doc, "status", "archived_at", "archived_by")
        event(project.pk, user, Kind.ARCHIVED, document=doc, reason=reason)
    return doc


def correct(user, doc_id, row_version, fields: dict, reason: str, *, applies: bool = False) -> Document:
    """A deliberate change of a document's effective metadata (a typo, a wrong tag, the audience). The accepted
    record of each revision stays as it was. Widening the audience of a published document needs a confirmation."""
    reason = _reason(reason)
    unknown = set(fields) - set(EFFECTIVE_FIELDS)
    if unknown:
        raise DocumentError(400, "unknown_field", f"Unknown or unchangeable field: {', '.join(sorted(unknown))}.")
    fields = metadata(fields, partial=True)
    with transaction.atomic():
        project, _ = _begin(user, _project_id(Document, doc_id))
        doc = _document(doc_id)
        _check_version(doc, row_version)
        if doc.status != Document.Status.ACTIVE:
            raise DocumentError(409, "archived", "An archived document cannot be changed.", doc)
        changes = {f: [getattr(doc, f), v] for f, v in fields.items() if getattr(doc, f) != v}
        if not changes:
            return doc
        new = {f: changes[f][1] if f in changes else getattr(doc, f) for f in EFFECTIVE_FIELDS}
        _package_rule(new["category"], new["audience"])
        widening = changes.get("audience", [None, None])[1] == Audience.TECHNICIANS
        if widening and doc.current_revision_id is not None and not applies:
            raise DocumentError(400, "confirm_applicability", "Confirm that technicians with relevant work should see "
                                "this document.", doc)  # fmt: skip
        for f, (_old, v) in changes.items():
            setattr(doc, f, v)
        _save(doc, *changes)
        event(project.pk, user, Kind.CORRECTED, document=doc, changes=changes, reason=reason)
    return doc


# --- links (S4) ------------------------------------------------------------------------------------------------------


def add_link(user, doc_id, row_version, target: dict, *, applies: bool = False, reason: str = "") -> DocumentLink:
    """Link a document to the project (building), an equipment type, an asset or a work order of its project. For a
    published document this widens who can see it: it needs a confirmation and a reason."""
    kind, target_id = target.get("kind"), target.get("id")
    if kind not in ("project", "equipment_type", "asset", "work_order"):
        raise DocumentError(400, "invalid_target", "Link to project, equipment_type, asset or work_order.")
    with transaction.atomic():
        project, _ = _begin(user, _project_id(Document, doc_id))
        fields = {"to_project": True}
        if kind == "equipment_type":
            t = EquipmentType.objects.select_for_update().filter(pk=target_id, project=project).first()  # 4g
            if t is None:
                raise DocumentError(400, "invalid_target", "No such equipment type in this project.")
            fields = {"equipment_type": t}
        elif kind == "asset":
            a = ServiceAsset.objects.filter(pk=target_id, project=project).first()
            if a is None:
                raise DocumentError(400, "invalid_target", "No such asset in this project.")
            ServiceAsset.objects.raw("SELECT id FROM service_asset WHERE id = %s FOR SHARE", [a.pk])[0]  # 4b
            fields = {"asset": a}
        elif kind == "work_order":
            w = WorkOrder.objects.filter(pk=target_id, project=project).first()
            if w is None:
                raise DocumentError(400, "invalid_target", "No such work order in this project.")
            WorkOrder.objects.raw("SELECT id FROM work_order WHERE id = %s FOR SHARE", [w.pk])[0]  # 4e
            fields = {"work_order": w}
        doc = _document(doc_id)  # 4h
        _check_version(doc, row_version)
        if doc.status != Document.Status.ACTIVE:
            raise DocumentError(409, "archived", "An archived document cannot be linked.", doc)
        published = doc.current_revision_id is not None
        if published and not applies:
            raise DocumentError(400, "confirm_applicability", "Confirm that the published revision applies to this "
                                "target too.", doc)  # fmt: skip
        reason = _reason(reason, required=published)
        if _active_links(doc).filter(**fields).exists():
            raise DocumentError(409, "already_linked", "The document is already linked to this.", doc)
        link = DocumentLink.objects.create(document=doc, project=project, created_by_name=user.username, **fields)
        link = DocumentLink.objects.select_related("equipment_type", "asset", "work_order").get(pk=link.pk)
        _save(doc)
        event(project.pk, user, Kind.LINKED, document=doc, changes={"link": [None, link_label(link)]}, reason=reason)
    return link


def remove_link(user, link_id, row_version, reason: str = "") -> Document:
    """Unlink. Access through the link ends at once. The last link of a published document cannot be removed."""
    with transaction.atomic():
        project, _ = _begin(user, _project_id(DocumentLink, link_id))
        doc_id = DocumentLink.objects.filter(pk=link_id).values_list("document_id", flat=True).first()
        doc = _document(doc_id)
        _check_version(doc, row_version)
        link = DocumentLink.objects.select_for_update(of=("self",)).select_related(
            "equipment_type", "asset", "work_order").get(pk=link_id)  # fmt: skip
        if link.removed_at is not None:
            raise DocumentError(409, "already_removed", "This link was already removed.", doc)
        published = doc.current_revision_id is not None
        reason = _reason(reason, required=published)
        if published and _active_links(doc).count() == 1:
            raise DocumentError(409, "last_link", "A published document needs at least one link. Withdraw it first, "
                                "or add another link.", doc)  # fmt: skip
        link.removed_at, link.removed_by_name = timezone.now(), user.username
        link.save(update_fields=["removed_at", "removed_by_name"])
        _save(doc)
        event(project.pk, user, Kind.UNLINKED, document=doc, changes={"link": [link_label(link), None]}, reason=reason)
    return doc


# --- equipment types (S4) ---------------------------------------------------------------------------------------------

TYPE_TEXT = {"name": 200, "manufacturer": 200, "model_designation": 200, "notes": 10_000}


def _type_fields(fields: dict, *, partial: bool) -> dict:
    out = {}
    for name, value in fields.items():
        if name == "code":
            if not isinstance(value, str):
                raise DocumentError(400, "invalid_code", "code: text.")
            from service.services import ServiceError

            try:
                out["code"] = normal_code(value)
            except ServiceError as e:
                raise DocumentError(400, "invalid_code", e.detail) from e
        elif name in TYPE_TEXT:
            if not isinstance(value, str) or "\x00" in value or len(value.strip()) > TYPE_TEXT[name]:
                raise DocumentError(400, "invalid_" + name, f"{name}: text of at most {TYPE_TEXT[name]} characters.")
            out[name] = value.strip() if name == "notes" else " ".join(value.split())
        else:
            raise DocumentError(400, "unknown_field", f"Unknown field: {name}.")
    if not partial:
        for name in ("code", "name", "manufacturer", "model_designation"):
            if not out.get(name):
                raise DocumentError(400, "missing_" + name, f"{name} is required.")
    for name in ("name", "manufacturer", "model_designation"):
        if name in out and not out[name]:
            raise DocumentError(400, "missing_" + name, f"{name} is required.")
    return out


def create_type(user, project_id, fields: dict) -> EquipmentType:
    fields = _type_fields(fields, partial=False)
    with transaction.atomic():
        project, _ = _begin(user, project_id)
        locks.service_registration(project.pk)  # 4a: codes are decided one after the other
        if EquipmentType.objects.filter(project=project, code=fields["code"]).exists():
            raise DocumentError(409, "code_exists", "This code is already used by another equipment type.")
        t = EquipmentType.objects.create(project=project, created_by=user, **fields)
        event(project.pk, user, Kind.TYPE_CREATED, equipment_type=t, changes={k: [None, v] for k, v in fields.items()})
    return t


def update_type(user, type_id, row_version, fields: dict, reason: str = "") -> EquipmentType:
    """Edit a type. Assets keep their type; if the change makes it a different product, create a new type instead."""
    fields = _type_fields(fields, partial=True)
    with transaction.atomic():
        project, _ = _begin(user, _project_id(EquipmentType, type_id))
        if "code" in fields:
            locks.service_registration(project.pk)
        t = EquipmentType.objects.select_for_update().get(pk=type_id)
        _check_version(t, row_version)
        changes = {k: [getattr(t, k), v] for k, v in fields.items() if getattr(t, k) != v}
        if not changes:
            return t
        if (
            "code" in changes
            and EquipmentType.objects.filter(project=project, code=fields["code"]).exclude(pk=t.pk).exists()
        ):
            raise DocumentError(409, "code_exists", "This code is already used by another equipment type.", t)
        for k, (_o, v) in changes.items():
            setattr(t, k, v)
        _save(t, *changes)
        event(project.pk, user, Kind.TYPE_EDITED, equipment_type=t, changes=changes, reason=_reason(reason, False))
    return t


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z]", "", (s or "").lower())


def type_mismatch(asset: ServiceAsset, t: EquipmentType) -> list[str]:
    """Fields where what was entered on the asset disagrees with the type (empty values do not disagree)."""
    out = []
    if asset.manufacturer and _norm(asset.manufacturer) != _norm(t.manufacturer):
        out.append("manufacturer")
    if asset.model_number and _norm(asset.model_number) != _norm(t.model_designation):
        out.append("model_number")
    return out


def assign_type(user, asset_id, row_version, type_id, *, confirm_mismatch: bool = False, reason: str = "",
                ) -> ServiceAsset:  # fmt: skip
    """Set (or clear, with type_id None) an asset's verified equipment type. Never inferred: a person chooses it, and
    a disagreement with the asset's manufacturer or model number must be confirmed explicitly."""
    from service.services import ServiceError
    from service.services import _check_version as asset_version

    with transaction.atomic():
        project, _ = _begin(user, _project_id(ServiceAsset, asset_id))
        asset = ServiceAsset.objects.select_for_update(of=("self",)).select_related("equipment_type").get(pk=asset_id)
        try:
            asset_version(asset, row_version)
        except ServiceError as e:
            raise DocumentError(e.status, e.code, e.detail, asset) from e
        if asset.status == ServiceAsset.Status.RETIRED:
            raise DocumentError(409, "asset_retired", "A retired asset cannot be changed.", asset)
        new = None
        if type_id is not None:
            new = EquipmentType.objects.select_for_update().filter(pk=type_id, project=project).first()  # 4g
            if new is None:
                raise DocumentError(400, "invalid_type", "No such equipment type in this project.")
            mismatch = type_mismatch(asset, new)
            if mismatch and not confirm_mismatch:
                fields = " and ".join(m.replace("_", " ") for m in mismatch)
                detail = f"The asset's {fields} differ from this type. Check the equipment, then confirm."
                raise DocumentError(409, "type_mismatch", detail, asset)
        old = asset.equipment_type
        if (old.pk if old else None) == (new.pk if new else None):
            return asset
        label = lambda t: {"id": str(t.pk), "code": t.code, "name": t.name} if t else None  # noqa: E731
        asset.equipment_type = new
        asset.row_version += 1
        asset.save(update_fields=["equipment_type", "row_version", "updated_at"])
        service_event(asset, user, ServiceEvent.Kind.EDIT, {"equipment_type": [label(old), label(new)]},
                      _reason(reason, required=False))  # fmt: skip
    return asset


# --- warranty (CP3-D8) ------------------------------------------------------------------------------------------

WARRANTY_TEXT = {"warranty_issuer": 200, "warranty_contact": 300}


def warranty_evidence(asset: ServiceAsset) -> dict | None:
    """Whether the chosen certificate still backs the dates: `current`, or `needs_review` with why. Derived when read,
    so ending a revision never rewrites the asset; the source itself is kept."""
    rev = asset.warranty_source
    if rev is None:
        return None
    doc = rev.document
    reasons = []
    if rev.review_state != R.PUBLISHED or doc.current_revision_id != rev.pk:
        reasons.append("superseded" if rev.review_state == R.SUPERSEDED else
                       "withdrawn" if rev.review_state == R.WITHDRAWN else "not_current")  # fmt: skip
    if doc.status != Document.Status.ACTIVE:
        reasons.append("archived")
    if not doc.links.filter(asset=asset, removed_at__isnull=True).exists():
        reasons.append("unlinked")
    if doc.category != Category.WARRANTY:
        reasons.append("not_warranty")
    return {"state": "needs_review" if reasons else "current", "reasons": reasons}


def _shown(v):
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, DocumentRevision):
        return {"revision": str(v.pk), "number": v.number}
    return v


def set_warranty(user, asset_id, row_version, fields: dict, reason: str = "") -> ServiceAsset:
    """Set the asset's primary warranty: dates, issuer, contact and the certificate revision they come from.

    A new source must be the current published revision of a `warranty` document linked to this asset. Dates are what
    a person read from it; nothing is inferred. Unknown stays empty."""
    from service.services import ServiceError
    from service.services import _check_version as asset_version

    allowed = {"warranty_from", "warranty_until", "warranty_issuer", "warranty_contact", "source_revision_id"}
    unknown = set(fields) - allowed
    if unknown:
        raise DocumentError(400, "unknown_field", f"Unknown field: {', '.join(sorted(unknown))}.")
    clean = {}
    for name in ("warranty_from", "warranty_until"):
        if name in fields:
            clean[name] = _date(name, fields[name])
    for name, limit in WARRANTY_TEXT.items():
        if name in fields:
            v = fields[name]
            if not isinstance(v, str) or "\x00" in v or len(v.strip()) > limit:
                raise DocumentError(400, "invalid_" + name, f"{name}: text of at most {limit} characters.")
            clean[name] = " ".join(v.split())
    with transaction.atomic():
        project, _ = _begin(user, _project_id(ServiceAsset, asset_id))
        asset = ServiceAsset.objects.select_for_update(of=("self",)).select_related("warranty_source").get(pk=asset_id)
        try:
            asset_version(asset, row_version)
        except ServiceError as e:
            raise DocumentError(e.status, e.code, e.detail, asset) from e
        if asset.status == ServiceAsset.Status.RETIRED:
            raise DocumentError(409, "asset_retired", "A retired asset cannot be changed.", asset)
        if "source_revision_id" in fields:
            sid = fields["source_revision_id"]
            if sid is None:
                clean["warranty_source"] = None
            else:
                try:
                    sid = str(uuid.UUID(sid))
                except (TypeError, ValueError, AttributeError):
                    raise DocumentError(
                        400, "invalid_source", "Choose a warranty certificate of this project."
                    ) from None
                doc_id = (
                    DocumentRevision.objects.filter(pk=sid, project=project)
                    .values_list("document_id", flat=True)
                    .first()
                )
                if doc_id is None:
                    raise DocumentError(400, "invalid_source", "Choose a warranty certificate of this project.")
                doc = Document.objects.select_for_update().get(pk=doc_id)  # 4h (after the asset, 4b)
                rev = DocumentRevision.objects.get(pk=sid)
                if (doc.current_revision_id != rev.pk or rev.review_state != R.PUBLISHED
                        or doc.category != Category.WARRANTY or doc.status != Document.Status.ACTIVE
                        or not doc.links.filter(asset=asset, removed_at__isnull=True).exists()):  # fmt: skip
                    raise DocumentError(400, "invalid_source", "The source must be the published revision of a "
                                        "warranty document linked to this asset.")  # fmt: skip
                clean["warranty_source"] = rev
        start = clean.get("warranty_from", asset.warranty_from)
        end = clean.get("warranty_until", asset.warranty_until)
        if start and end and start > end:
            raise DocumentError(400, "warranty_dates", "The warranty cannot end before it starts.")
        changes = {}
        for name, value in clean.items():
            old = getattr(asset, name)
            if old != value:
                changes[name] = [_shown(old), _shown(value)]
                setattr(asset, name, value)
        if not changes:
            return asset
        asset.row_version += 1
        asset.save(update_fields=[*clean, "row_version", "updated_at"])
        service_event(asset, user, ServiceEvent.Kind.EDIT, changes, _reason(reason, required=False))
    return asset

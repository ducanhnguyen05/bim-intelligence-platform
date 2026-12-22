"""What callers see of documents (ADR-007): JSON shapes, by role. Rows come from policy.py scopes only.

Owners and facility managers see everything: drafts, history, accepted scopes, links with their ids, uploader names
and the extraction details. A technician sees a short form of the current revision and the links that make it
visible to them, nothing about other revisions, other assets, orders or people.
"""

from __future__ import annotations

from django.conf import settings
from django.db.models import Count, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce

from service.models import ServiceAsset

from . import policy, services
from .models import Document, DocumentEvent, DocumentLink, DocumentRevision, EquipmentType

R = DocumentRevision.Review


def _at(v):
    return v.isoformat() if v else None


def revision_item(rev: DocumentRevision, manager: bool) -> dict:
    item = {
        "id": str(rev.pk),
        "number": rev.number,
        "title": rev.title,
        "category": rev.category,
        "language": rev.language,
        "issuer": rev.issuer,
        "audience": rev.audience,
        "system_tag": rev.system_tag,
        "original_title": rev.original_title,
        "original_reference": rev.original_reference,
        "issued_on": _at(rev.issued_on),
        "review_state": rev.review_state,
        "extraction_state": rev.extraction_state,
        "page_count": rev.page_count,
        "pages_with_text": rev.pages_with_text,
        "size_bytes": rev.size_bytes,
        "published_at": _at(rev.decided_at) if rev.review_state in (R.PUBLISHED, R.SUPERSEDED, R.WITHDRAWN) else None,
    }
    if not manager:
        return item
    return item | {
        "origin": rev.origin,
        "source_reference": rev.source_reference,
        "original_filename": rev.original_filename,
        "uploaded_by": rev.uploaded_by_name,
        "uploaded_at": _at(rev.uploaded_at),
        "submitted_at": _at(rev.submitted_at),
        "decided_by": rev.decided_by_name or None,
        "decided_at": _at(rev.decided_at),
        "decision_reason": rev.decision_reason,
        "ended_at": _at(rev.ended_at),
        "ended_by": rev.ended_by_name or None,
        "end_reason": rev.end_reason,
        "extraction_code": rev.extraction_code,
        "extraction_detail": rev.extraction_detail,
        "extraction_attempts": rev.attempts,
        "extracted_at": _at(rev.extracted_at),
        "engine": rev.engine,
        "text_chars": rev.text_chars,
        "accepted_scope": rev.accepted_scope,
        "row_version": rev.row_version,
    }


def link_item(link: DocumentLink, manager: bool) -> dict:
    item = services.link_label(link)
    if manager:
        item |= {"link_id": str(link.pk), "created_by": link.created_by_name, "created_at": _at(link.created_at)}
    return item


def _links_by_document(user, project, role, doc_ids) -> dict:
    out: dict = {}
    qs = policy.links(user, project, role).filter(document_id__in=doc_ids)
    for link in qs.select_related("equipment_type", "asset", "work_order").order_by("created_at", "pk"):
        out.setdefault(link.document_id, []).append(link_item(link, policy.manages(role)))
    return out


def document_items(user, project, role: str, docs) -> list[dict]:
    docs = list(docs)
    manager = policy.manages(role)
    links = _links_by_document(user, project, role, [d.pk for d in docs])
    pending = {}
    if manager:
        rows = DocumentRevision.objects.filter(document__in=docs, review_state__in=DocumentRevision.UNPUBLISHED)
        pending = {r.document_id: r for r in rows}
    out = []
    for d in docs:
        item = {
            "id": str(d.pk),
            "title": d.title,
            "category": d.category,
            "language": d.language,
            "issuer": d.issuer,
            "audience": d.audience,
            "system_tag": d.system_tag,
            "status": d.status,
            "current_revision": revision_item(d.current_revision, manager) if d.current_revision_id else None,
            "links": links.get(d.pk, []),
        }
        if manager:
            p = pending.get(d.pk)
            item |= {
                "pending_revision": revision_item(p, True) if p else None,
                "row_version": d.row_version,
                "updated_at": _at(d.updated_at),
            }
        out.append(item)
    return out


def document_detail(user, doc: Document, role: str) -> dict:
    project = doc.project
    item = document_items(user, project, role, [doc])[0]
    if not policy.manages(role):
        return item
    revs = doc.revisions.select_related("blob").order_by("-number")
    used_by = ServiceAsset.objects.filter(warranty_source__document=doc).order_by("code")
    return item | {
        "revisions": [revision_item(r, True) for r in revs],
        "archived_at": _at(doc.archived_at),
        "archived_by": doc.archived_by.username if doc.archived_by else None,
        "created_at": _at(doc.created_at),
        "created_by": doc.created_by.username if doc.created_by else None,
        "warranty_of": [
            {"id": str(a.pk), "code": a.code, "name": a.name, "revision": str(a.warranty_source_id)} for a in used_by
        ],
    }


def event_items(qs, limit: int = 500) -> list[dict]:
    return [
        {
            "at": _at(e.at),
            "kind": e.kind,
            "actor": e.actor_name or None,
            "operation": e.operation or None,
            "revision": e.revision.number if e.revision_id else None,
            "changes": e.changes,
            "reason": e.reason,
        }
        for e in qs.select_related("revision").order_by("-at", "-pk")[:limit]
    ]


def document_events(doc: Document) -> list[dict]:
    return event_items(DocumentEvent.objects.filter(document=doc))


def type_items(types) -> list[dict]:
    types = types.annotate(
        n_assets=Count("assets", filter=~Q(assets__status=ServiceAsset.Status.RETIRED), distinct=True),
        n_documents=Coalesce(
            Subquery(
                DocumentLink.objects.filter(equipment_type=OuterRef("pk"), removed_at__isnull=True)
                .order_by()
                .values("equipment_type")
                .annotate(n=Count("document", distinct=True))
                .values("n")
            ),
            0,
        ),
    )
    return [
        {
            "id": str(t.pk),
            "code": t.code,
            "name": t.name,
            "manufacturer": t.manufacturer,
            "model_designation": t.model_designation,
            "notes": t.notes,
            "assets": t.n_assets,
            "documents": t.n_documents,
            "row_version": t.row_version,
        }
        for t in types
    ]


def type_detail(t: EquipmentType) -> dict:
    item = type_items(EquipmentType.objects.filter(pk=t.pk))[0]
    assets = t.assets.order_by("code").only("id", "code", "name", "status")
    return item | {
        "asset_list": [{"id": str(a.pk), "code": a.code, "name": a.name, "status": a.status} for a in assets[:500]],
        "events": event_items(DocumentEvent.objects.filter(equipment_type=t), 200),
    }


def short_type(t: EquipmentType | None) -> dict | None:
    if t is None:
        return None
    return {"id": str(t.pk), "code": t.code, "name": t.name, "manufacturer": t.manufacturer,
            "model_designation": t.model_designation}  # fmt: skip


def asset_additions(a: ServiceAsset, manager: bool) -> dict:
    """Fields of the asset detail that come with documents (CP3-D8): the verified type, the warranty start for
    everyone who sees the asset; issuer, contact and the certificate it comes from for managers."""
    a = ServiceAsset.objects.select_related("equipment_type", "warranty_source__document").get(pk=a.pk)
    item = {"equipment_type": short_type(a.equipment_type), "warranty_from": _at(a.warranty_from)}
    if not manager:
        return item
    src = a.warranty_source
    return item | {
        "warranty_issuer": a.warranty_issuer,
        "warranty_contact": a.warranty_contact,
        "warranty_source": None
        if src is None
        else {
            "document": str(src.document_id),
            "title": src.document.title,
            "revision": str(src.pk),
            "number": src.number,
        },  # fmt: skip
        "warranty_evidence": services.warranty_evidence(a),
    }


def summary(project) -> dict:
    """Counts for owners and facility managers (badges) and the quota."""
    revs = DocumentRevision.objects.filter(project=project)
    docs = Document.objects.filter(project=project)
    return {
        "documents": docs.filter(status=Document.Status.ACTIVE).count(),
        "published": docs.filter(current_revision__isnull=False).count(),
        "drafts": revs.filter(review_state=R.DRAFT).count(),
        "in_review": revs.filter(review_state=R.IN_REVIEW).count(),
        "processing": revs.filter(
            review_state__in=DocumentRevision.UNPUBLISHED, extraction_state__in=DocumentRevision.PENDING_EXTRACTION
        ).count(),  # fmt: skip
        "failed": revs.filter(
            review_state__in=DocumentRevision.UNPUBLISHED, extraction_state__in=["failed", "unsupported"]
        ).count(),  # fmt: skip
        "used_bytes": services.used_bytes(project.pk),
        "quota_bytes": settings.DOCUMENT_PROJECT_QUOTA_BYTES,
        "max_upload_bytes": settings.DOCUMENT_MAX_UPLOAD_BYTES,
    }

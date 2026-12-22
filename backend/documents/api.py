"""REST API for operational documents (ADR-007): thin views over policy.py (who sees what), read.py, services.py
and search.py. Conventions as in service/api.py: session + CSRF, JSON bodies, row_version on every change, and 4xx
with {code, detail}; a refused change also returns the row as the caller may see it now.

Uploads send the PDF as the raw request body (Content-Type: application/pdf or application/octet-stream), the file
name in X-File-Name (URL-encoded, display only) and the metadata as one URL-encoded JSON object in the `meta` query
parameter. Every check that needs no body runs before a byte is read: session and CSRF, membership (404), role (403),
content type (415), declared length (411, 413), metadata (400), quota (413), pending uploads (429), disk space (507).

Files are served only through the API, to a caller allowed to see that revision at the time of the request:
Content-Type application/pdf, `inline` or `attachment`, `Cache-Control: private, no-store`, nosniff. There is no
public file URL, and no token in any URL.
"""

from __future__ import annotations

import json
from urllib.parse import quote, unquote

from django.conf import settings
from django.http import FileResponse, Http404
from rest_framework.exceptions import ParseError, PermissionDenied
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from projects import access
from projects.api import DeferredBodyParser, json_object
from projects.storage import UploadRejected
from service import policy as service_policy
from service import read as service_read
from service.api import Pagination, row_version, to_bool, to_uuid
from service.models import ServiceAsset

from . import policy, read, search, services, storage
from .models import Document, DocumentLink, DocumentPage, DocumentRevision, EquipmentType
from .services import DocumentError

R = DocumentRevision.Review
X = DocumentRevision.Extraction
UPLOAD_CHUNK = 1024 * 1024
UPLOAD_TYPES = {"application/pdf", "application/octet-stream"}
MAX_META = 8 * 1024
PAGES_PER_REQUEST = 20


class PdfBodyParser(DeferredBodyParser):
    media_type = "application/pdf"


def current_row(error: DocumentError, user) -> dict:
    """The conflicting row as the caller may see it now, or nothing when they no longer may."""
    try:
        if isinstance(error.row, Document):
            doc, role = policy.visible_document(user, error.row.pk)
            return {"document": read.document_detail(user, doc, role)}
        if isinstance(error.row, DocumentRevision):
            rev, role = policy.visible_revision(user, error.row.pk)
            return {"revision": read.revision_item(rev, policy.manages(role))}
        if isinstance(error.row, EquipmentType):
            return {"equipment_type": read.type_detail(error.row)}
        if isinstance(error.row, ServiceAsset):
            asset, role = service_policy.visible_asset(user, error.row.pk)
            return {"asset": asset_detail(user, asset, role)}
    except (Http404, PermissionDenied):
        pass
    return {}


def asset_detail(user, asset, role) -> dict:
    return service_read.asset_detail(user, asset, role)


class DocumentView(APIView):
    def handle_exception(self, exc):
        if isinstance(exc, UploadRejected):
            return Response({"code": exc.code, "detail": exc.message}, status=exc.status)
        if isinstance(exc, search.QueryError):
            return Response({"code": "invalid_query", "detail": str(exc)}, status=400)
        if not isinstance(exc, DocumentError):
            return super().handle_exception(exc)
        body = {"code": exc.code, "detail": exc.detail}
        if exc.row is not None:
            body |= current_row(exc, self.request.user)
        return Response(body, status=exc.status)

    def project_and_role(self, request, pk, capability="documents.view"):
        project = access.get_project(request.user, pk)
        return project, access.require(request.user, project, capability)


def reason(data, field="reason") -> str:
    value = data.get(field, "")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ParseError({field: "Must be text."})
    return value


def flag(data, field) -> bool:
    return to_bool(field, data[field]) if field in data else False


# --- uploads ---------------------------------------------------------------------------------------------------------


class Upload:
    """Shared upload steps. The body is read only after `prechecked()` passed."""

    parser_classes = [DeferredBodyParser, PdfBodyParser]

    def get_throttles(self):
        if self.request.method == "POST":
            self.throttle_scope = "documents"
            return [ScopedRateThrottle()]
        return []

    def prechecked(self, request, project) -> tuple[dict, str]:
        if request.content_type.split(";")[0].strip().lower() not in UPLOAD_TYPES:
            raise UploadRejected(415, "unsupported_media_type", "Upload the PDF as the request body with "
                                 "Content-Type: application/pdf.")  # fmt: skip
        try:
            declared = int(request.META["CONTENT_LENGTH"])
        except (KeyError, ValueError):
            raise UploadRejected(411, "length_required", "Content-Length is required.") from None
        if declared <= 0:
            raise UploadRejected(400, "empty", "The file is empty.")
        raw = request.query_params.get("meta", "")
        if len(raw) > MAX_META:
            raise ParseError({"meta": "Too long."})
        try:
            meta = json.loads(raw) if raw else {}
        except ValueError:
            raise ParseError({"meta": "Must be a JSON object."}) from None
        if not isinstance(meta, dict):
            raise ParseError({"meta": "Must be a JSON object."})
        services.precheck_upload(request.user, project, declared)
        name = services.clean_filename(unquote(request.headers.get("X-File-Name", "")))
        return meta, name

    def staged(self, request) -> storage.Staged:
        raw = request._request  # Django's request: read() is bounded by Content-Length
        return storage.stage(iter(lambda: raw.read(UPLOAD_CHUNK), b""), settings.DOCUMENT_MAX_UPLOAD_BYTES)


def _filters(request) -> dict:
    p = request.query_params
    out = {}
    for name, choices in (("category", services.CHOICES["category"]), ("language", services.CHOICES["language"]),
                          ("system_tag", services.CHOICES["system_tag"])):  # fmt: skip
        v = p.get(name)
        if v:
            if v not in choices:
                raise ParseError({name: f"Must be one of: {', '.join(c for c in choices if c)}."})
            out[name] = v
    if p.get("asset"):
        out["asset"] = to_uuid("asset", p.get("asset"))
    return out


class DocumentListView(Upload, DocumentView):
    """GET: documents the caller may see (filters: category, language, system_tag, asset, status, state, q).
    POST: upload a new document (owners and facility managers)."""

    def get(self, request, pk):
        project, role = self.project_and_role(request, pk)
        docs = policy.documents(request.user, project, role)
        f = _filters(request)
        for name in ("category", "language", "system_tag"):
            if name in f:
                docs = docs.filter(**{name: f[name]})
        if "asset" in f:
            type_id = ServiceAsset.objects.filter(pk=f["asset"], project=project).values("equipment_type_id")
            reach = policy.links(request.user, project, role).filter(asset_id=f["asset"]) | policy.links(
                request.user, project, role
            ).filter(equipment_type_id__in=type_id)
            docs = docs.filter(pk__in=reach.values("document_id"))
        p = request.query_params
        if policy.manages(role):
            status = p.get("status", "active")
            if status not in ("active", "archived", "all"):
                raise ParseError({"status": "Must be active, archived or all."})
            if status != "all":
                docs = docs.filter(status=status)
            state = p.get("state")
            if state == "published":
                docs = docs.filter(current_revision__isnull=False)
            elif state == "unpublished":
                docs = docs.filter(current_revision__isnull=True)
            elif state in ("draft", "in_review"):
                docs = docs.filter(revisions__review_state=state).distinct()
            elif state == "attention":  # failed or unsupported drafts
                docs = docs.filter(
                    revisions__review_state__in=DocumentRevision.UNPUBLISHED,
                    revisions__extraction_state__in=[X.FAILED, X.UNSUPPORTED],
                ).distinct()
            elif state:
                raise ParseError({"state": "Must be published, unpublished, draft, in_review or attention."})
        if p.get("q"):
            q = search.CONTROL.sub(" ", p.get("q")).strip()[:200]
            docs = docs.filter(title__icontains=q) | docs.filter(issuer__icontains=q)
        docs = docs.select_related("current_revision").order_by("title", "pk")
        paginator = Pagination()
        page = paginator.paginate_queryset(docs, request, view=self)
        return paginator.get_paginated_response(read.document_items(request.user, project, role, page))

    def post(self, request, pk):
        project, role = self.project_and_role(request, pk, "documents.manage")
        meta, name = self.prechecked(request, project)
        services.metadata(meta, partial=False)  # a clear 400 before the body is read
        staged = self.staged(request)
        try:
            rev = services.create_document(request.user, project.pk, meta, staged, name)
        finally:
            staged.discard()
        doc, role = policy.visible_document(request.user, rev.document_id)
        return Response(read.document_detail(request.user, doc, role), status=201)


class DocumentSummaryView(DocumentView):
    def get(self, request, pk):
        project, _ = self.project_and_role(request, pk, "documents.manage")
        return Response(read.summary(project))


class SearchView(DocumentView):
    def get_throttles(self):
        self.throttle_scope = "document_search"
        return [ScopedRateThrottle()]

    def get(self, request, pk):
        project, role = self.project_and_role(request, pk)
        try:
            page = int(request.query_params.get("page", "1"))
        except ValueError:
            raise ParseError({"page": "Must be a number."}) from None
        return Response(
            search.search(request.user, project, role, request.query_params.get("q", ""), page, _filters(request))
        )


class DocumentDetailView(DocumentView):
    """GET: one document. PATCH (owners, facility managers): correct its effective metadata, with a reason."""

    def get(self, request, pk):
        doc, role = policy.visible_document(request.user, pk)
        return Response(read.document_detail(request.user, doc, role))

    def patch(self, request, pk):
        doc, role = policy.visible_document(request.user, pk)
        access.require(request.user, doc.project, "documents.manage")
        data = json_object(request)
        fields = {k: v for k, v in data.items() if k in services.EFFECTIVE_FIELDS}
        unknown = set(data) - set(fields) - {"row_version", "reason", "applies"}
        if unknown:
            raise ParseError({sorted(unknown)[0]: "Unknown or unchangeable field."})
        services.correct(request.user, pk, row_version(data), fields, reason(data), applies=flag(data, "applies"))
        return self.get(request, pk)


class DocumentHistoryView(DocumentView):
    def get(self, request, pk):
        doc, role = policy.visible_document(request.user, pk)
        access.require(request.user, doc.project, "documents.manage")
        return Response({"events": read.document_events(doc)})


class RevisionUploadView(Upload, DocumentView):
    """POST: upload a new revision of a document (query: meta, row_version of the document)."""

    def post(self, request, pk):
        doc, role = policy.visible_document(request.user, pk)
        access.require(request.user, doc.project, "documents.manage")
        meta, name = self.prechecked(request, doc.project)
        try:
            version = int(request.query_params.get("row_version", ""))
        except ValueError:
            raise ParseError({"row_version": "Send the document's row_version as a query parameter."}) from None
        services.metadata(meta, partial=True)
        staged = self.staged(request)
        try:
            services.add_revision(request.user, pk, version, meta, staged, name)
        finally:
            staged.discard()
        doc, role = policy.visible_document(request.user, pk)
        return Response(read.document_detail(request.user, doc, role), status=201)


class DocumentActionView(DocumentView):
    action = ""

    def post(self, request, pk):
        doc, role = policy.visible_document(request.user, pk)
        access.require(request.user, doc.project, "documents.manage")
        data = json_object(request)
        version = row_version(data)
        if self.action == "withdraw":
            services.withdraw(request.user, pk, version, reason(data))
        elif self.action == "archive":
            services.archive(request.user, pk, version, reason(data))
        elif self.action == "link":
            target = data.get("target")
            if not isinstance(target, dict):
                raise ParseError({"target": 'An object like {"kind": "asset", "id": "..."}.'})
            if target.get("kind") != "project":
                target = {"kind": target.get("kind"), "id": str(to_uuid("target.id", target.get("id")))}
            services.add_link(request.user, pk, version, target, applies=flag(data, "applies"), reason=reason(data))
        doc, role = policy.visible_document(request.user, pk)
        return Response(read.document_detail(request.user, doc, role))


class LinkRemoveView(DocumentView):
    def post(self, request, pk):
        row = DocumentLink.objects.filter(pk=pk).values("document_id").first()
        if row is None:
            raise Http404
        doc, role = policy.visible_document(request.user, row["document_id"])
        access.require(request.user, doc.project, "documents.manage")
        data = json_object(request)
        services.remove_link(request.user, pk, row_version(data), reason(data))
        doc, role = policy.visible_document(request.user, doc.pk)
        return Response(read.document_detail(request.user, doc, role))


# --- revisions -------------------------------------------------------------------------------------------------------


class RevisionDetailView(DocumentView):
    """GET: one revision. PATCH (owners, facility managers): a draft's own metadata."""

    def get(self, request, pk):
        rev, role = policy.visible_revision(request.user, pk)
        return Response(read.revision_item(rev, policy.manages(role)))

    def patch(self, request, pk):
        rev, role = policy.visible_revision(request.user, pk)
        access.require(request.user, rev.project, "documents.manage")
        data = json_object(request)
        fields = {k: v for k, v in data.items() if k not in ("row_version", "reason")}
        rev = services.edit_revision(request.user, pk, row_version(data), fields, reason(data))
        rev, role = policy.visible_revision(request.user, pk)
        return Response(read.revision_item(rev, True))


class RevisionActionView(DocumentView):
    action = ""

    def post(self, request, pk):
        rev, role = policy.visible_revision(request.user, pk)
        access.require(request.user, rev.project, "documents.manage")
        data = json_object(request)
        version = row_version(data)
        u = request.user
        if self.action == "submit":
            services.submit(u, pk, version, reason(data, "note"))
        elif self.action == "publish":
            services.publish(u, pk, version, applies=flag(data, "applies"), same_product=flag(data, "same_product"),
                             reason=reason(data))  # fmt: skip
        elif self.action == "reject":
            services.reject(u, pk, version, reason(data))
        elif self.action == "discard":
            services.discard(u, pk, version, reason(data))
        elif self.action == "retry":
            services.retry_extraction(u, pk, version)
        rev, role = policy.visible_revision(request.user, pk)
        return Response(read.revision_item(rev, True))


def content_disposition(kind: str, filename: str) -> str:
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in filename) or "document.pdf"
    if not ascii_name.lower().endswith(".pdf"):
        ascii_name += ".pdf"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


class RevisionFileView(DocumentView):
    """The PDF of a revision the caller may see now. ?download=1 for an attachment; otherwise shown in the browser's
    own PDF viewer. Files that failed or are unsupported are not served (they were never accepted as PDFs)."""

    def get(self, request, pk):
        rev, role = policy.visible_revision(request.user, pk)
        if rev.extraction_state in (X.FAILED, X.UNSUPPORTED):
            raise DocumentError(409, "not_viewable", "This file could not be read or is not supported. It is not "
                                "shown; upload a readable copy instead.")  # fmt: skip
        try:
            f = storage.open_verified(rev.blob)
        except OSError:
            raise DocumentError(503, "file_unavailable", "The stored file is not available. Ask the administrator "
                                "to check the document storage.") from None  # fmt: skip
        response = FileResponse(f, content_type="application/pdf")
        kind = "attachment" if request.query_params.get("download") == "1" else "inline"
        name = rev.original_filename if policy.manages(role) else f"{rev.document.title}.pdf"
        response["Content-Disposition"] = content_disposition(kind, name)
        response["Content-Length"] = str(rev.blob.size_bytes)
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        response["X-Frame-Options"] = "SAMEORIGIN"
        response["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'self'"
        return response


class RevisionPagesView(DocumentView):
    """Extracted text of pages ?from=N (default 1), up to 20 pages per request."""

    def get(self, request, pk):
        rev, role = policy.visible_revision(request.user, pk)
        try:
            start = max(1, int(request.query_params.get("from", "1")))
        except ValueError:
            raise ParseError({"from": "Must be a page number."}) from None
        pages = DocumentPage.objects.filter(revision=rev, page_number__gte=start).order_by("page_number")
        rows = list(pages[:PAGES_PER_REQUEST])
        return Response({
            "revision": str(rev.pk), "page_count": rev.page_count, "from": start,
            "pages": [{"page": p.page_number, "label": p.label, "quality": p.quality, "has_images": p.has_images,
                       "text": p.text} for p in rows],
        })  # fmt: skip


# --- equipment types --------------------------------------------------------------------------------------------------


class TypeListView(DocumentView):
    def get(self, request, pk):
        project, _ = self.project_and_role(request, pk, "documents.manage")
        return Response({"equipment_types": read.type_items(project.equipment_types.order_by("code"))})

    def post(self, request, pk):
        project, _ = self.project_and_role(request, pk, "documents.manage")
        t = services.create_type(request.user, project.pk, json_object(request))
        return Response(read.type_detail(t), status=201)


class TypeDetailView(DocumentView):
    def visible(self, request, pk) -> EquipmentType:
        row = EquipmentType.objects.filter(pk=pk).values("project_id").first()
        if row is None:
            raise Http404
        project = access.get_project(request.user, row["project_id"])
        access.require(request.user, project, "documents.manage")
        return EquipmentType.objects.get(pk=pk)

    def get(self, request, pk):
        return Response(read.type_detail(self.visible(request, pk)))

    def patch(self, request, pk):
        self.visible(request, pk)
        data = json_object(request)
        fields = {k: v for k, v in data.items() if k not in ("row_version", "reason")}
        t = services.update_type(request.user, pk, row_version(data), fields, reason(data))
        return Response(read.type_detail(t))


# --- asset and work order panels ------------------------------------------------------------------------------


class AssetTypeView(DocumentView):
    """POST {row_version, equipment_type: id | null, confirm_mismatch?, reason?}: set the asset's verified type."""

    def post(self, request, pk):
        asset, role = service_policy.visible_asset(request.user, pk)
        access.require(request.user, asset.project, "documents.manage")
        data = json_object(request)
        if "equipment_type" not in data:
            raise ParseError({"equipment_type": "An equipment type id, or null to clear it."})
        type_id = data["equipment_type"]
        type_id = None if type_id is None else to_uuid("equipment_type", type_id)
        services.assign_type(request.user, pk, row_version(data), type_id,
                             confirm_mismatch=flag(data, "confirm_mismatch"), reason=reason(data))  # fmt: skip
        asset, role = service_policy.visible_asset(request.user, pk)
        return Response(asset_detail(request.user, asset, role))


class AssetWarrantyView(DocumentView):
    """POST {row_version, warranty_from?, warranty_until?, warranty_issuer?, warranty_contact?, source_revision_id?,
    reason?}: the asset's primary warranty (CP3-D8)."""

    def post(self, request, pk):
        asset, role = service_policy.visible_asset(request.user, pk)
        access.require(request.user, asset.project, "documents.manage")
        data = json_object(request)
        fields = {k: v for k, v in data.items() if k not in ("row_version", "reason")}
        services.set_warranty(request.user, pk, row_version(data), fields, reason(data))
        asset, role = service_policy.visible_asset(request.user, pk)
        return Response(asset_detail(request.user, asset, role))


class AssetDocumentsView(DocumentView):
    """Documents linked to the asset or to its verified equipment type, as the caller may see them."""

    def get(self, request, pk):
        asset, role = service_policy.visible_asset(request.user, pk)
        project = asset.project
        role = policy.role_for(request.user, project)
        links = policy.links(request.user, project, role).filter(asset=asset)
        if asset.equipment_type_id:
            links = links | policy.links(request.user, project, role).filter(equipment_type_id=asset.equipment_type_id)
        docs = policy.documents(request.user, project, role).filter(pk__in=links.values("document_id"))
        if not policy.manages(role):
            docs = docs.filter(status=Document.Status.ACTIVE)
        docs = docs.select_related("current_revision").order_by("title", "pk")[:200]
        return Response({"documents": read.document_items(request.user, project, role, docs)})


class OrderDocumentsView(DocumentView):
    """Documents for a work order: linked to the order, its asset, the asset's type, or the building."""

    def get(self, request, pk):
        order, role = service_policy.visible_order(request.user, pk)
        project = order.project
        role = policy.role_for(request.user, project)
        scope = policy.links(request.user, project, role)
        links = scope.filter(work_order=order) | scope.filter(to_project=True)
        if order.asset_id:
            links = links | scope.filter(asset_id=order.asset_id)
            type_id = ServiceAsset.objects.filter(pk=order.asset_id).values_list("equipment_type_id", flat=True).first()
            if type_id:
                links = links | scope.filter(equipment_type_id=type_id)
        docs = policy.documents(request.user, project, role).filter(
            pk__in=links.values("document_id"), status=Document.Status.ACTIVE, current_revision__isnull=False
        )
        docs = docs.select_related("current_revision").order_by("title", "pk")[:200]
        return Response({"documents": read.document_items(request.user, project, role, docs)})

"""Who sees which document, revision, page and link (ADR-007). Every document surface goes through here: lists,
counts, details, history, search, pages, downloads, the asset and order panels and the warranty source. The future
CP4 retrieval starts from `authorised_pages()` too.

- Non-members get 404; members whose role has no document access (construction and logistics roles) 403.
- Owners and facility managers: every document of the project, with drafts and history (`documents.manage`).
- A technician sees only the *current published revision* of an *active* document whose audience is `technicians`,
  and only while it has an active link to something of their unfinished assigned work (service.policy.active_orders):
  the asset of such an order, the verified equipment type of that asset, the order itself, or the project (the
  building) while they have any such order. Nothing else: no drafts, no history, no `managers` documents, no combined
  packages, no links they cannot see. Access ends on the next request after the order is completed, cancelled or
  reassigned, the link is removed, the type changes, or the revision is superseded or withdrawn.
- Every check reads the membership, the order and the links again; nothing is cached.
"""

from __future__ import annotations

from django.db.models import Exists, OuterRef, Q
from django.http import Http404

from projects import access
from projects.models import Project
from service import policy as service_policy
from service.models import ServiceAsset

from .models import Audience, Document, DocumentLink, DocumentPage, DocumentRevision

R = DocumentRevision.Review


def role_for(user, project: Project) -> str:
    return access.require(user, project, "documents.view")


def manages(role: str) -> bool:
    return access.can(role, "documents.manage")


def _eligible_links(user, project: Project):
    """Active links that reach a technician's unfinished assigned work in this project."""
    orders = service_policy.active_orders(user, project)
    asset_ids = orders.values("asset_id")
    type_ids = ServiceAsset.objects.filter(pk__in=asset_ids, equipment_type__isnull=False).values("equipment_type_id")
    target = Q(asset_id__in=asset_ids) | Q(equipment_type_id__in=type_ids) | Q(work_order_id__in=orders.values("pk"))
    if orders.exists():
        target |= Q(to_project=True)
    return DocumentLink.objects.filter(target, project=project, removed_at__isnull=True)


def documents(user, project: Project, role: str):
    """Documents the caller may see in this project (for a technician: only currently usable ones)."""
    qs = Document.objects.filter(project=project)
    if manages(role):
        return qs
    return qs.filter(
        status=Document.Status.ACTIVE,
        audience=Audience.TECHNICIANS,
        current_revision__isnull=False,
        current_revision__review_state=R.PUBLISHED,
    ).filter(Exists(_eligible_links(user, project).filter(document=OuterRef("pk"))))


def revisions(user, project: Project, role: str):
    """Revisions the caller may see: all for managers; for a technician only the current one of a visible document."""
    qs = DocumentRevision.objects.filter(project=project)
    if manages(role):
        return qs
    return qs.filter(review_state=R.PUBLISHED, document__in=documents(user, project, role))


def links(user, project: Project, role: str):
    """Active links the caller may see. A technician sees only the links that make a document visible to them, so a
    shared type manual reveals no other asset, order or assignee."""
    qs = DocumentLink.objects.filter(project=project, removed_at__isnull=True)
    if manages(role):
        return qs
    return _eligible_links(user, project).filter(document__in=documents(user, project, role))


def authorised_pages(user, project: Project, role: str | None = None):
    """Pages of current, published, permitted revisions only: the search corpus now, and the starting point for CP4
    retrieval (which must still re-check access before it shows or opens a citation)."""
    role = role or role_for(user, project)
    current = documents(user, project, role).filter(status=Document.Status.ACTIVE, current_revision__isnull=False)
    return DocumentPage.objects.filter(revision_id__in=current.values("current_revision_id"))


def _project_of(model, pk):
    row = model.objects.filter(pk=pk).values("project_id").first() if pk else None
    if row is None:
        raise Http404
    return row["project_id"]  # membership is checked next, by access.get_project (404 for non-members)


def visible_document(user, pk) -> tuple[Document, str]:
    try:
        project = access.get_project(user, _project_of(Document, pk))
    except (ValueError, Http404) as exc:
        raise Http404 from exc
    role = role_for(user, project)
    doc = documents(user, project, role).select_related("project", "current_revision").filter(pk=pk).first()
    if doc is None:
        raise Http404
    return doc, role


def visible_revision(user, pk) -> tuple[DocumentRevision, str]:
    try:
        project = access.get_project(user, _project_of(DocumentRevision, pk))
    except (ValueError, Http404) as exc:
        raise Http404 from exc
    role = role_for(user, project)
    rev = revisions(user, project, role).select_related("document", "blob", "project").filter(pk=pk).first()
    if rev is None:
        raise Http404
    return rev, role

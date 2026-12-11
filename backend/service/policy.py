"""Who sees which service data (ADR-006). Lists, details, writes and the workspace all go through here.

- Non-members get 404, members whose role has no service access 403 (access.require), as everywhere else.
- Owners and facility managers see everything in the project.
- A technician sees, and gets 404 for anything else:
  - work orders assigned to them, except cancelled ones;
  - assets while they have an active order on them (open, in progress, blocked or awaiting review);
  - their own requests and the records of work they performed, for as long as they are a technician here. These are
    shown as they were when sent (the stored context), never with the asset's or the order's current data.

Every check reads the membership and the assignment again, so a role change or a reassignment ends the access at once.
"""

from __future__ import annotations

from django.db.models import Exists, OuterRef, Q
from django.http import Http404

from bim.models import BimObject, ElementSnapshot
from projects import access
from projects.models import ModelVersion, Project

from .models import CompletionRecord, ServiceAsset, ServiceRequest, WorkOrder

W = WorkOrder.Status


def role_for(user, project: Project) -> str:
    return access.require(user, project, "service.view")


def manages(role: str) -> bool:
    return access.can(role, "service.manage")


def orders(user, project: Project, role: str):
    qs = WorkOrder.objects.filter(project=project)
    return qs if manages(role) else qs.filter(assignee=user).exclude(status=W.CANCELLED)


def active_orders(user, project: Project):
    """The technician's unfinished work: what gives access to an asset and the right to send requests."""
    return WorkOrder.objects.filter(project=project, assignee=user, status__in=WorkOrder.ACTIVE)


def assets(user, project: Project, role: str):
    qs = ServiceAsset.objects.filter(project=project)
    if manages(role):
        return qs
    return qs.filter(Exists(active_orders(user, project).filter(asset=OuterRef("pk"))))


def requests(user, project: Project, role: str):
    qs = ServiceRequest.objects.filter(project=project)
    return qs if manages(role) else qs.filter(requester=user)


def records(user, project: Project, role: str):
    qs = CompletionRecord.objects.filter(project=project)
    return qs if manages(role) else qs.filter(performed_by=user)


def _visible(user, model, scope, pk, related=()):
    row = model.objects.select_related("project").filter(pk=pk, project__in=access.visible_projects(user)).first()
    if row is None:
        raise Http404
    role = role_for(user, row.project)
    item = scope(user, row.project, role).select_related("project", *related).filter(pk=pk).first()
    if item is None:
        raise Http404
    return item, role


def visible_asset(user, pk) -> tuple[ServiceAsset, str]:
    return _visible(user, ServiceAsset, assets, pk, ("bim_object__model", "confirmed_version", "responsible"))


def visible_order(user, pk) -> tuple[WorkOrder, str]:
    return _visible(user, WorkOrder, orders, pk, ("asset__bim_object__model", "asset__confirmed_version", "assignee"))


def visible_request(user, pk) -> tuple[ServiceRequest, str]:
    return _visible(user, ServiceRequest, requests, pk, ("asset", "source_order"))


def visible_record(user, pk) -> tuple[CompletionRecord, str]:
    return _visible(user, CompletionRecord, records, pk, ("work_order",))


# --- location -----------------------------------------------------------------------------------------------------


def _missed_version():
    """A usable version after the confirmed one that does not contain the element: it disappeared, so what carries
    its GlobalId now may be other equipment, even if it came back."""
    return ModelVersion.objects.filter(
        ~Exists(ElementSnapshot.objects.filter(version=OuterRef("pk"), bim_object=OuterRef(OuterRef("bim_object_id")))),
        model=OuterRef("bim_object__model_id"),
        number__gt=OuterRef("confirmed_version__number"),
        status__in=ModelVersion.USABLE,
    )


def with_location(qs):
    """Annotates assets with `missed_version` (see location())."""
    return qs.annotate(missed_version=Exists(_missed_version()))


def held_q() -> Q:
    """Assets whose place in the current model is not certain. The queryset must be annotated by with_location()."""
    return Q(bim_object__status=BimObject.Status.REMOVED) | Q(bim_object__needs_review=True) | Q(missed_version=True)


def location(asset: ServiceAsset) -> dict:
    """Where the asset is, or why that is uncertain. Never written back: history and work stay as they are."""
    obj = asset.bim_object
    if obj.status == BimObject.Status.REMOVED:
        reason = "element_removed"
    elif obj.needs_review:
        reason = "element_needs_review"
    elif asset.missed_version:
        reason = "element_reappeared"
    else:
        reason = None
    return {"held": reason is not None, "reason": reason}

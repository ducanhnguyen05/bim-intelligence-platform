"""The access policy. Every API view gets its objects through these functions; none queries models directly.

- Anything outside the caller's projects is reported as 404 (not 403), so its existence does not leak.
- Reading needs any membership. Everything else is a capability granted to roles in CAN (see ADR-003);
  a member without the capability gets 403.
"""

from __future__ import annotations

from django.http import Http404
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import PermissionDenied

from .models import IfcModel, ModelVersion, Project, ProjectMembership


class SessionAuth(SessionAuthentication):
    """Session auth (with DRF's CSRF enforcement) that answers 401 rather than 403 when not signed in."""

    def authenticate_header(self, request):
        return 'Session realm="api"'


def visible_projects(user):
    return Project.objects.visible_to(user)


def get_project(user, pk) -> Project:
    try:
        return visible_projects(user).get(pk=pk)
    except (Project.DoesNotExist, ValueError) as exc:
        raise Http404 from exc


def get_model(user, pk) -> IfcModel:
    try:
        return IfcModel.objects.select_related("project", "current_version").get(
            pk=pk, project__in=visible_projects(user)
        )
    except (IfcModel.DoesNotExist, ValueError) as exc:
        raise Http404 from exc


def get_version(user, pk) -> ModelVersion:
    try:
        return ModelVersion.objects.select_related("model__project", "file", "uploaded_by").get(
            pk=pk, model__project__in=visible_projects(user)
        )
    except (ModelVersion.DoesNotExist, ValueError) as exc:
        raise Http404 from exc


def role_in(user, project: Project) -> str | None:
    m = ProjectMembership.objects.filter(project=project, user=user).only("role").first()
    return m.role if m else None


OWNER, MANAGER, WORKER, VIEWER, LOGISTICS, FACILITY_MANAGER, TECHNICIAN = (
    ProjectMembership.Role.OWNER,
    ProjectMembership.Role.MANAGER,
    ProjectMembership.Role.WORKER,
    ProjectMembership.Role.VIEWER,
    ProjectMembership.Role.LOGISTICS,
    ProjectMembership.Role.FACILITY_MANAGER,
    ProjectMembership.Role.TECHNICIAN,
)

# capability -> roles that have it. Reading project data needs only membership and is not listed.
CAN: dict[str, frozenset[str]] = {
    "project.edit": frozenset({OWNER}),
    "project.delete": frozenset({OWNER}),
    "members.manage": frozenset({OWNER}),
    "members.list": frozenset({OWNER, MANAGER}),
    "models.write": frozenset({OWNER, MANAGER}),
    "tasks.manage": frozenset({OWNER, MANAGER}),
    "tasks.view_all": frozenset({OWNER, MANAGER}),
    "tasks.view_own": frozenset({WORKER}),
    "tasks.update_own_status": frozenset({WORKER}),
    "identity.confirm": frozenset({OWNER, MANAGER}),
    # --- logistics (v0.4.0, ADR-004) ---
    # the catalog as managers need it to define requirements: code, name, unit, category
    "materials.search": frozenset({OWNER, MANAGER, LOGISTICS}),
    # stock figures: on hand, reserved, available, incoming, next expected date
    "inventory.view": frozenset({OWNER, MANAGER, LOGISTICS}),
    "materials.manage": frozenset({OWNER, LOGISTICS}),
    # receipts, corrections, reservations, releases, issues and returns
    "inventory.manage": frozenset({OWNER, LOGISTICS}),
    # the ledger: who moved what, why, against which delivery
    "inventory.history": frozenset({OWNER, LOGISTICS}),
    # suppliers, delivery references, prices, delivery notes, imports
    "commercial.view": frozenset({OWNER, LOGISTICS}),
    "commercial.manage": frozenset({OWNER, LOGISTICS}),
    "imports.manage": frozenset({OWNER, LOGISTICS}),  # Excel import of materials, stock and deliveries
    "requirements.manage": frozenset({OWNER, MANAGER}),
    "requirements.review": frozenset({OWNER, LOGISTICS}),
    # every task's requirements and readiness (workers: their own tasks, checked per task)
    "requirements.view_all": frozenset({OWNER, MANAGER, LOGISTICS}),
    # --- service (v0.6.0, ADR-006) ---
    # any service data at all; what a technician sees of it is narrowed per item (service/policy.py)
    "service.view": frozenset({OWNER, FACILITY_MANAGER, TECHNICIAN}),
    # assets, work orders, the request board, every completion record, amendments
    "service.manage": frozenset({OWNER, FACILITY_MANAGER}),
    "service.review": frozenset({OWNER, FACILITY_MANAGER}),  # never of one's own work (service/services.py)
    "service.work_own": frozenset({TECHNICIAN}),  # carry out assigned orders, send requests
    # --- operational documents (v0.6.0 CP3.1, ADR-007) ---
    # any document at all; what a technician sees is narrowed per document (documents/policy.py)
    "documents.view": frozenset({OWNER, FACILITY_MANAGER, TECHNICIAN}),
    # the whole library: upload, links, review and publication, history, equipment types, warranty sources
    "documents.manage": frozenset({OWNER, FACILITY_MANAGER}),
    # who reviewed an element's identity, and their note (construction review data)
    "identity.review_details": frozenset({OWNER, MANAGER, WORKER, LOGISTICS, VIEWER}),
}

MESSAGES = {
    "project.edit": "Only the project owner can change this project.",
    "project.delete": "Only the project owner can delete this project.",
    "members.manage": "Only the project owner can manage members.",
    "models.write": "Only owners and managers can change models.",
    "identity.confirm": "Only owners and managers can confirm element identities.",
    "materials.search": "Your role in this project does not include the material catalog.",
    "inventory.view": "Your role in this project does not include stock figures.",
    "materials.manage": "Only owners and logistics can change the material catalog.",
    "inventory.manage": "Only owners and logistics can record stock movements.",
    "inventory.history": "Only owners and logistics can see the stock ledger.",
    "commercial.view": "Only owners and logistics can see suppliers and deliveries.",
    "commercial.manage": "Only owners and logistics can change suppliers and deliveries.",
    "imports.manage": "Only owners and logistics can import materials, stock and deliveries.",
    "requirements.manage": "Only owners and managers can define material requirements.",
    "requirements.review": "Only owners and logistics can review material requirements.",
    "requirements.view_all": "Your role in this project does not include material requirements.",
    "service.view": "Your role in this project does not include service data.",
    "service.manage": "Only owners and facility managers can manage service data.",
    "service.review": "Only owners and facility managers can review service work.",
    "service.work_own": "Only service technicians can send service requests.",
    "documents.view": "Your role in this project does not include service documents.",
    "documents.manage": "Only owners and facility managers can manage service documents.",
}


def can(role: str | None, capability: str) -> bool:
    return role in CAN[capability]


def require(user, project: Project, capability: str) -> str:
    """The caller's role, if it has the capability. Non-members get 404, members without it 403."""
    role = role_in(user, project)
    if role is None:
        raise Http404
    if role not in CAN[capability]:
        raise PermissionDenied(MESSAGES.get(capability, "Your role in this project does not allow this."))
    return role

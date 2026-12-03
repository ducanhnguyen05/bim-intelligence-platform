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


OWNER, MANAGER, WORKER, VIEWER = (
    ProjectMembership.Role.OWNER,
    ProjectMembership.Role.MANAGER,
    ProjectMembership.Role.WORKER,
    ProjectMembership.Role.VIEWER,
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
}

MESSAGES = {
    "project.edit": "Only the project owner can change this project.",
    "project.delete": "Only the project owner can delete this project.",
    "members.manage": "Only the project owner can manage members.",
    "models.write": "Only owners and managers can change models.",
    "identity.confirm": "Only owners and managers can confirm element identities.",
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

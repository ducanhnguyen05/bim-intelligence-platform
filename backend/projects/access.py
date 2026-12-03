"""The access policy. Every API view gets its objects through these functions; none queries models directly.

- Anything outside the caller's projects is reported as 404 (not 403), so its existence does not leak.
- Reading needs any membership; changing needs the owner role (the viewer role is reserved for v0.3).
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


def require_owner(user, project: Project) -> None:
    if role_in(user, project) != ProjectMembership.Role.OWNER:
        raise PermissionDenied("Only the project owner can change this project.")

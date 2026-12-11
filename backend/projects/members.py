"""Membership changes. Each runs under the project's exclusive membership lock (ADR-003), so it serializes with
other membership changes (last-owner check) and with task mutations, which hold the same lock shared.
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.http import Http404

from service.services import release_member
from tasks.services import unassign_open_tasks

from . import access, locks
from .models import Project, ProjectMembership

Role = ProjectMembership.Role
SERVICE_ROLES = (Role.OWNER, Role.FACILITY_MANAGER, Role.TECHNICIAN)  # roles that can hold service work


class MemberError(Exception):
    def __init__(self, status: int, code: str, detail: str):
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


LAST_OWNER = MemberError(409, "last_owner", "A project needs at least one owner. Make someone else an owner first.")


def _member(project: Project, user_id) -> ProjectMembership:
    m = (
        ProjectMembership.objects.select_for_update().select_related("user").filter(project=project, user_id=user_id)
    ).first()
    if m is None:
        raise MemberError(404, "member_not_found", "This user is not a member of the project.")
    return m


def _is_last_owner(m: ProjectMembership) -> bool:
    return m.role == Role.OWNER and not (
        ProjectMembership.objects.filter(project_id=m.project_id, role=Role.OWNER).exclude(pk=m.pk).exists()
    )


def add_member(actor, project: Project, username: str, role: str) -> ProjectMembership:
    with transaction.atomic():
        locks.membership(project.pk, shared=False)
        access.require(actor, project, "members.manage")
        user = get_user_model().objects.filter(username=username).first()
        if user is None:
            raise MemberError(404, "user_not_found", "There is no user with this username.")
        try:
            with transaction.atomic():
                return ProjectMembership.objects.create(project=project, user=user, role=role)
        except IntegrityError as exc:
            raise MemberError(409, "already_member", f"{user.username} is already a member.") from exc


def _release(project: Project, m: ProjectMembership, actor, new_role: str | None, why: str) -> dict[str, int]:
    """Give up the open work that depended on the member's old role, in the caller's transaction. Returns what was
    released; the service counts appear only when they are not zero."""
    reason = f"Unassigned automatically: {why}."
    released = {"unassigned_tasks": 0}
    if m.role == Role.WORKER:
        released["unassigned_tasks"] = unassign_open_tasks(project, m.user, actor, reason)
    if m.role in SERVICE_ROLES:
        released |= {k: n for k, n in release_member(project, m.user, actor, new_role, reason).items() if n}
    return released


def change_role(actor, project: Project, user_id, role: str) -> tuple[ProjectMembership, dict[str, int]]:
    """Returns (membership, what was unassigned because the member's role changed)."""
    with transaction.atomic():
        locks.membership(project.pk, shared=False)
        access.require(actor, project, "members.manage")
        m = _member(project, user_id)
        if m.role == role:
            return m, {"unassigned_tasks": 0}
        if role != Role.OWNER and _is_last_owner(m):
            raise LAST_OWNER
        released = _release(project, m, actor, role, f"{m.user.username}'s role changed from {m.role} to {role}")
        m.role = role
        m.save(update_fields=["role"])
    return m, released


def remove_member(actor, project: Project, user_id) -> dict[str, int]:
    """Owners remove anyone; any member can leave. Returns what was unassigned."""
    with transaction.atomic():
        locks.membership(project.pk, shared=False)
        if access.role_in(actor, project) is None:
            raise Http404
        if user_id != actor.pk:
            access.require(actor, project, "members.manage")
        m = _member(project, user_id)
        if _is_last_owner(m):
            raise LAST_OWNER
        who = "left the project" if user_id == actor.pk else "was removed from the project"
        released = _release(project, m, actor, None, f"{m.user.username} {who}")
        m.delete()
    return released

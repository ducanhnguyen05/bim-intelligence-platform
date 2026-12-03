"""Membership changes. Each runs under the project's exclusive membership lock (ADR-003), so it serializes with
other membership changes (last-owner check) and with task mutations, which hold the same lock shared.
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.http import Http404

from tasks.services import unassign_open_tasks

from . import access, locks
from .models import Project, ProjectMembership

Role = ProjectMembership.Role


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


def change_role(actor, project: Project, user_id, role: str) -> tuple[ProjectMembership, int]:
    """Returns (membership, number of open tasks unassigned because the member stopped being a worker)."""
    with transaction.atomic():
        locks.membership(project.pk, shared=False)
        access.require(actor, project, "members.manage")
        m = _member(project, user_id)
        if m.role == role:
            return m, 0
        if role != Role.OWNER and _is_last_owner(m):
            raise LAST_OWNER
        unassigned = 0
        if m.role == Role.WORKER:
            reason = f"Unassigned automatically: {m.user.username}'s role changed from worker to {role}."
            unassigned = unassign_open_tasks(project, m.user, actor, reason)
        m.role = role
        m.save(update_fields=["role"])
    return m, unassigned


def remove_member(actor, project: Project, user_id) -> int:
    """Owners remove anyone; any member can leave. Returns the number of open tasks unassigned."""
    with transaction.atomic():
        locks.membership(project.pk, shared=False)
        if access.role_in(actor, project) is None:
            raise Http404
        if user_id != actor.pk:
            access.require(actor, project, "members.manage")
        m = _member(project, user_id)
        if _is_last_owner(m):
            raise LAST_OWNER
        unassigned = 0
        if m.role == Role.WORKER:
            who = "left the project" if user_id == actor.pk else "was removed from the project"
            reason = f"Unassigned automatically: {m.user.username} {who}."
            unassigned = unassign_open_tasks(project, m.user, actor, reason)
        m.delete()
    return unassigned

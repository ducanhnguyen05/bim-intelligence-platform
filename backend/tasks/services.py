"""Task write operations. Each runs in one transaction, takes its locks in the ADR-003 order, re-checks the
caller's role and the element's state under those locks, and writes its history event in the same transaction.
"""

from __future__ import annotations

from datetime import date

from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import Http404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from bim.models import BimObject, ElementSnapshot
from projects import access, audit, locks
from projects.models import ModelVersion, Project, ProjectMembership

from .models import Task, TaskEvent

S = Task.Status
OPEN = (S.NOT_STARTED, S.IN_PROGRESS, S.BLOCKED)
TRANSITIONS: dict[str, set[str]] = {
    S.NOT_STARTED: {S.IN_PROGRESS, S.BLOCKED, S.COMPLETED},
    S.IN_PROGRESS: {S.NOT_STARTED, S.BLOCKED, S.COMPLETED},
    S.BLOCKED: {S.IN_PROGRESS, S.NOT_STARTED, S.COMPLETED},
    S.COMPLETED: {S.IN_PROGRESS, S.NOT_STARTED},
}
MANAGERS = (ProjectMembership.Role.OWNER, ProjectMembership.Role.MANAGER)
WORKER = ProjectMembership.Role.WORKER
EDITABLE = ("title", "instructions", "deadline", "priority", "materials_not_required")


class TaskError(Exception):
    """A refused task operation: HTTP status, machine-readable code, message, and optionally the current task."""

    def __init__(self, status: int, code: str, detail: str, task: Task | None = None):
        super().__init__(detail)
        self.status, self.code, self.detail, self.task = status, code, detail, task


def person(user) -> dict | None:
    return {"id": user.pk, "username": user.username} if user is not None else None


def event(task: Task, actor, kind: str, changes: dict | None = None, comment: str | None = None) -> TaskEvent:
    return TaskEvent.objects.create(
        task=task,
        actor=actor,
        actor_name=actor.username if actor is not None else "system",
        at=timezone.now(),
        kind=kind,
        changes=changes or {},
        comment=comment or "",
        ai_proposal=audit.current_proposal(),
    )


def is_worker(project_id, user_id) -> bool:
    return ProjectMembership.objects.filter(project_id=project_id, user_id=user_id, role=WORKER).exists()


def resolve_assignee(project: Project, assignee_id):
    if assignee_id is None:
        return None
    user = get_user_model().objects.filter(pk=assignee_id).first() if type(assignee_id) is int else None
    if user is None or not is_worker(project.pk, user.pk):
        raise TaskError(400, "assignee_not_worker", "Tasks can only be assigned to workers of this project.")
    return user


def has_requirements(task: Task) -> bool:
    """Active material requirements; checked under the task row lock, which adding a requirement also takes."""
    from logistics.models import TaskMaterialRequirement

    return TaskMaterialRequirement.objects.filter(task=task).exclude(status="cancelled").exists()


def element_problem(obj: BimObject) -> TaskError | None:
    """Why no new work may be directed at this element (ADR-002), or None."""
    if obj.status == BimObject.Status.REMOVED:
        return TaskError(409, "element_removed", "This element is not in the model's current version.")
    if obj.needs_review:
        return TaskError(
            409,
            "element_needs_review",
            "This element's identity needs review. Confirm it before creating or assigning tasks.",
        )
    return None


def authorize(user, task: Task) -> str:
    """The caller's role for this task. Non-members and workers asking for someone else's task get 404."""
    role = access.role_in(user, task.project)
    if role is None or (role == WORKER and task.assignee_id != user.pk):
        raise Http404
    if role not in (*MANAGERS, WORKER):
        raise PermissionDenied("Your role in this project does not include tasks.")
    return role


def visible_task(user, pk) -> tuple[Task, str]:
    try:
        task = Task.objects.select_related(
            "project", "bim_object__model", "assignee", "created_by", "created_on_version"
        ).get(pk=pk, project__in=access.visible_projects(user))
    except (Task.DoesNotExist, ValueError, TypeError) as exc:
        raise Http404 from exc
    return task, authorize(user, task)


def locked_task(user, task_pk) -> tuple[Task, str]:
    """The task row locked FOR UPDATE, authorized against its locked state (after the membership lock)."""
    task = (
        Task.objects.select_for_update(of=("self",))
        .select_related("project", "bim_object", "assignee")
        .filter(pk=task_pk)
        .first()
    )
    if task is None:
        raise Http404
    return task, authorize(user, task)


def check_row_version(task: Task, row_version) -> None:
    if not isinstance(row_version, int) or isinstance(row_version, bool):
        raise TaskError(400, "row_version_required", "Send the task's row_version as an integer.")
    if row_version != task.row_version:
        raise TaskError(409, "stale", "The task was changed by someone else. Reload it and try again.", task)


def create_task(
    user,
    project: Project,
    *,
    version_id,
    global_id: str,
    title: str,
    instructions: str = "",
    assignee_id=None,
    deadline: date | None = None,
    priority: str = Task.Priority.NORMAL,
) -> Task:
    with transaction.atomic():
        locks.membership(project.pk, shared=True)
        access.require(user, project, "tasks.manage")
        version = (
            ModelVersion.objects.select_related("model").filter(pk=version_id, model__project=project).first()
            if version_id
            else None
        )
        if version is None:
            raise TaskError(404, "version_not_found", "This model version is not in the project.")
        current = locks.model_for_share(version.model_id)  # waits for a running ingestion to commit
        if current != version.pk:
            raise TaskError(
                409,
                "not_current_version",
                "A newer version of this model is now current. Reload the model and select the element again.",
            )
        snap = ElementSnapshot.objects.select_related("bim_object").filter(version=version, global_id=global_id)
        snap = snap.first() if "\x00" not in global_id else None
        if snap is None:
            raise TaskError(404, "element_not_found", "This element is not in the model's current version.")
        obj = snap.bim_object
        if problem := element_problem(obj):
            raise problem
        assignee = resolve_assignee(project, assignee_id)
        task = Task.objects.create(
            project=project,
            bim_object=obj,
            created_on_version=version,
            title=title,
            instructions=instructions,
            assignee=assignee,
            created_by=user,
            deadline=deadline,
            priority=priority,
        )
        changes = {
            "title": [None, title],
            "status": [None, task.status],
            "priority": [None, priority],
            "deadline": [None, deadline.isoformat() if deadline else None],
            "assignee": [None, person(assignee)],
        }
        event(task, user, TaskEvent.Kind.CREATED, changes)
    return task


def update_task(user, task_pk, row_version, fields: dict) -> Task:
    """Edit title, instructions, deadline, priority and/or assignee (owners and managers)."""
    with transaction.atomic():
        project_id = Task.objects.filter(pk=task_pk).values_list("project_id", flat=True).first()
        if project_id is None:
            raise Http404
        locks.membership(project_id, shared=True)
        reassigning = "assignee_id" in fields
        if reassigning:
            model_id = Task.objects.filter(pk=task_pk).values_list("bim_object__model_id", flat=True).first()
            locks.model_for_share(model_id)
        task, _ = locked_task(user, task_pk)
        access.require(user, task.project, "tasks.manage")
        check_row_version(task, row_version)
        if fields.get("materials_not_required") and not task.materials_not_required and has_requirements(task):
            raise TaskError(
                409, "has_requirements", "The task has material requirements. Cancel them before marking it as "
                "needing no materials.", task,
            )  # fmt: skip

        edits = {}
        for name in EDITABLE:
            if name in fields and fields[name] != getattr(task, name):
                old = getattr(task, name)
                edits[name] = [str(old) if isinstance(old, date) else old, fields[name]]
                setattr(task, name, fields[name])
        if "deadline" in edits and fields["deadline"] is not None:
            edits["deadline"][1] = fields["deadline"].isoformat()
        assignment = None
        if reassigning and fields["assignee_id"] != task.assignee_id:
            new = resolve_assignee(task.project, fields["assignee_id"])
            if new is not None:
                task.bim_object.refresh_from_db(fields=["status", "needs_review"])
                if problem := element_problem(task.bim_object):
                    raise problem
            assignment = [person(task.assignee), person(new)]
            task.assignee = new
        if not edits and assignment is None:
            return task
        task.row_version += 1
        task.save()
        if edits:
            event(task, user, TaskEvent.Kind.EDIT, edits)
        if assignment is not None:
            event(task, user, TaskEvent.Kind.ASSIGNMENT, {"assignee": assignment})
    return task


def change_status(user, task_pk, row_version, status: str, comment: str = "") -> Task:
    """Owners and managers on any task of their project; workers on tasks assigned to them."""
    with transaction.atomic():
        project_id = Task.objects.filter(pk=task_pk).values_list("project_id", flat=True).first()
        if project_id is None:
            raise Http404
        locks.membership(project_id, shared=True)
        task, _ = locked_task(user, task_pk)
        check_row_version(task, row_version)
        if status not in TRANSITIONS:
            raise TaskError(400, "invalid_status", f"Unknown status. Use one of: {', '.join(TRANSITIONS)}.")
        if status == task.status:
            raise TaskError(400, "no_change", f"The task is already {task.get_status_display().lower()}.")
        if status not in TRANSITIONS[task.status]:
            raise TaskError(400, "invalid_transition", f"A {task.status} task cannot become {status}.")
        if status == S.BLOCKED and not comment.strip():
            raise TaskError(400, "comment_required", "Say what is blocking the task.")
        if task.status == S.COMPLETED and not comment.strip():
            raise TaskError(400, "comment_required", "Say why the task is being reopened.")

        changes = {"status": [task.status, status]}
        unassigned = None
        if task.status == S.COMPLETED and task.assignee_id and not is_worker(task.project_id, task.assignee_id):
            # A completed task keeps its assignee for the record after they leave or change role; reopened, it
            # needs a new one.
            unassigned = person(task.assignee)
            task.assignee = None
        task.status = status
        task.completed_at = timezone.now() if status == S.COMPLETED else None
        task.row_version += 1
        task.save()
        event(task, user, TaskEvent.Kind.STATUS, changes, comment.strip())
        if unassigned:
            event(
                task,
                user,
                TaskEvent.Kind.ASSIGNMENT,
                {"assignee": [unassigned, None]},
                f"Unassigned on reopening: {unassigned['username']} is no longer a worker of this project.",
            )
    return task


def unassign_open_tasks(project: Project, member, actor, reason: str) -> int:
    """Unassign a member's open tasks. Called under the exclusive membership lock, in its transaction."""
    count = 0
    for task in Task.objects.select_for_update().filter(project=project, assignee=member, status__in=OPEN):
        task.assignee = None
        task.row_version += 1
        task.save(update_fields=["assignee", "row_version", "updated_at"])
        event(task, actor, TaskEvent.Kind.ASSIGNMENT, {"assignee": [person(member), None]}, reason)
        count += 1
    return count

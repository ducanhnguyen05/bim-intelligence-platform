"""REST API for tasks. Every response is computed from what the caller's role allows; the client never
filters for authorization.
"""

from __future__ import annotations

import uuid
from datetime import date

from django.db.models import F
from rest_framework.exceptions import ParseError, PermissionDenied
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from logistics import readiness
from projects import access
from projects.api import MAX_DESCRIPTION, json_object, optional_text, required_text
from projects.models import ProjectMembership

from . import read, services
from .models import Task

Role = ProjectMembership.Role
MAX_COMMENT = 2000


class TaskPagination(PageNumberPagination):
    page_size = 100
    page_size_query_param = "page_size"
    max_page_size = 500


def error(e: services.TaskError) -> Response:
    body = {"code": e.code, "detail": e.detail}
    if e.task is not None:
        body["task"] = read.task_items([fresh(e.task.pk)])[0]
    return Response(body, status=e.status)


def fresh(pk) -> Task:
    return readiness.annotate(Task.objects.select_related("bim_object__model", "assignee")).get(pk=pk)


def parse_uuid(field, value) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise ParseError({field: "Must be an id."}) from exc


def parse_date(field, value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, str) and len(value) == 10:
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ParseError({field: "Must be a date like 2026-12-31."})


def parse_choice(field, value, choices) -> str:
    if value not in choices:
        raise ParseError({field: f"Must be one of: {', '.join(choices)}."})
    return value


def parse_assignee(value):
    if value is None or (type(value) is int and value > 0):
        return value
    raise ParseError({"assignee_id": "Must be a user id or null."})


def parse_row_version(data):
    value = data.get("row_version")
    if type(value) is not int:
        raise ParseError({"row_version": "Send the row_version of the task you changed."})
    return value


def scope_for(user, project) -> tuple[str, object]:
    """The caller's role and the tasks it may list: all for owners/managers, their own for workers."""
    role = access.role_in(user, project)
    if role in (Role.OWNER, Role.MANAGER):
        return role, Task.objects.filter(project=project)
    if role == Role.WORKER:
        return role, Task.objects.filter(project=project, assignee=user)
    raise PermissionDenied("Your role in this project does not include tasks.")


def apply_filters(qs, params, role):
    for name, value in params.items():
        if "\x00" in value:
            raise ParseError({name: "Must not contain NUL characters."})
    if v := params.get("status"):
        wanted = v.split(",")
        for s in wanted:
            parse_choice("status", s, Task.Status.values)
        qs = qs.filter(status__in=wanted)
    if (v := params.get("assignee")) and role != Role.WORKER:  # a worker's list is always their own
        if v == "none":
            qs = qs.filter(assignee__isnull=True)
        elif v.isdigit():
            qs = qs.filter(assignee_id=int(v))
        else:
            raise ParseError({"assignee": "Must be a user id or 'none'."})
    if v := params.get("priority"):
        qs = qs.filter(priority=parse_choice("priority", v, Task.Priority.values))
    if v := params.get("model"):
        qs = qs.filter(bim_object__model_id=parse_uuid("model", v))
    if v := params.get("bim_object"):
        qs = qs.filter(bim_object_id=parse_uuid("bim_object", v))
    if v := params.get("global_id"):
        qs = qs.filter(bim_object__global_id=v)
    if v := params.get("storey"):  # the storey in the model's current version
        qs = qs.filter(
            bim_object__snapshots__version_id=F("bim_object__model__current_version_id"),
            bim_object__snapshots__storey_name=v,
        )
    if v := params.get("deadline_before"):
        qs = qs.filter(deadline__lte=parse_date("deadline_before", v))
    if v := params.get("deadline_after"):
        qs = qs.filter(deadline__gte=parse_date("deadline_after", v))
    if params.get("overdue") in ("1", "true"):
        qs = qs.filter(read.overdue_q())
    if v := params.get("readiness"):  # material readiness (ADR-004); the queryset is annotated
        wanted = v.split(",")
        for s in wanted:
            parse_choice("readiness", s, readiness.STATES)
        qs = qs.filter(readiness_state__in=wanted)
    if params.get("at_risk") in ("1", "true"):
        qs = qs.filter(readiness_at_risk=True)
    return qs


class TaskListView(APIView):
    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        role, qs = scope_for(request.user, project)
        qs = apply_filters(readiness.annotate(qs), request.query_params, role)
        qs = qs.select_related("bim_object__model", "assignee").order_by("deadline", "-created_at", "id")
        paginator = TaskPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(read.task_items(page))

    def post(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "tasks.manage")
        data = json_object(request)
        if "version_id" not in data:
            raise ParseError({"version_id": "This field is required."})
        try:
            task = services.create_task(
                request.user,
                project,
                version_id=parse_uuid("version_id", data["version_id"]),
                global_id=required_text(data, "global_id", 64),
                title=required_text(data, "title", 200),
                instructions=optional_text(data, "instructions", MAX_DESCRIPTION),
                assignee_id=parse_assignee(data.get("assignee_id")),
                deadline=parse_date("deadline", data.get("deadline")),
                priority=parse_choice("priority", data.get("priority", "normal"), Task.Priority.values),
            )
        except services.TaskError as e:
            return error(e)
        return Response(detail(fresh(task.pk), request.user, full=True), status=201)


def detail(task: Task, user, full: bool) -> dict:
    events, earlier = read.history(task, user, full)
    item = read.task_items([task])[0]
    item["instructions"] = task.instructions
    item["created_by"] = task.created_by.username if full and task.created_by else None
    item["history"] = events
    item["earlier_events"] = earlier
    return item


class TaskDetailView(APIView):
    def get(self, request, pk):
        task, role = services.visible_task(request.user, pk)
        return Response(detail(fresh(task.pk), request.user, full=role != Role.WORKER))

    def patch(self, request, pk):
        task, _ = services.visible_task(request.user, pk)
        access.require(request.user, task.project, "tasks.manage")
        data = json_object(request)
        row_version = parse_row_version(data)
        fields = {}
        if "title" in data:
            fields["title"] = required_text(data, "title", 200)
        if "instructions" in data:
            fields["instructions"] = optional_text(data, "instructions", MAX_DESCRIPTION)
        if "deadline" in data:
            fields["deadline"] = parse_date("deadline", data["deadline"])
        if "priority" in data:
            fields["priority"] = parse_choice("priority", data["priority"], Task.Priority.values)
        if "assignee_id" in data:
            fields["assignee_id"] = parse_assignee(data["assignee_id"])
        if "materials_not_required" in data:
            if not isinstance(data["materials_not_required"], bool):
                raise ParseError({"materials_not_required": "Must be true or false."})
            fields["materials_not_required"] = data["materials_not_required"]
        try:
            task = services.update_task(request.user, pk, row_version, fields)
        except services.TaskError as e:
            return error(e)
        return Response(detail(fresh(task.pk), request.user, full=True))


class TaskStatusView(APIView):
    def post(self, request, pk):
        _, role = services.visible_task(request.user, pk)  # 404/403 before the body is looked at
        data = json_object(request)
        row_version = parse_row_version(data)
        status = parse_choice("status", data.get("status"), Task.Status.values)
        comment = optional_text(data, "comment", MAX_COMMENT)
        try:
            task = services.change_status(request.user, pk, row_version, status, comment)
        except services.TaskError as e:
            return error(e)
        return Response(detail(fresh(task.pk), request.user, full=role != Role.WORKER))


class TaskSummaryView(APIView):
    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "tasks.view_all")
        return Response(read.project_summary(Task.objects.filter(project=project)))


class MyTaskSummaryView(APIView):
    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "tasks.view_own")
        return Response(read.my_summary(Task.objects.filter(project=project, assignee=request.user)))


class TaskOverlayView(APIView):
    """Task colours for one model version: scope=project (owners, managers) or scope=mine (workers)."""

    def get(self, request, pk):
        version = access.get_version(request.user, pk)
        project = version.model.project
        scope = request.query_params.get("scope")
        if scope == "project":
            access.require(request.user, project, "tasks.view_all")
            qs = Task.objects.filter(bim_object__model_id=version.model_id)
        elif scope == "mine":
            access.require(request.user, project, "tasks.view_own")
            qs = Task.objects.filter(bim_object__model_id=version.model_id, assignee=request.user)
        else:
            raise ParseError({"scope": "Must be 'project' or 'mine'."})
        if version.model.current_version_id != version.pk:
            return Response(
                {
                    "available": False,
                    "reason": "historical_version",
                    "detail": "Task colours are shown only on the model's current version.",
                    "elements": [],
                    "suppressed": [],
                    "removed": [],
                }
            )
        return Response(read.overlay(qs))

from django.contrib import admin

from projects.admin import ReadOnlyAdmin

from .models import Task, TaskEvent


@admin.register(Task)
class TaskAdmin(ReadOnlyAdmin):
    """Read-only: every change must go through the API, which checks roles and writes history."""

    list_display = ["title", "status", "priority", "deadline", "assignee", "project"]
    list_filter = ["status", "priority"]
    search_fields = ["title"]
    list_select_related = ["assignee", "project"]


@admin.register(TaskEvent)
class TaskEventAdmin(ReadOnlyAdmin):
    list_display = ["at", "kind", "actor_name", "task"]
    list_filter = ["kind"]
    list_select_related = ["task"]

"""Construction tasks on BIM objects, and their append-only history (ADR-003).

A task points at a BimObject, the stable reference for one element of one model, never at a snapshot or a
STEP id. Its project, element and creation version never change (enforced by a PostgreSQL trigger, migration
0002, which also checks that they belong together and that an assignee is a worker of the project).
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from bim.models import BimObject
from projects.models import ModelVersion, Project


class Task(models.Model):
    class Status(models.TextChoices):
        NOT_STARTED = "not_started", "Not started"
        IN_PROGRESS = "in_progress", "In progress"
        BLOCKED = "blocked", "Blocked"
        COMPLETED = "completed", "Completed"

    class Priority(models.TextChoices):
        LOW = "low", "Low"
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="tasks")
    bim_object = models.ForeignKey(BimObject, on_delete=models.RESTRICT, related_name="tasks")
    created_on_version = models.ForeignKey(ModelVersion, on_delete=models.RESTRICT, related_name="+")
    title = models.CharField(max_length=200)
    instructions = models.TextField(blank=True, default="")
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="assigned_tasks"
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    deadline = models.DateField(null=True, blank=True)
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.NORMAL)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NOT_STARTED)
    completed_at = models.DateTimeField(null=True, blank=True)
    # Set by a manager to say that this task needs no materials (readiness "not_required", ADR-004). Never true
    # while the task has active material requirements (enforced by a trigger, logistics migration 0002).
    materials_not_required = models.BooleanField(default=False)
    # Optimistic concurrency: every change increments it; a client must send the value it saw.
    row_version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "task"
        constraints = [
            models.CheckConstraint(
                condition=Q(status="completed", completed_at__isnull=False)
                | (~Q(status="completed") & Q(completed_at__isnull=True)),
                name="task_completed_at_iff_completed",
            ),
            models.CheckConstraint(
                condition=Q(status__in=["not_started", "in_progress", "blocked", "completed"]),
                name="task_status_valid",
            ),
            models.CheckConstraint(condition=Q(priority__in=["low", "normal", "high"]), name="task_priority_valid"),
            models.CheckConstraint(condition=Q(row_version__gte=1), name="task_row_version_positive"),
        ]
        indexes = [
            models.Index(fields=["project", "status"], name="idx_task_project_status"),
            models.Index(fields=["project", "assignee", "status"], name="idx_task_project_assignee"),
            models.Index(fields=["bim_object"], name="idx_task_bim_object"),
            models.Index(fields=["project", "deadline"], name="idx_task_project_deadline"),
        ]

    def __str__(self) -> str:
        return self.title

    @property
    def is_open(self) -> bool:
        return self.status != self.Status.COMPLETED


class TaskEvent(models.Model):
    """One change to a task. Rows are never updated (PostgreSQL trigger); they go only with their task."""

    class Kind(models.TextChoices):
        CREATED = "created"
        STATUS = "status"
        ASSIGNMENT = "assignment"
        EDIT = "edit"
        MATERIALS = "materials"  # a material requirement was added, changed, reviewed or cancelled (v0.4.0)

    id = models.BigAutoField(primary_key=True)
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    actor_name = models.CharField(max_length=150, help_text="The actor's username when the event happened")
    at = models.DateTimeField()
    kind = models.CharField(max_length=16, choices=Kind.choices)
    changes = models.JSONField(default=dict, help_text="{field: [old, new]}")
    comment = models.TextField(blank=True, default="")
    # The assistant proposal this change was confirmed from (v0.5.0 CP3), or null. No foreign key: the task history
    # never depends on the assistant's records; confirmed proposals are kept as their audit counterpart.
    ai_proposal = models.UUIDField(null=True, blank=True, editable=False)

    class Meta:
        db_table = "task_event"
        indexes = [models.Index(fields=["task", "id"], name="idx_task_event_task")]

    def __str__(self) -> str:
        return f"{self.kind} {self.task_id} by {self.actor_name}"

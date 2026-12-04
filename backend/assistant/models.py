"""Assistant run metadata (ADR-005). Never the question, the answer or any tool result: only who, where, which
configuration, the outcome, counts and timings. Purged after AI_RUN_RETENTION_DAYS (manage.py ai_purge_runs).
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models

from projects.models import Project


class AiRun(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running"
        OK = "ok"
        ERROR = "error"
        CANCELLED = "cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)  # the run id the client may cancel
    # SET_NULL: deleting a user or project keeps the usage record (daily limits are not reset by deleting things).
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    project = models.ForeignKey(Project, null=True, on_delete=models.SET_NULL, related_name="+")
    role = models.CharField(max_length=16)
    provider = models.CharField(max_length=16)
    model = models.CharField(max_length=100)
    prompt_version = models.CharField(max_length=40)
    language = models.CharField(max_length=2)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RUNNING)
    error_code = models.CharField(max_length=40, blank=True, default="")
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)
    model_calls = models.PositiveSmallIntegerField(default=0)
    repairs = models.PositiveSmallIntegerField(default=0)
    forced_final = models.BooleanField(default=False)
    tool_calls = models.PositiveSmallIntegerField(default=0)
    # [{name, outcome, ms, records}] per tool call: no arguments, no results
    tools = models.JSONField(default=list, blank=True)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    max_prompt_tokens = models.PositiveIntegerField(default=0)
    token_count = models.CharField(max_length=16, blank=True, default="")  # "tokenizer" or "estimate"
    history_turns_dropped = models.PositiveSmallIntegerField(default=0)
    results_compacted = models.PositiveSmallIntegerField(default=0)  # tool results replaced to fit the budget

    class Meta:
        db_table = "ai_run"
        indexes = [
            models.Index(fields=["user", "started_at"], name="idx_ai_run_user_started"),
            models.Index(fields=["started_at"], name="idx_ai_run_started"),
        ]

    def __str__(self) -> str:
        return f"{self.provider} run {self.pk} ({self.status})"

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
    # CP3.1: read_only, operational, operational_to_read (the extraction found only a question), draft_action,
    # chat_confirmation (route.py). Empty for runs before CP3.1.
    workflow = models.CharField(max_length=24, blank=True, default="")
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


class AiProposal(models.Model):
    """An operation the assistant prepared for its user to confirm (CP3, ADR-005 §9). Never executed by the model.

    What the user is asked to confirm is fixed when the proposal is made: the validated arguments (database ids
    resolved by the server, never model-supplied ids), the server-computed preview (before/after), and the versions
    the confirmation must still find (`expected`). A PostgreSQL trigger (migration 0002) refuses any change to them,
    and makes every decision final: only a pending proposal changes state, once. Pending proposals change no
    business data; confirming runs the platform's own task or inventory service in one transaction.

    No question, answer, transcript, prompt or tool result is stored here.
    """

    class Kind(models.TextChoices):
        CREATE_TASK = "create_task"
        UPDATE_TASK = "update_task"
        RESERVE_MATERIAL = "reserve_material"

    class State(models.TextChoices):
        PENDING = "pending"
        CONFIRMED = "confirmed"
        REJECTED = "rejected"
        EXPIRED = "expired"
        FAILED = "failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    # the requesting user: the only one who may see, confirm or reject it (SET_NULL keeps a confirmed record)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    role = models.CharField(max_length=16)  # the requester's role when it was made
    kind = models.CharField(max_length=24, choices=Kind.choices)
    args = models.JSONField()  # validated arguments, as database ids and values
    preview = models.JSONField()  # what the card shows: target, before/after, warnings (server-computed)
    expected = models.JSONField()  # what confirmation re-checks: row versions, model version, element identity
    run = models.ForeignKey(AiRun, null=True, on_delete=models.SET_NULL, related_name="+")
    run_ref = models.UUIDField()  # the originating run id (kept after the run metadata is purged)
    sequence = models.PositiveSmallIntegerField()  # 1-3 within its run
    provider = models.CharField(max_length=16)
    model = models.CharField(max_length=100)
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    result = models.JSONField(default=dict, blank=True)  # what was actually committed: ids and row versions
    failure_code = models.CharField(max_length=40, blank=True, default="")

    class Meta:
        db_table = "ai_proposal"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(state__in=["pending", "confirmed", "rejected", "expired", "failed"]),
                name="ai_proposal_state_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=["create_task", "update_task", "reserve_material"]),
                name="ai_proposal_kind_valid",
            ),
            models.CheckConstraint(condition=models.Q(sequence__gte=1, sequence__lte=3), name="ai_proposal_sequence"),
            models.CheckConstraint(
                condition=models.Q(expires_at__gt=models.F("created_at")), name="ai_proposal_expires_after_creation"
            ),  # fmt: skip
            models.CheckConstraint(
                condition=models.Q(state="pending", decided_at__isnull=True)
                | (~models.Q(state="pending") & models.Q(decided_at__isnull=False)),
                name="ai_proposal_decided_iff_not_pending",
            ),
            models.CheckConstraint(
                condition=~models.Q(state="confirmed") | ~models.Q(result={}), name="ai_proposal_confirmed_has_result"
            ),
            models.UniqueConstraint(fields=["run_ref", "sequence"], name="ai_proposal_run_sequence"),
        ]
        indexes = [
            models.Index(fields=["project", "user", "state"], name="idx_ai_proposal_owner_state"),
            models.Index(fields=["state", "decided_at"], name="idx_ai_proposal_state_decided"),
        ]

    def __str__(self) -> str:
        return f"{self.kind} proposal {self.pk} ({self.state})"

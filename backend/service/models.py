"""Service management: assets, work orders, requests, completion records and their history (v0.6.0, ADR-006).

- ServiceAsset: a piece of equipment a person registered for service. It points at a BimObject, the stable reference
  for one element of one model. An element has at most one current (not retired) asset; retired ones stay.
- WorkOrder: maintenance work on one asset. Separate from construction tasks, and it never moves stock.
- ServiceRequest: a defect or a question a technician sends from an order they are working on.
- CompletionRecord: what was submitted as done, once per submission. RecordAmendment: a later correction.
- ServiceEvent: the append-only history of assets, orders and requests.

PostgreSQL triggers (migration 0002) hold the rules for every writer: same project, eligible people, the status
matrix, no completion without its record, immutable records and history, deletion only with the project.
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from bim.models import BimObject
from projects.models import ModelVersion, Project

USER = settings.AUTH_USER_MODEL


def person_key(**kwargs):
    """A reference to a user. It becomes null when the account is deleted; the *_name fields keep the name."""
    return models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", **kwargs)


class Priority(models.TextChoices):  # the values tasks use
    LOW = "low", "Low"
    NORMAL = "normal", "Normal"
    HIGH = "high", "High"


class Condition(models.TextChoices):
    UNKNOWN = "unknown", "Unknown"
    GOOD = "good", "Good"
    FAIR = "fair", "Fair"
    POOR = "poor", "Poor"


OBSERVED_CONDITIONS = (Condition.GOOD, Condition.FAIR, Condition.POOR)


class ServiceAsset(models.Model):
    class Status(models.TextChoices):
        IN_SERVICE = "in_service", "In service"
        OUT_OF_SERVICE = "out_of_service", "Out of service"
        RETIRED = "retired", "Retired"

    class Criticality(models.TextChoices):
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="service_assets")
    bim_object = models.ForeignKey(BimObject, on_delete=models.RESTRICT, related_name="service_assets")
    # The model version in which a person last confirmed that this element is this equipment (here: registration).
    confirmed_version = models.ForeignKey(ModelVersion, on_delete=models.RESTRICT, related_name="+")
    code = models.CharField(max_length=32, help_text="Trimmed, upper-case, unique per project")
    name = models.CharField(max_length=200)
    # What a person entered or accepted. Values in the IFC file are only shown next to them.
    manufacturer = models.CharField(max_length=200, blank=True, default="")
    model_number = models.CharField(max_length=200, blank=True, default="")
    serial_number = models.CharField(max_length=200, blank=True, default="")
    installed_on = models.DateField(null=True, blank=True)
    commissioned_on = models.DateField(null=True, blank=True)
    warranty_until = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.IN_SERVICE)
    condition = models.CharField(max_length=8, choices=Condition.choices, default=Condition.UNKNOWN)
    # The day the condition was observed, and when that observation was entered. Only a newer one replaces it.
    condition_on = models.DateField(null=True, blank=True)
    condition_entered_at = models.DateTimeField(null=True, blank=True)
    criticality = models.CharField(max_length=8, choices=Criticality.choices, default=Criticality.NORMAL)
    responsible = person_key()  # an owner or facility manager
    notes = models.TextField(blank=True, default="")
    retired_at = models.DateTimeField(null=True, blank=True)
    replaced_by = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.RESTRICT, related_name="replaces"
    )
    row_version = models.PositiveIntegerField(default=1)
    created_by = person_key()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "service_asset"
        constraints = [
            models.UniqueConstraint(fields=["project", "code"], name="uniq_service_asset_code"),
            models.UniqueConstraint(
                fields=["bim_object"], condition=~Q(status="retired"), name="uniq_service_asset_current"
            ),
            models.CheckConstraint(
                condition=Q(status__in=["in_service", "out_of_service", "retired"]), name="service_asset_status_valid"
            ),
            models.CheckConstraint(
                condition=Q(condition__in=["unknown", "good", "fair", "poor"]), name="service_asset_condition_valid"
            ),
            models.CheckConstraint(
                condition=Q(criticality__in=["normal", "high"]), name="service_asset_criticality_valid"
            ),
            models.CheckConstraint(
                condition=Q(condition="unknown", condition_on__isnull=True, condition_entered_at__isnull=True)
                | (~Q(condition="unknown") & Q(condition_on__isnull=False, condition_entered_at__isnull=False)),
                name="service_asset_condition_dated",
            ),
            models.CheckConstraint(
                condition=Q(status="retired", retired_at__isnull=False)
                | (~Q(status="retired") & Q(retired_at__isnull=True, replaced_by__isnull=True)),
                name="service_asset_retired_at_iff_retired",
            ),
            models.CheckConstraint(condition=~Q(code="") & ~Q(name=""), name="service_asset_named"),
            models.CheckConstraint(condition=Q(row_version__gte=1), name="service_asset_row_version_positive"),
        ]
        indexes = [models.Index(fields=["project", "status"], name="idx_service_asset_status")]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class ServiceRequest(models.Model):
    class Kind(models.TextChoices):
        DEFECT = "defect", "Defect"
        CLARIFICATION = "clarification", "Clarification"

    class Status(models.TextChoices):
        SUBMITTED = "submitted", "Submitted"
        NEEDS_CLARIFICATION = "needs_clarification", "Waiting for the requester"
        ACCEPTED = "accepted", "Accepted"  # defects only: it has one corrective work order
        ANSWERED = "answered", "Answered"  # clarifications only: decision_note is the answer
        REJECTED = "rejected", "Rejected"
        WITHDRAWN = "withdrawn", "Withdrawn"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="service_requests")
    asset = models.ForeignKey(ServiceAsset, on_delete=models.RESTRICT, related_name="requests")
    source_order = models.ForeignKey("WorkOrder", on_delete=models.RESTRICT, related_name="reported_requests")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    description = models.TextField()
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.NORMAL)
    request_id = models.UUIDField(help_text="Chosen by the client; a repeated send returns the first request")
    requester = person_key()
    requester_name = models.CharField(max_length=150)
    context = models.JSONField(default=dict, help_text="Asset and order as named when the request was sent")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUBMITTED)
    decided_by = person_key()
    decided_by_name = models.CharField(max_length=150, blank=True, default="")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True, default="")
    row_version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "service_request"
        constraints = [
            models.UniqueConstraint(fields=["project", "request_id"], name="uniq_service_request_id"),
            models.CheckConstraint(
                condition=Q(kind__in=["defect", "clarification"]), name="service_request_kind_valid"
            ),
            models.CheckConstraint(
                condition=Q(priority__in=["low", "normal", "high"]), name="service_request_priority_valid"
            ),
            models.CheckConstraint(
                condition=Q(status__in=["submitted", "needs_clarification", "rejected", "withdrawn"])
                | Q(status="accepted", kind="defect")
                | Q(status="answered", kind="clarification"),
                name="service_request_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status__in=["accepted", "answered", "rejected"], decided_at__isnull=False)
                    & ~Q(decided_by_name="")
                )
                | Q(
                    status__in=["submitted", "needs_clarification", "withdrawn"],
                    decided_at__isnull=True,
                    decided_by_name="",
                ),
                name="service_request_decided_iff_final",
            ),
            models.CheckConstraint(
                condition=~Q(status__in=["answered", "rejected"]) | ~Q(decision_note=""),
                name="service_request_decision_explained",
            ),
            models.CheckConstraint(condition=~Q(description=""), name="service_request_described"),
            models.CheckConstraint(condition=Q(row_version__gte=1), name="service_request_row_version_positive"),
        ]
        indexes = [
            models.Index(fields=["project", "status"], name="idx_service_request_status"),
            models.Index(fields=["requester", "project"], name="idx_service_request_requester"),
        ]

    OPEN = (Status.SUBMITTED, Status.NEEDS_CLARIFICATION)

    def __str__(self) -> str:
        return f"{self.kind} {self.pk}"


class WorkOrder(models.Model):
    class Kind(models.TextChoices):
        PREVENTIVE = "preventive", "Preventive maintenance"
        CORRECTIVE = "corrective", "Corrective maintenance"
        INSPECTION = "inspection", "Inspection"

    class Status(models.TextChoices):
        OPEN = "open", "Open"  # shown as "Assigned" when it has an assignee
        IN_PROGRESS = "in_progress", "In progress"
        BLOCKED = "blocked", "Blocked"
        AWAITING_REVIEW = "awaiting_review", "Awaiting review"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="work_orders")
    asset = models.ForeignKey(ServiceAsset, on_delete=models.RESTRICT, related_name="work_orders")
    # The accepted defect this order repairs, or null. Unique: one request gives at most one order.
    request = models.OneToOneField(
        ServiceRequest, null=True, blank=True, on_delete=models.RESTRICT, related_name="work_order"
    )
    number = models.PositiveIntegerField(help_text="Counted per project, from 1")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    title = models.CharField(max_length=200)
    instructions = models.TextField(blank=True, default="")
    checklist = models.JSONField(default=list, blank=True, help_text="[{id, text, mandatory}]")
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.NORMAL)
    assignee = person_key()  # a technician of the project
    due_date = models.DateField(null=True, blank=True)
    review_required = models.BooleanField(default=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    started_at = models.DateTimeField(null=True, blank=True, help_text="When the current assignee started")
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    row_version = models.PositiveIntegerField(default=1)
    created_by = person_key()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "work_order"
        constraints = [
            models.UniqueConstraint(fields=["project", "number"], name="uniq_work_order_number"),
            models.CheckConstraint(
                condition=Q(kind__in=["preventive", "corrective", "inspection"]), name="work_order_kind_valid"
            ),
            models.CheckConstraint(
                condition=Q(priority__in=["low", "normal", "high"]), name="work_order_priority_valid"
            ),
            models.CheckConstraint(
                condition=Q(status__in=["open", "in_progress", "blocked", "awaiting_review", "completed", "cancelled"]),
                name="work_order_status_valid",
            ),
            # Repairs and inspections are always reviewed; only routine work may be set to finish without it.
            models.CheckConstraint(
                condition=Q(review_required=True) | Q(kind="preventive"), name="work_order_review_unless_routine"
            ),
            models.CheckConstraint(
                condition=Q(status="completed", completed_at__isnull=False)
                | (~Q(status="completed") & Q(completed_at__isnull=True)),
                name="work_order_completed_at_iff_completed",
            ),
            models.CheckConstraint(
                condition=Q(status="cancelled", cancelled_at__isnull=False)
                | (~Q(status="cancelled") & Q(cancelled_at__isnull=True)),
                name="work_order_cancelled_at_iff_cancelled",
            ),
            models.CheckConstraint(
                condition=Q(request__isnull=True) | Q(kind="corrective"), name="work_order_request_is_corrective"
            ),
            models.CheckConstraint(condition=Q(number__gte=1), name="work_order_number_positive"),
            models.CheckConstraint(condition=Q(row_version__gte=1), name="work_order_row_version_positive"),
        ]
        indexes = [
            models.Index(fields=["project", "status", "due_date"], name="idx_work_order_status_due"),
            models.Index(fields=["assignee", "status"], name="idx_work_order_assignee"),
            models.Index(fields=["asset", "status"], name="idx_work_order_asset"),
        ]

    # Work that still holds the asset: its technician can see the asset, and the asset cannot be retired.
    ACTIVE = (Status.OPEN, Status.IN_PROGRESS, Status.BLOCKED, Status.AWAITING_REVIEW)

    def __str__(self) -> str:
        return f"WO-{self.number} {self.title}"


class CompletionRecord(models.Model):
    """One submission of finished work. Nothing in it changes afterwards except the review decision, once."""

    class Review(models.TextChoices):
        PENDING = "pending", "Awaiting review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        NOT_REQUIRED = "not_required", "No review required"

    ACCEPTED = (Review.APPROVED, Review.NOT_REQUIRED)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="completion_records")
    work_order = models.ForeignKey(WorkOrder, on_delete=models.RESTRICT, related_name="records")
    sequence = models.PositiveSmallIntegerField(help_text="1 for the order's first submission")
    performed_by = person_key()  # who did the work
    performed_by_name = models.CharField(max_length=150)
    submitted_by = person_key()  # who entered it: the same person, or a manager on their behalf
    submitted_by_name = models.CharField(max_length=150)
    submitted_at = models.DateTimeField()
    performed_on = models.DateField()
    work_done = models.TextField()
    condition = models.CharField(max_length=8, choices=Condition.choices)
    checklist = models.JSONField(default=list, help_text="[{id, text, mandatory, result, note}] as submitted")
    defects = models.TextField(blank=True, default="")
    parts_text = models.TextField(blank=True, default="", help_text="A note, never a stock movement")
    minutes = models.PositiveIntegerField(null=True, blank=True)
    follow_up = models.TextField(blank=True, default="")
    context = models.JSONField(default=dict, help_text="Order and asset as they were at submission")
    review = models.CharField(max_length=16, choices=Review.choices)
    reviewed_by = person_key()
    reviewed_by_name = models.CharField(max_length=150, blank=True, default="")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True, default="")

    class Meta:
        db_table = "completion_record"
        constraints = [
            models.UniqueConstraint(fields=["work_order", "sequence"], name="uniq_completion_record_sequence"),
            models.UniqueConstraint(
                fields=["work_order"], condition=~Q(review="rejected"), name="uniq_completion_record_live"
            ),
            models.CheckConstraint(
                condition=Q(review__in=["pending", "approved", "rejected", "not_required"]),
                name="completion_record_review_valid",
            ),
            models.CheckConstraint(
                condition=Q(condition__in=["good", "fair", "poor"]), name="completion_record_condition_valid"
            ),
            models.CheckConstraint(condition=~Q(work_done=""), name="completion_record_work_described"),
            models.CheckConstraint(
                condition=Q(minutes__isnull=True) | Q(minutes__gte=1, minutes__lte=14_400),
                name="completion_record_minutes_range",
            ),
            models.CheckConstraint(
                condition=(Q(review__in=["approved", "rejected"], reviewed_at__isnull=False) & ~Q(reviewed_by_name=""))
                | Q(
                    review__in=["pending", "not_required"],
                    reviewed_at__isnull=True,
                    reviewed_by__isnull=True,
                    reviewed_by_name="",
                ),
                name="completion_record_reviewed_iff_decided",
            ),
            models.CheckConstraint(
                condition=~Q(review="rejected") | ~Q(review_note=""), name="completion_record_rejection_explained"
            ),
            # Nobody reviews work they did or entered, whatever their role is or was.
            models.CheckConstraint(
                condition=Q(reviewed_by__isnull=True)
                | (
                    (Q(performed_by__isnull=True) | ~Q(reviewed_by=F("performed_by")))
                    & (Q(submitted_by__isnull=True) | ~Q(reviewed_by=F("submitted_by")))
                ),
                name="completion_record_no_self_review",
            ),
        ]
        indexes = [
            models.Index(fields=["project", "-performed_on"], name="idx_completion_record_date"),
            models.Index(fields=["performed_by", "project"], name="idx_completion_record_person"),
        ]

    def __str__(self) -> str:
        return f"{self.work_order_id} #{self.sequence}"


class RecordAmendment(models.Model):
    """A correction to an accepted record. The record itself stays as it was submitted."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    record = models.ForeignKey(CompletionRecord, on_delete=models.RESTRICT, related_name="amendments")
    text = models.TextField()
    reason = models.TextField()
    author = person_key()
    author_name = models.CharField(max_length=150)
    at = models.DateTimeField()

    class Meta:
        db_table = "record_amendment"
        constraints = [
            models.CheckConstraint(condition=~Q(text="") & ~Q(reason=""), name="record_amendment_explained"),
        ]
        indexes = [models.Index(fields=["record", "at"], name="idx_record_amendment_record")]

    def __str__(self) -> str:
        return f"amendment of {self.record_id}"


class ServiceEvent(models.Model):
    """One change to an asset, a work order or a request. Rows are never updated or removed on their own."""

    class Kind(models.TextChoices):
        CREATED = "created"
        EDIT = "edit"
        ASSIGNMENT = "assignment"
        STATUS = "status"
        SUBMISSION = "submission"
        REVIEW = "review"
        CONDITION = "condition"
        RETIRED = "retired"
        REPLACED = "replaced"
        QUESTION = "question"
        REPLY = "reply"
        DECISION = "decision"
        WITHDRAWN = "withdrawn"
        AMENDMENT = "amendment"

    id = models.BigAutoField(primary_key=True)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    asset = models.ForeignKey(ServiceAsset, null=True, on_delete=models.RESTRICT, related_name="events")
    work_order = models.ForeignKey(WorkOrder, null=True, on_delete=models.RESTRICT, related_name="events")
    request = models.ForeignKey(ServiceRequest, null=True, on_delete=models.RESTRICT, related_name="events")
    actor = person_key()
    actor_name = models.CharField(max_length=150)
    # Set when a manager acts for the technician the order is assigned to.
    on_behalf_of_name = models.CharField(max_length=150, blank=True, default="")
    at = models.DateTimeField()
    kind = models.CharField(max_length=16, choices=Kind.choices)
    changes = models.JSONField(default=dict, help_text="{field: [old, new]}")
    comment = models.TextField(blank=True, default="")

    class Meta:
        db_table = "service_event"
        constraints = [
            models.CheckConstraint(
                condition=Q(asset__isnull=False, work_order__isnull=True, request__isnull=True)
                | Q(asset__isnull=True, work_order__isnull=False, request__isnull=True)
                | Q(asset__isnull=True, work_order__isnull=True, request__isnull=False),
                name="service_event_one_subject",
            ),
        ]
        indexes = [
            models.Index(fields=["asset", "id"], name="idx_service_event_asset"),
            models.Index(fields=["work_order", "id"], name="idx_service_event_order"),
            models.Index(fields=["request", "id"], name="idx_service_event_request"),
        ]

    def __str__(self) -> str:
        return f"{self.kind} by {self.actor_name}"

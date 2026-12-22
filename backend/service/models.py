"""Service management: assets, work orders, requests, completion records and their history (v0.6.0, ADR-006).

- ServiceAsset: a piece of equipment a person registered for service. It points at a BimObject, the stable reference
  for one element of one model. An element has at most one current (not retired) asset; retired ones stay.
- WorkOrder: maintenance work on one asset. Separate from construction tasks, and it never moves stock.
- ServiceRequest: a defect or a question a technician sends from an order they are working on.
- CompletionRecord: what was submitted as done, once per submission. RecordAmendment: a later correction.
- MaintenancePlan (CP2): recurring work on one asset; the scheduler creates ordinary work orders from it.
- ServiceEvent: the append-only history of assets, plans, orders and requests.
- SchedulerState (CP2): when the scheduler last ran.

PostgreSQL triggers (migrations 0002 and 0004) hold the rules for every writer: same project, eligible people, the
status matrix, no completion without its record, immutable records and history, deletion only with the project.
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
    # CP3.1 (ADR-007): the verified product, set explicitly by an owner or facility manager (never from the IFC class)
    equipment_type = models.ForeignKey(
        "documents.EquipmentType", null=True, blank=True, on_delete=models.PROTECT, related_name="assets"
    )
    # CP3.1 (CP3-D8): one primary warranty. warranty_until stays the canonical end date; the rest says where it is from.
    warranty_from = models.DateField(null=True, blank=True)
    warranty_issuer = models.CharField(max_length=200, blank=True, default="")
    warranty_contact = models.CharField(max_length=300, blank=True, default="")
    warranty_source = models.ForeignKey(
        "documents.DocumentRevision", null=True, blank=True, on_delete=models.PROTECT, related_name="+",
        help_text="The certificate revision an owner or facility manager chose; kept when that revision ends",
    )  # fmt: skip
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
            models.CheckConstraint(
                condition=Q(warranty_from__isnull=True)
                | Q(warranty_until__isnull=True)
                | Q(warranty_from__lte=F("warranty_until")),
                name="service_asset_warranty_dates_ordered",
            ),
            models.CheckConstraint(condition=Q(row_version__gte=1), name="service_asset_row_version_positive"),
        ]
        indexes = [models.Index(fields=["project", "status"], name="idx_service_asset_status")]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class MaintenancePlan(models.Model):
    """Recurring preventive work or inspections on one asset (CP2). The scheduler (scheduler.py) creates ordinary work
    orders from it; dates come from recurrence.py.

    Calendar plans count occurrence n from `first_due`; `next_index` and `next_due` name the next occurrence the
    scheduler has not handled yet. Completion-based plans have no index: `next_due` is the date the next order is for,
    null while an order is outstanding or after a cancellation (`needs_reset`, until a manager chooses the next date).
    Which dates were created or skipped, and why, is in the plan's events, not in these mutable columns."""

    class Kind(models.TextChoices):
        PREVENTIVE = "preventive", "Preventive maintenance"
        INSPECTION = "inspection", "Inspection"

    class Basis(models.TextChoices):
        CALENDAR = "calendar", "Fixed calendar"
        COMPLETION = "completion", "After completed work"

    class Unit(models.TextChoices):
        DAY = "day", "Days"
        WEEK = "week", "Weeks"
        MONTH = "month", "Months"
        YEAR = "year", "Years"

    class State(models.TextChoices):
        ENABLED = "enabled", "Enabled"
        PAUSED = "paused", "Paused"
        RETIRED = "retired", "Retired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="maintenance_plans")
    asset = models.ForeignKey(ServiceAsset, on_delete=models.RESTRICT, related_name="plans")
    number = models.PositiveIntegerField(help_text="Counted per project, from 1 (MP-1)")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    title = models.CharField(max_length=200)
    instructions = models.TextField(blank=True, default="")
    checklist = models.JSONField(default=list, blank=True, help_text="[{id, text, mandatory}], copied into each order")
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.NORMAL)
    review_required = models.BooleanField(default=True)
    default_assignee = person_key()  # a technician of the project; checked again whenever an order is created
    basis = models.CharField(max_length=16, choices=Basis.choices)
    interval_unit = models.CharField(max_length=8, choices=Unit.choices)
    interval_count = models.PositiveSmallIntegerField()
    first_due = models.DateField(help_text="Calendar: occurrence 0. Completion-based: the first due date.")
    lead_days = models.PositiveSmallIntegerField(default=14, help_text="Days before a date that its order is created")
    state = models.CharField(max_length=8, choices=State.choices, default=State.ENABLED)
    next_index = models.PositiveIntegerField(null=True, blank=True)
    next_due = models.DateField(null=True, blank=True)
    needs_reset = models.BooleanField(default=False)
    missed_total = models.PositiveIntegerField(default=0, help_text="Dates skipped so far; each is in an event")
    paused_at = models.DateTimeField(null=True, blank=True)
    retired_at = models.DateTimeField(null=True, blank=True)
    row_version = models.PositiveIntegerField(default=1)
    created_by = person_key()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "maintenance_plan"
        constraints = [
            models.UniqueConstraint(fields=["project", "number"], name="uniq_maintenance_plan_number"),
            models.CheckConstraint(condition=Q(kind__in=["preventive", "inspection"]), name="plan_kind_valid"),
            models.CheckConstraint(condition=Q(priority__in=["low", "normal", "high"]), name="plan_priority_valid"),
            models.CheckConstraint(condition=Q(basis__in=["calendar", "completion"]), name="plan_basis_valid"),
            models.CheckConstraint(
                condition=Q(interval_unit__in=["day", "week", "month", "year"]), name="plan_interval_unit_valid"
            ),
            models.CheckConstraint(
                condition=Q(interval_count__gte=1, interval_count__lte=120), name="plan_interval_count_range"
            ),
            models.CheckConstraint(condition=Q(lead_days__lte=90), name="plan_lead_days_range"),
            models.CheckConstraint(condition=Q(state__in=["enabled", "paused", "retired"]), name="plan_state_valid"),
            models.CheckConstraint(
                condition=Q(review_required=True) | Q(kind="preventive"), name="plan_review_unless_routine"
            ),
            models.CheckConstraint(
                condition=Q(basis="calendar", next_index__isnull=False, next_due__isnull=False, needs_reset=False)
                | Q(basis="completion", next_index__isnull=True),
                name="plan_cursor_matches_basis",
            ),
            models.CheckConstraint(
                condition=Q(needs_reset=False) | Q(next_due__isnull=True), name="plan_reset_has_no_date"
            ),
            models.CheckConstraint(
                condition=Q(state="paused", paused_at__isnull=False) | (~Q(state="paused") & Q(paused_at__isnull=True)),
                name="plan_paused_at_iff_paused",
            ),
            models.CheckConstraint(
                condition=Q(state="retired", retired_at__isnull=False)
                | (~Q(state="retired") & Q(retired_at__isnull=True)),
                name="plan_retired_at_iff_retired",
            ),
            models.CheckConstraint(condition=~Q(title=""), name="plan_titled"),
            models.CheckConstraint(condition=Q(number__gte=1), name="plan_number_positive"),
            models.CheckConstraint(condition=Q(row_version__gte=1), name="plan_row_version_positive"),
        ]
        indexes = [
            # The scheduler's question: enabled plans whose next date (minus the lead time) has come.
            models.Index(fields=["next_due"], condition=Q(state="enabled"), name="idx_plan_due"),
            models.Index(fields=["project", "state"], name="idx_plan_project_state"),
            models.Index(fields=["asset", "state"], name="idx_plan_asset_state"),
        ]

    def __str__(self) -> str:
        return f"MP-{self.number} {self.title}"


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
    # The plan and the date this order was created for (CP2), or both null for a manual order.
    plan = models.ForeignKey(MaintenancePlan, null=True, blank=True, on_delete=models.RESTRICT, related_name="orders")
    occurrence_date = models.DateField(null=True, blank=True)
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
            models.CheckConstraint(
                condition=Q(plan__isnull=True, occurrence_date__isnull=True)
                | Q(plan__isnull=False, occurrence_date__isnull=False, request__isnull=True),
                name="work_order_plan_with_date",
            ),
            models.UniqueConstraint(fields=["plan", "occurrence_date"], name="uniq_work_order_occurrence"),
            models.CheckConstraint(condition=Q(number__gte=1), name="work_order_number_positive"),
            models.CheckConstraint(condition=Q(row_version__gte=1), name="work_order_row_version_positive"),
        ]
        indexes = [
            models.Index(fields=["project", "status", "due_date"], name="idx_work_order_status_due"),
            models.Index(fields=["assignee", "status"], name="idx_work_order_assignee"),
            models.Index(fields=["asset", "status"], name="idx_work_order_asset"),
            models.Index(fields=["plan", "status"], name="idx_work_order_plan"),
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
        # CP2
        PLAN_STATE = "plan_state"  # enabled, paused, retired
        SCHEDULE = "schedule"  # dates changed by a person, with a reason
        GENERATED = "generated"  # the scheduler created an order (on the plan and on the order)
        SKIPPED = "skipped"  # dates that passed without an order: missed, or while paused
        ADVANCED = "advanced"  # accepted work set a completion-based plan's next date
        RESET_NEEDED = "reset_needed"  # a completion-based plan's order was cancelled
        LOCATION = "location"  # a person confirmed the asset's place in a newer model version

    id = models.BigAutoField(primary_key=True)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    asset = models.ForeignKey(ServiceAsset, null=True, on_delete=models.RESTRICT, related_name="events")
    work_order = models.ForeignKey(WorkOrder, null=True, on_delete=models.RESTRICT, related_name="events")
    request = models.ForeignKey(ServiceRequest, null=True, on_delete=models.RESTRICT, related_name="events")
    plan = models.ForeignKey(MaintenancePlan, null=True, on_delete=models.RESTRICT, related_name="events")
    actor = person_key()
    actor_name = models.CharField(max_length=150, blank=True, default="")
    # Set when no person acted: the operation that did (e.g. "service_tick"). A person is never invented.
    operation = models.CharField(max_length=32, blank=True, default="")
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
                condition=Q(asset__isnull=False, work_order__isnull=True, request__isnull=True, plan__isnull=True)
                | Q(asset__isnull=True, work_order__isnull=False, request__isnull=True, plan__isnull=True)
                | Q(asset__isnull=True, work_order__isnull=True, request__isnull=False, plan__isnull=True)
                | Q(asset__isnull=True, work_order__isnull=True, request__isnull=True, plan__isnull=False),
                name="service_event_one_subject_v2",
            ),
            models.CheckConstraint(
                condition=(~Q(actor_name="") & Q(operation="")) | (Q(actor_name="") & ~Q(operation="")),
                name="service_event_person_or_operation",
            ),
        ]
        indexes = [
            models.Index(fields=["asset", "id"], name="idx_service_event_asset"),
            models.Index(fields=["work_order", "id"], name="idx_service_event_order"),
            models.Index(fields=["request", "id"], name="idx_service_event_request"),
            models.Index(fields=["plan", "id"], name="idx_service_event_plan"),
        ]

    def __str__(self) -> str:
        return f"{self.kind} by {self.actor_name}"


class SchedulerState(models.Model):
    """One row: when the scheduler last ran and what it did, for the operator and the managers' summary."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    reference_date = models.DateField()
    source = models.CharField(max_length=16)  # worker, command
    result = models.JSONField(default=dict)

    class Meta:
        db_table = "service_scheduler_state"
        constraints = [models.CheckConstraint(condition=Q(id=1), name="scheduler_state_single_row")]

    def __str__(self) -> str:
        return f"scheduler {self.source} {self.reference_date}"

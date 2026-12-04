"""Logistics: material catalog, suppliers and deliveries, task material requirements and the stock ledger (ADR-004).

Source of truth: the append-only ledger (InventoryTxn). The quantities on StockBalance, TaskMaterialRequirement
(reserved, issued) and DeliveryLine (received) are counters derived from it. A PostgreSQL trigger applies every
ledger row to them in the same statement, and they cannot be changed any other way (migration 0002). The CHECK
constraints below make negative stock, over-reservation, over-issue and over-receipt impossible even for a direct
SQL statement.

Every row carries its project; triggers check that rows referring to each other belong to the same project and,
for the ledger, to the same material.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower

from projects.models import Project
from tasks.models import Task

QTY = {"max_digits": 14, "decimal_places": 3}
PRICE = {"max_digits": 12, "decimal_places": 2}
ZERO = Decimal(0)
CODE_PATTERN = r"^[A-Z0-9._/-]{1,64}$"


class Unit(models.TextChoices):
    PCS = "pcs", "pieces"  # whole numbers only
    M = "m", "metres"
    M2 = "m2", "square metres"
    M3 = "m3", "cubic metres"
    KG = "kg", "kilograms"


class Material(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="materials")
    code = models.CharField(max_length=64, help_text="Product code / SKU: trimmed, upper-case, unique per project")
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    category = models.CharField(max_length=100, blank=True, default="")
    unit = models.CharField(max_length=8, choices=Unit.choices)
    manufacturer = models.CharField(max_length=200, blank=True, default="")
    manufacturer_code = models.CharField(max_length=64, blank=True, default="")
    archived_at = models.DateTimeField(null=True, blank=True)
    row_version = models.PositiveIntegerField(default=1)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "material"
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(fields=["project", "code"], name="uniq_material_project_code"),
            models.CheckConstraint(condition=Q(code__regex=CODE_PATTERN), name="material_code_format"),
            models.CheckConstraint(condition=Q(unit__in=Unit.values), name="material_unit_valid"),
            models.CheckConstraint(condition=Q(row_version__gte=1), name="material_row_version_positive"),
        ]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class StockBalance(models.Model):
    """Derived from the ledger; created by a trigger with each material. Never written by application code."""

    material = models.OneToOneField(Material, primary_key=True, on_delete=models.CASCADE, related_name="balance")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    on_hand = models.DecimalField(default=ZERO, **QTY)
    reserved = models.DecimalField(default=ZERO, **QTY)
    issued = models.DecimalField(default=ZERO, **QTY)

    class Meta:
        db_table = "stock_balance"
        constraints = [
            models.CheckConstraint(condition=Q(on_hand__gte=0), name="stock_on_hand_not_negative"),
            models.CheckConstraint(condition=Q(reserved__gte=0), name="stock_reserved_not_negative"),
            models.CheckConstraint(condition=Q(reserved__lte=F("on_hand")), name="stock_reserved_within_on_hand"),
            models.CheckConstraint(condition=Q(issued__gte=0), name="stock_issued_not_negative"),
        ]

    def __str__(self) -> str:
        return f"{self.material_id}: {self.on_hand} on hand, {self.reserved} reserved"

    @property
    def available(self) -> Decimal:
        return self.on_hand - self.reserved


class Supplier(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="suppliers")
    name = models.CharField(max_length=200)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "supplier"
        ordering = ["name"]
        constraints = [models.UniqueConstraint(Lower("name"), "project", name="uniq_supplier_project_name")]

    def __str__(self) -> str:
        return self.name


class MaterialImport(models.Model):
    """One uploaded Excel workbook: its normalized rows, validation errors and outcome (owners and logistics only).

    The workbook itself is not stored. Confirmation applies exactly the stored rows, after validating them again
    against the current data; the client only names the import and the digest of the preview it was shown.
    """

    class Status(models.TextChoices):
        PREVIEW = "preview"  # valid, waiting for confirmation
        REJECTED = "rejected"  # had errors; can never be applied
        APPLIED = "applied"
        EXPIRED = "expired"  # not confirmed in time

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="material_imports")
    file_name = models.CharField(max_length=255)
    file_sha256 = models.CharField(max_length=64)
    size_bytes = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices)
    rows = models.JSONField(default=dict)  # normalized: materials, opening stock, deliveries
    digest = models.CharField(max_length=64)  # sha256 of the rows' canonical JSON
    errors = models.JSONField(default=list)  # [{sheet, row, column, message}]
    warnings = models.JSONField(default=list)
    summary = models.JSONField(default=dict)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_by_name = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "material_import"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["preview", "rejected", "applied", "expired"]), name="import_status_valid"
            ),
            # The same workbook is applied at most once per project.
            models.UniqueConstraint(
                fields=["project", "file_sha256"], condition=Q(status="applied"), name="uniq_applied_import_file"
            ),
            models.CheckConstraint(
                condition=Q(status="applied", applied_at__isnull=False) | (~Q(status="applied") & Q(applied_at=None)),
                name="import_applied_at_iff_applied",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.file_name} ({self.status})"


class Delivery(models.Model):
    """A supplier order expected on site: commercial data, visible to owners and logistics only."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="deliveries")
    supplier = models.ForeignKey(Supplier, on_delete=models.RESTRICT, related_name="deliveries")
    reference = models.CharField(max_length=64, help_text="Purchase order or delivery reference, unique per project")
    note = models.TextField(blank=True, default="")
    source_import = models.ForeignKey(
        MaterialImport, null=True, blank=True, on_delete=models.RESTRICT, related_name="deliveries"
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "delivery"
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["project", "reference"], name="uniq_delivery_project_reference")]

    def __str__(self) -> str:
        return self.reference


class DeliveryLine(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    delivery = models.ForeignKey(Delivery, on_delete=models.CASCADE, related_name="lines")
    material = models.ForeignKey(Material, on_delete=models.RESTRICT, related_name="delivery_lines")
    ordered_quantity = models.DecimalField(**QTY)
    received_quantity = models.DecimalField(default=ZERO, **QTY)  # derived from the ledger
    expected_date = models.DateField()
    unit_price = models.DecimalField(null=True, blank=True, **PRICE)
    # Closed: the rest will not come; it stops counting as incoming.
    closed_at = models.DateTimeField(null=True, blank=True)
    close_reason = models.TextField(blank=True, default="")
    last_received_at = models.DateTimeField(null=True, blank=True)
    row_version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "delivery_line"
        ordering = ["expected_date", "id"]
        constraints = [
            models.UniqueConstraint(fields=["delivery", "material"], name="uniq_delivery_line_material"),
            models.CheckConstraint(condition=Q(ordered_quantity__gt=0), name="line_ordered_positive"),
            models.CheckConstraint(condition=Q(received_quantity__gte=0), name="line_received_not_negative"),
            models.CheckConstraint(
                condition=Q(received_quantity__lte=F("ordered_quantity")), name="line_received_within_ordered"
            ),
            models.CheckConstraint(
                condition=Q(unit_price__isnull=True) | Q(unit_price__gte=0), name="line_price_not_negative"
            ),
            models.CheckConstraint(condition=Q(row_version__gte=1), name="line_row_version_positive"),
        ]

    def __str__(self) -> str:
        return f"{self.delivery_id}/{self.material_id}"

    @property
    def remaining(self) -> Decimal:
        """What is still expected: nothing once closed."""
        return ZERO if self.closed_at else self.ordered_quantity - self.received_quantity


class TaskMaterialRequirement(models.Model):
    class Status(models.TextChoices):
        PENDING_REVIEW = "pending_review", "Awaiting review"
        APPROVED = "approved", "Approved"
        CHANGES_REQUESTED = "changes_requested", "Changes requested"
        CANCELLED = "cancelled", "Cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="material_requirements")
    material = models.ForeignKey(Material, on_delete=models.RESTRICT, related_name="requirements")
    required_quantity = models.DecimalField(**QTY)
    reserved_quantity = models.DecimalField(default=ZERO, **QTY)  # derived from the ledger
    issued_quantity = models.DecimalField(default=ZERO, **QTY)  # derived from the ledger
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.PENDING_REVIEW)
    note = models.TextField(blank=True, default="")
    # Shared operational note from the reviewer: visible to everyone who may see the task.
    review_comment = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    row_version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "task_material_requirement"
        ordering = ["created_at", "id"]
        constraints = [
            # One active requirement per material and task (cancelled ones stay for the record).
            models.UniqueConstraint(
                fields=["task", "material"], condition=~Q(status="cancelled"), name="uniq_active_requirement"
            ),
            models.CheckConstraint(
                condition=Q(status__in=["pending_review", "approved", "changes_requested", "cancelled"]),
                name="requirement_status_valid",
            ),
            models.CheckConstraint(condition=Q(required_quantity__gt=0), name="requirement_required_positive"),
            models.CheckConstraint(condition=Q(reserved_quantity__gte=0), name="requirement_reserved_not_negative"),
            models.CheckConstraint(condition=Q(issued_quantity__gte=0), name="requirement_issued_not_negative"),
            # No over-reservation: what is reserved and issued never exceeds what is required.
            models.CheckConstraint(
                condition=Q(required_quantity__gte=F("reserved_quantity") + F("issued_quantity")),
                name="requirement_covered_within_required",
            ),
            # A cancelled requirement holds nothing.
            models.CheckConstraint(
                condition=~Q(status="cancelled") | Q(reserved_quantity=0, issued_quantity=0),
                name="requirement_cancelled_holds_nothing",
            ),
            models.CheckConstraint(condition=Q(row_version__gte=1), name="requirement_row_version_positive"),
        ]
        indexes = [
            models.Index(fields=["project", "status"], name="idx_requirement_project_status"),
            models.Index(fields=["material", "status"], name="idx_requirement_material"),
        ]

    def __str__(self) -> str:
        return f"{self.task_id}/{self.material_id} ({self.status})"

    @property
    def missing(self) -> Decimal:
        return max(self.required_quantity - self.reserved_quantity - self.issued_quantity, ZERO)


def kind_rules() -> Q:
    """Per kind: the sign of each delta and which references must be present (and which must be absent)."""
    no_refs = Q(requirement__isnull=True, delivery_line__isnull=True)
    on_requirement = Q(requirement__isnull=False, delivery_line__isnull=True)
    with_reason = ~Q(reason="")
    return (
        (Q(kind="opening", on_hand_delta__gt=0, reserved_delta=0, issued_delta=0) & no_refs)
        | Q(kind="receipt", on_hand_delta__gt=0, reserved_delta=0, issued_delta=0, requirement__isnull=True,
            delivery_line__isnull=False)
        | (
            Q(kind="correction", reserved_delta=0, issued_delta=0, requirement__isnull=True)
            & ~Q(on_hand_delta=0)
            & with_reason
            # with a delivery line it can only take back an over-recorded receipt
            & (Q(delivery_line__isnull=True) | Q(on_hand_delta__lt=0))
        )
        | (Q(kind="reserve", on_hand_delta=0, reserved_delta__gt=0, issued_delta=0) & on_requirement)
        | (Q(kind="release", on_hand_delta=0, reserved_delta__lt=0, issued_delta=0) & on_requirement)
        | (
            Q(kind="issue", on_hand_delta__lt=0, reserved_delta=F("on_hand_delta"), issued_delta=-F("on_hand_delta"))
            & on_requirement
        )
        | (
            Q(kind="return", on_hand_delta__gt=0, reserved_delta=0, issued_delta=-F("on_hand_delta"))
            & on_requirement
            & with_reason
        )
    )  # fmt: skip


class InventoryTxn(models.Model):
    """One stock movement. Rows are never changed; a mistake is fixed by a new row (correction, release, return)."""

    class Kind(models.TextChoices):
        OPENING = "opening"  # first stock of a material without history (import)
        RECEIPT = "receipt"  # goods received on a delivery line
        CORRECTION = "correction"  # stock count or wrong receipt; reason required
        RESERVE = "reserve"  # stock set aside for a requirement
        RELEASE = "release"  # reservation given back
        ISSUE = "issue"  # reserved stock handed out for the task
        RETURN = "return"  # issued material back to stock; reason required

    id = models.BigAutoField(primary_key=True)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    material = models.ForeignKey(Material, on_delete=models.RESTRICT, related_name="transactions")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    on_hand_delta = models.DecimalField(**QTY)
    reserved_delta = models.DecimalField(**QTY)
    issued_delta = models.DecimalField(**QTY)
    requirement = models.ForeignKey(
        TaskMaterialRequirement, null=True, blank=True, on_delete=models.RESTRICT, related_name="transactions"
    )
    delivery_line = models.ForeignKey(
        DeliveryLine, null=True, blank=True, on_delete=models.RESTRICT, related_name="transactions"
    )
    source_import = models.ForeignKey(  # opening stock from an Excel import
        MaterialImport, null=True, blank=True, on_delete=models.RESTRICT, related_name="transactions"
    )
    reason = models.TextField(blank=True, default="")  # private: owners and logistics only
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    actor_name = models.CharField(max_length=150)
    at = models.DateTimeField()
    # Idempotency: the client's id for this submission, and a digest of what it asked for.
    request_id = models.UUIDField(null=True, blank=True)
    request_hash = models.CharField(max_length=64, blank=True, default="")
    # The assistant proposal this movement was confirmed from (v0.5.0 CP3), or null; see projects/audit.py.
    ai_proposal = models.UUIDField(null=True, blank=True, editable=False)

    class Meta:
        db_table = "inventory_txn"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["project", "request_id"], name="uniq_txn_request"),
            models.CheckConstraint(condition=kind_rules(), name="inventory_txn_kind_rules"),
            models.CheckConstraint(
                condition=Q(source_import__isnull=True) | Q(kind="opening"), name="inventory_txn_import_only_opening"
            ),
        ]
        indexes = [
            models.Index(fields=["material", "id"], name="idx_txn_material"),
            models.Index(fields=["requirement"], name="idx_txn_requirement"),
            models.Index(fields=["delivery_line"], name="idx_txn_line"),
        ]

    def __str__(self) -> str:
        return f"#{self.pk} {self.kind}"

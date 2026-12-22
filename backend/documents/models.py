"""Operational documents (v0.6.0 CP3.1, ADR-007).

- EquipmentType: a verified product (manufacturer + model) in one project's catalog. Owners and facility managers
  assign it to physical assets explicitly; it is never derived from an IFC class or type name.
- DocumentBlob: stored PDF bytes of one project, named by their SHA-256 (STORAGE_ROOT/documents/<project>/...).
  Identical bytes are shared within a project only, so nothing about one project can be learnt from another.
- Document: one logical document of a project (for example "AHU-DEMO-3200 manual"). Its title, category, language,
  issuer, audience and tag are the *effective* values: those of its published revision, or of a correction made
  later on purpose. `current_revision` is the published revision, or none.
- DocumentRevision: one uploaded PDF. Its bytes never change. Its own metadata can be edited while it is a draft and is
  frozen after that. When it is published, `accepted_scope` records what it was accepted for (metadata, links,
  audience, who confirmed applicability), and that record never changes.
- DocumentPage: the text of one physical page (1-based) of a revision, as extracted; plus a search vector that
  PostgreSQL computes (migration 0002), not part of this model.
- DocumentLink: what a document applies to: the project (the building), an equipment type, an asset or a work order.
  Removing a link keeps the row (removed_at).
- DocumentEvent: append-only history of documents, revisions, links and equipment types.

PostgreSQL triggers (migration 0002) keep these rules for every writer: same project, frozen bytes and accepted
records, the review-state matrix, one published revision that is also the document's current one, append-only history.
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from projects.models import Project

USER = settings.AUTH_USER_MODEL


def person_key(**kwargs):
    """A reference to a user. It becomes null when the account is deleted; *_name fields keep the name where needed."""
    return models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", **kwargs)


class Category(models.TextChoices):
    MANUAL = "manual"  # operation, maintenance or installation instructions of one product
    OM_PACKAGE = "om_package"  # a combined binder as delivered: owners and facility managers only
    DATASHEET = "datasheet"
    WARRANTY = "warranty"
    COMMISSIONING = "commissioning"
    INSPECTION = "inspection"
    MAINTENANCE_REPORT = "maintenance_report"
    BUILDING_INSTRUCTION = "building_instruction"
    DRAWING = "drawing"
    OTHER = "other"


class Language(models.TextChoices):
    FI = "fi"
    EN = "en"
    SV = "sv"
    OTHER = "other"


class Audience(models.TextChoices):
    MANAGERS = "managers"  # owners and facility managers
    TECHNICIANS = "technicians"  # also technicians with relevant active work


class SystemTag(models.TextChoices):
    NONE = ""
    HVAC = "hvac"
    PLUMBING = "plumbing"
    ELECTRICAL = "electrical"
    FIRE_SAFETY = "fire_safety"
    ENVELOPE = "envelope"
    OTHER = "other"


CATEGORIES = [c.value for c in Category]
LANGUAGES = [c.value for c in Language]
AUDIENCES = [c.value for c in Audience]
TAGS = [c.value for c in SystemTag]
REVIEW_STATES = ["draft", "in_review", "published", "rejected", "superseded", "withdrawn", "discarded"]
EXTRACTION_STATES = ["queued", "running", "deferred", "ready", "partial", "no_text", "unsupported", "failed"]


class EquipmentType(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="equipment_types")
    code = models.CharField(max_length=32, help_text="Trimmed, upper-case, unique per project")
    name = models.CharField(max_length=200)
    manufacturer = models.CharField(max_length=200)
    model_designation = models.CharField(max_length=200)
    notes = models.TextField(blank=True, default="")
    row_version = models.PositiveIntegerField(default=1)
    created_by = person_key()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "equipment_type"
        constraints = [
            models.UniqueConstraint(fields=["project", "code"], name="uniq_equipment_type_code"),
            models.CheckConstraint(
                condition=~Q(code="") & ~Q(name="") & ~Q(manufacturer="") & ~Q(model_designation=""),
                name="equipment_type_named",
            ),
            models.CheckConstraint(condition=Q(row_version__gte=1), name="equipment_type_row_version_positive"),
        ]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class DocumentBlob(models.Model):
    id = models.BigAutoField(primary_key=True)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    sha256 = models.CharField(max_length=64)
    size_bytes = models.BigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "document_blob"
        constraints = [
            models.UniqueConstraint(fields=["project", "sha256"], name="uniq_document_blob_digest"),
            models.CheckConstraint(condition=Q(sha256__regex=r"^[0-9a-f]{64}$"), name="document_blob_sha256_hex"),
            models.CheckConstraint(condition=Q(size_bytes__gt=0), name="document_blob_size_positive"),
        ]

    def __str__(self) -> str:
        return f"{self.sha256[:12]} ({self.size_bytes} bytes)"


class Document(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active"
        ARCHIVED = "archived"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="documents")
    domain = models.CharField(max_length=16, default="service")  # only `service` in CP3.1 (CP3-D4)
    title = models.CharField(max_length=200)
    category = models.CharField(max_length=24, choices=Category.choices)
    language = models.CharField(max_length=8, choices=Language.choices)
    issuer = models.CharField(max_length=200, blank=True, default="")
    audience = models.CharField(max_length=16, choices=Audience.choices, default=Audience.MANAGERS)
    system_tag = models.CharField(max_length=16, choices=SystemTag.choices, blank=True, default="")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    current_revision = models.OneToOneField(
        "DocumentRevision", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    archived_at = models.DateTimeField(null=True, blank=True)
    archived_by = person_key()
    row_version = models.PositiveIntegerField(default=1)
    created_by = person_key()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "document"
        constraints = [
            models.CheckConstraint(condition=Q(domain="service"), name="document_domain_service"),
            models.CheckConstraint(condition=Q(category__in=CATEGORIES), name="document_category_valid"),
            models.CheckConstraint(condition=Q(language__in=LANGUAGES), name="document_language_valid"),
            models.CheckConstraint(condition=Q(audience__in=AUDIENCES), name="document_audience_valid"),
            models.CheckConstraint(condition=Q(system_tag__in=TAGS), name="document_tag_valid"),
            models.CheckConstraint(
                condition=~Q(category="om_package") | Q(audience="managers"), name="document_package_managers_only"
            ),
            models.CheckConstraint(
                condition=Q(status="active", archived_at__isnull=True)
                | Q(status="archived", archived_at__isnull=False, current_revision__isnull=True),
                name="document_archived_has_no_current",
            ),
            models.CheckConstraint(condition=~Q(title=""), name="document_titled"),
            models.CheckConstraint(condition=Q(row_version__gte=1), name="document_row_version_positive"),
        ]
        indexes = [models.Index(fields=["project", "status"], name="idx_document_status")]

    def __str__(self) -> str:
        return self.title


class DocumentRevision(models.Model):
    class Review(models.TextChoices):
        DRAFT = "draft"
        IN_REVIEW = "in_review"
        PUBLISHED = "published"
        REJECTED = "rejected"
        SUPERSEDED = "superseded"
        WITHDRAWN = "withdrawn"
        DISCARDED = "discarded"

    class Extraction(models.TextChoices):
        QUEUED = "queued"
        RUNNING = "running"
        DEFERRED = "deferred"  # waiting for disk space; no attempt used
        READY = "ready"  # text on every page
        PARTIAL = "partial"  # some pages without (enough) text
        NO_TEXT = "no_text"  # no text on any page (a scan): publishable, found by metadata only
        UNSUPPORTED = "unsupported"  # readable, but not supported: encrypted, or over a page or text limit
        FAILED = "failed"  # could not be read (malformed), or processing failed after its attempts

    class Origin(models.TextChoices):
        IMPORT = "import"  # an owner or facility manager imported it (flow A)
        TECHNICIAN_REPORT = "technician_report"  # reserved for S8; never created in the target scope

    PUBLISHABLE_EXTRACTION = (Extraction.READY, Extraction.PARTIAL, Extraction.NO_TEXT)
    PENDING_EXTRACTION = (Extraction.QUEUED, Extraction.RUNNING, Extraction.DEFERRED)
    UNPUBLISHED = (Review.DRAFT, Review.IN_REVIEW)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="revisions")
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    number = models.PositiveIntegerField()
    blob = models.ForeignKey(DocumentBlob, on_delete=models.PROTECT, related_name="revisions")
    size_bytes = models.BigIntegerField(help_text="Charged to the project's quota even when the bytes are shared")
    original_filename = models.CharField(max_length=255, help_text="Display text only; never a path")
    origin = models.CharField(max_length=24, choices=Origin.choices, default=Origin.IMPORT)
    # The revision's own metadata: editable as a draft, frozen afterwards.
    title = models.CharField(max_length=200)
    category = models.CharField(max_length=24, choices=Category.choices)
    language = models.CharField(max_length=8, choices=Language.choices)
    issuer = models.CharField(max_length=200, blank=True, default="")
    audience = models.CharField(max_length=16, choices=Audience.choices, default=Audience.MANAGERS)
    system_tag = models.CharField(max_length=16, choices=SystemTag.choices, blank=True, default="")
    original_title = models.CharField(max_length=300, blank=True, default="")
    original_reference = models.CharField(max_length=120, blank=True, default="", help_text="e.g. 'Rev. C'")
    issued_on = models.DateField(null=True, blank=True)
    source_reference = models.CharField(
        max_length=500, blank=True, default="", help_text="Where the file came from. Plain text; never fetched."
    )
    # Review and publication
    review_state = models.CharField(max_length=16, choices=Review.choices, default=Review.DRAFT)
    submitted_at = models.DateTimeField(null=True, blank=True)
    decided_by = person_key()
    decided_by_name = models.CharField(max_length=150, blank=True, default="")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_reason = models.TextField(blank=True, default="")
    applicability_confirmed_at = models.DateTimeField(null=True, blank=True)
    accepted_scope = models.JSONField(null=True, blank=True, help_text="Written once at publication")
    ended_at = models.DateTimeField(null=True, blank=True, help_text="Superseded, withdrawn or discarded")
    ended_by_name = models.CharField(max_length=150, blank=True, default="")
    end_reason = models.TextField(blank=True, default="")
    # Extraction (the worker); independent of review
    extraction_state = models.CharField(max_length=16, choices=Extraction.choices, default=Extraction.QUEUED)
    attempts = models.PositiveSmallIntegerField(default=0)
    claim_token = models.UUIDField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    defer_until = models.DateTimeField(null=True, blank=True)
    extraction_code = models.CharField(max_length=32, blank=True, default="")
    extraction_detail = models.CharField(max_length=300, blank=True, default="")
    engine = models.CharField(max_length=32, blank=True, default="")
    normaliser_version = models.PositiveSmallIntegerField(null=True, blank=True)
    page_count = models.PositiveIntegerField(null=True, blank=True)
    pages_with_text = models.PositiveIntegerField(null=True, blank=True)
    text_chars = models.BigIntegerField(null=True, blank=True)
    extracted_at = models.DateTimeField(null=True, blank=True)
    uploaded_by = person_key()
    uploaded_by_name = models.CharField(max_length=150)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    row_version = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "document_revision"
        constraints = [
            models.UniqueConstraint(fields=["document", "number"], name="uniq_document_revision_number"),
            models.UniqueConstraint(
                fields=["document"], condition=Q(review_state="published"), name="uniq_document_one_published"
            ),
            models.CheckConstraint(condition=Q(number__gte=1), name="document_revision_number_positive"),
            models.CheckConstraint(condition=Q(size_bytes__gt=0), name="document_revision_size_positive"),
            models.CheckConstraint(condition=Q(category__in=CATEGORIES), name="document_revision_category_valid"),
            models.CheckConstraint(condition=Q(language__in=LANGUAGES), name="document_revision_language_valid"),
            models.CheckConstraint(condition=Q(audience__in=AUDIENCES), name="document_revision_audience_valid"),
            models.CheckConstraint(condition=Q(system_tag__in=TAGS), name="document_revision_tag_valid"),
            models.CheckConstraint(
                condition=~Q(category="om_package") | Q(audience="managers"),
                name="document_revision_package_managers_only",
            ),
            models.CheckConstraint(condition=Q(review_state__in=REVIEW_STATES), name="document_revision_review_valid"),
            models.CheckConstraint(
                condition=Q(extraction_state__in=EXTRACTION_STATES),
                name="document_revision_extraction_valid",
            ),
            models.CheckConstraint(
                condition=Q(origin__in=["import", "technician_report"]), name="document_revision_origin"
            ),
            models.CheckConstraint(
                condition=~Q(review_state__in=["published", "superseded", "withdrawn"])
                | Q(extraction_state__in=["ready", "partial", "no_text"], accepted_scope__isnull=False),
                name="document_revision_published_was_usable",
            ),
            models.CheckConstraint(
                condition=Q(claim_token__isnull=True) | Q(extraction_state="running"),
                name="document_revision_claim_only_running",
            ),
            models.CheckConstraint(condition=~Q(title=""), name="document_revision_titled"),
            models.CheckConstraint(condition=Q(row_version__gte=1), name="document_revision_row_version_positive"),
        ]
        indexes = [
            models.Index(fields=["extraction_state", "uploaded_at"], name="idx_document_revision_queue"),
            models.Index(fields=["project", "review_state"], name="idx_document_revision_review"),
        ]

    def __str__(self) -> str:
        return f"{self.title} r{self.number}"


class DocumentPage(models.Model):
    class Quality(models.TextChoices):
        TEXT = "text"
        PARTIAL = "partial"  # little text on a page that has images: probably partly scanned
        NO_TEXT = "no_text"

    id = models.BigAutoField(primary_key=True)
    revision = models.ForeignKey(DocumentRevision, on_delete=models.PROTECT, related_name="pages")
    page_number = models.PositiveIntegerField(help_text="Physical page, 1-based")
    label = models.CharField(max_length=64, blank=True, default="", help_text="Printed label as the PDF declares it")
    text = models.TextField(blank=True, default="")
    char_count = models.PositiveIntegerField(default=0)
    quality = models.CharField(max_length=8, choices=Quality.choices)
    has_images = models.BooleanField(default=False)
    codes = models.TextField(blank=True, default="", help_text="Normalised codes (letters and digits), for search")

    class Meta:
        db_table = "document_page"
        constraints = [
            models.UniqueConstraint(fields=["revision", "page_number"], name="uniq_document_page_number"),
            models.CheckConstraint(condition=Q(page_number__gte=1), name="document_page_number_positive"),
            models.CheckConstraint(
                condition=Q(quality__in=["text", "partial", "no_text"]), name="document_page_quality_valid"
            ),
        ]

    def __str__(self) -> str:
        return f"page {self.page_number}"


class DocumentLink(models.Model):
    """What a document applies to: exactly one target. Removing it sets removed_at; the row stays."""

    id = models.BigAutoField(primary_key=True)
    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="links")
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    to_project = models.BooleanField(default=False, help_text="The building: the whole project (CP3-D9)")
    equipment_type = models.ForeignKey(EquipmentType, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    asset = models.ForeignKey("service.ServiceAsset", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    work_order = models.ForeignKey(
        "service.WorkOrder", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_by_name = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)
    removed_by_name = models.CharField(max_length=150, blank=True, default="")
    removed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "document_link"
        constraints = [
            models.CheckConstraint(
                condition=Q(to_project=True, equipment_type__isnull=True, asset__isnull=True, work_order__isnull=True)
                | Q(to_project=False, equipment_type__isnull=False, asset__isnull=True, work_order__isnull=True)
                | Q(to_project=False, equipment_type__isnull=True, asset__isnull=False, work_order__isnull=True)
                | Q(to_project=False, equipment_type__isnull=True, asset__isnull=True, work_order__isnull=False),
                name="document_link_one_target",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by_name="")
                | Q(removed_at__isnull=False) & ~Q(removed_by_name=""),
                name="document_link_removed_by",
            ),
            models.UniqueConstraint(
                fields=["document"],
                condition=Q(to_project=True, removed_at__isnull=True),
                name="uniq_document_link_project",
            ),  # fmt: skip
            models.UniqueConstraint(
                fields=["document", "equipment_type"],
                condition=Q(removed_at__isnull=True),
                name="uniq_document_link_type",
            ),  # fmt: skip
            models.UniqueConstraint(
                fields=["document", "asset"], condition=Q(removed_at__isnull=True), name="uniq_document_link_asset"
            ),
            models.UniqueConstraint(
                fields=["document", "work_order"],
                condition=Q(removed_at__isnull=True),
                name="uniq_document_link_order",
            ),  # fmt: skip
        ]
        indexes = [
            models.Index(fields=["asset"], name="idx_document_link_asset", condition=Q(removed_at__isnull=True)),
            models.Index(
                fields=["equipment_type"], name="idx_document_link_type", condition=Q(removed_at__isnull=True)
            ),
            models.Index(fields=["work_order"], name="idx_document_link_order", condition=Q(removed_at__isnull=True)),
        ]

    def __str__(self) -> str:
        return f"link {self.pk}"


class DocumentEvent(models.Model):
    """One change to a document (and its revisions and links) or to an equipment type. Append-only."""

    class Kind(models.TextChoices):
        CREATED = "created"
        UPLOADED = "uploaded"  # a new revision
        EDITED = "edited"  # a draft's own metadata
        EXTRACTION = "extraction"  # the worker finished (or gave up on) a revision
        RETRIED = "retried"
        SUBMITTED = "submitted"
        PUBLISHED = "published"
        REJECTED = "rejected"
        SUPERSEDED = "superseded"
        WITHDRAWN = "withdrawn"
        DISCARDED = "discarded"
        ARCHIVED = "archived"
        LINKED = "linked"
        UNLINKED = "unlinked"
        CORRECTED = "corrected"  # a deliberate change of the effective metadata or audience
        TYPE_CREATED = "type_created"
        TYPE_EDITED = "type_edited"

    id = models.BigAutoField(primary_key=True)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    document = models.ForeignKey(Document, null=True, on_delete=models.PROTECT, related_name="events")
    revision = models.ForeignKey(DocumentRevision, null=True, on_delete=models.PROTECT, related_name="events")
    equipment_type = models.ForeignKey(EquipmentType, null=True, on_delete=models.PROTECT, related_name="events")
    actor = person_key()
    actor_name = models.CharField(max_length=150, blank=True, default="")
    operation = models.CharField(max_length=32, blank=True, default="")
    at = models.DateTimeField()
    kind = models.CharField(max_length=16, choices=Kind.choices)
    changes = models.JSONField(default=dict)
    reason = models.TextField(blank=True, default="")

    class Meta:
        db_table = "document_event"
        constraints = [
            models.CheckConstraint(
                condition=Q(document__isnull=False, equipment_type__isnull=True)
                | Q(document__isnull=True, revision__isnull=True, equipment_type__isnull=False),
                name="document_event_one_subject",
            ),
            models.CheckConstraint(
                condition=(~Q(actor_name="") & Q(operation="")) | (Q(actor_name="") & ~Q(operation="")),
                name="document_event_person_or_operation",
            ),
        ]
        indexes = [
            models.Index(fields=["document", "id"], name="idx_document_event_document"),
            models.Index(fields=["equipment_type", "id"], name="idx_document_event_type"),
        ]

    def __str__(self) -> str:
        return f"{self.kind} by {self.actor_name or self.operation}"

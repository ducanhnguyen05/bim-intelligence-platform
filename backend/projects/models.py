"""Projects, memberships, IFC models, uploaded model versions and stored files.

Access rule: everything a user can see is reached from Project.objects.visible_to(user), i.e. through a
ProjectMembership. There are no other entry points.
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models


class ProjectQuerySet(models.QuerySet):
    def visible_to(self, user) -> ProjectQuerySet:
        if user is None or not user.is_authenticated:
            return self.none()
        return self.filter(memberships__user=user).distinct()


class Project(models.Model):
    class Provenance(models.TextChoices):
        # Anything a person or an upload put in. The default for every project created through the API.
        PRIVATE = "private"
        # Created by the demo seed from synthetic data only. Set at creation; an IFC upload or Excel import turns
        # it into PRIVATE (a database trigger allows only that direction, migration 0006).
        SYNTHETIC_DEMO = "synthetic_demo"

    class AiMode(models.TextChoices):
        DISABLED = "disabled"  # the default: the assistant is off for this project
        LOCAL = "local"  # the assistant may use the operator's local model server; never a hosted API

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # AI policy (v0.5.0, ADR-005). Changed only by the operator command `manage.py ai_policy`; no API exposes it.
    data_provenance = models.CharField(max_length=16, choices=Provenance.choices, default=Provenance.PRIVATE)
    ai_mode = models.CharField(max_length=16, choices=AiMode.choices, default=AiMode.DISABLED)

    objects = ProjectQuerySet.as_manager()

    class Meta:
        db_table = "project"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(data_provenance__in=["private", "synthetic_demo"]), name="project_provenance_valid"
            ),
            models.CheckConstraint(condition=models.Q(ai_mode__in=["disabled", "local"]), name="project_ai_mode_valid"),
        ]

    def __str__(self) -> str:
        return self.name


class ProjectMembership(models.Model):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        MANAGER = "manager", "Manager"
        WORKER = "worker", "Worker"
        VIEWER = "viewer", "Viewer"
        LOGISTICS = "logistics", "Logistics"
        # v0.6.0 (ADR-006): service work only, no construction or logistics data
        FACILITY_MANAGER = "facility_manager", "Facility Manager"
        TECHNICIAN = "technician", "Service Technician"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="project_memberships")
    role = models.CharField(max_length=16, choices=Role.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "project_membership"
        constraints = [
            models.UniqueConstraint(fields=["project", "user"], name="uniq_membership_project_user"),
            models.CheckConstraint(
                condition=models.Q(
                    role__in=[
                        "owner",
                        "manager",
                        "worker",
                        "viewer",
                        "logistics",
                        "facility_manager",
                        "technician",
                    ]
                ),  # fmt: skip
                name="membership_role_valid",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} → {self.project} ({self.role})"


class StoredFile(models.Model):
    """One uploaded file's bytes, content-addressed. Shared by every version that uploaded the same bytes."""

    sha256 = models.CharField(max_length=64, primary_key=True)
    size_bytes = models.BigIntegerField()
    path = models.CharField(max_length=255, help_text="Relative to STORAGE_ROOT")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "stored_file"

    def __str__(self) -> str:
        return self.sha256


class IfcModel(models.Model):
    """A model within a project, e.g. "Architecture" or "Structure". Uploaded files become its versions."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="ifc_models")
    name = models.CharField(max_length=200)
    current_version = models.ForeignKey(
        "ModelVersion", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "ifc_model"
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["project", "name"], name="uniq_model_project_name")]

    def __str__(self) -> str:
        return self.name


class ModelVersion(models.Model):
    """One upload of an IFC file to a model. The row is also the ingestion job."""

    class Status(models.TextChoices):
        QUEUED = "queued"
        PROCESSING = "processing"
        READY = "ready"
        READY_WITH_WARNINGS = "ready_with_warnings"
        FAILED = "failed"

    USABLE = (Status.READY, Status.READY_WITH_WARNINGS)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    model = models.ForeignKey(IfcModel, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    file = models.ForeignKey(StoredFile, on_delete=models.PROTECT, related_name="versions")
    original_filename = models.CharField(max_length=255)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    uploaded_at = models.DateTimeField(auto_now_add=True)

    ifc_schema = models.CharField(max_length=32, blank=True, default="")
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.QUEUED)
    attempts = models.PositiveSmallIntegerField(default=0)
    # Identifies the processing attempt that owns this job. Set at each claim; every worker write (heartbeat,
    # result, failure, requeue) is conditional on it, so a stale attempt can never commit or change the status.
    claim_token = models.UUIDField(null=True, blank=True, editable=False)
    started_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error = models.JSONField(null=True, blank=True, help_text="{stage, code, message} when failed")
    warnings = models.JSONField(default=list, blank=True)
    stats = models.JSONField(default=dict, blank=True)
    length_unit_scale = models.FloatField(null=True, blank=True)
    extractor_version = models.CharField(max_length=16, blank=True, default="")
    ifcopenshell_version = models.CharField(max_length=32, blank=True, default="")

    class Meta:
        db_table = "model_version"
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["model", "number"], name="uniq_version_model_number"),
            models.UniqueConstraint(fields=["model", "file"], name="uniq_version_model_file"),
        ]
        indexes = [models.Index(fields=["status", "uploaded_at"], name="idx_version_status_uploaded")]

    def __str__(self) -> str:
        return f"{self.model} v{self.number} ({self.status})"

    @property
    def is_usable(self) -> bool:
        return self.status in self.USABLE

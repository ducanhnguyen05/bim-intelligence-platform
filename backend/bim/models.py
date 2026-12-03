"""IFC-derived data.

- BimObject: the stable application reference for one IFC element in one model, keyed by (model, GlobalId).
  Future operational data (tasks, logistics, service records) will point here, never at a snapshot.
- ElementSnapshot: what one uploaded version said about that element. Written once by ingestion and never
  updated (enforced by a PostgreSQL trigger, see migration 0002).
"""

from __future__ import annotations

import uuid

from django.db import models

from projects.models import IfcModel, ModelVersion


class BimObject(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active"  # present in the model's latest ready version
        REMOVED = "removed"  # missing from the latest ready version; kept, never deleted

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    model = models.ForeignKey(IfcModel, on_delete=models.CASCADE, related_name="bim_objects")
    global_id = models.CharField(max_length=22)
    ifc_class = models.CharField(max_length=64)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    first_version = models.ForeignKey(ModelVersion, on_delete=models.RESTRICT, related_name="+")
    last_seen_version = models.ForeignKey(ModelVersion, on_delete=models.RESTRICT, related_name="+")
    # Set when this anchor's identity is ambiguous: its GlobalId was shared by several elements in a version,
    # or its IFC class changed between versions. The anchor (and anything that will reference it) is kept, but
    # it may now stand for a different physical element. Only a person can clear it (from v0.3.0 on).
    needs_review = models.BooleanField(default=False)
    review_reasons = models.JSONField(default=list, blank=True, help_text="[{code, version, ...}]")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "bim_object"
        constraints = [models.UniqueConstraint(fields=["model", "global_id"], name="uniq_bim_object_model_gid")]

    def __str__(self) -> str:
        return f"{self.ifc_class} {self.global_id}"


class ElementSnapshot(models.Model):
    id = models.BigAutoField(primary_key=True)
    version = models.ForeignKey(ModelVersion, on_delete=models.CASCADE, related_name="snapshots")
    bim_object = models.ForeignKey(BimObject, on_delete=models.RESTRICT, related_name="snapshots")

    global_id = models.CharField(max_length=22)
    step_id = models.PositiveIntegerField(help_text="The #id of the entity in the IFC file")
    ifc_class = models.CharField(max_length=64)
    predefined_type = models.CharField(max_length=128, null=True, blank=True)
    object_type = models.TextField(null=True, blank=True)
    name = models.TextField(null=True, blank=True)
    description = models.TextField(null=True, blank=True)

    type_global_id = models.CharField(max_length=22, null=True, blank=True)
    type_class = models.CharField(max_length=64, null=True, blank=True)
    type_name = models.TextField(null=True, blank=True)

    container_global_id = models.CharField(max_length=22, null=True, blank=True)
    container_class = models.CharField(max_length=64, null=True, blank=True)
    container_name = models.TextField(null=True, blank=True)
    storey_global_id = models.CharField(max_length=22, null=True, blank=True)
    storey_name = models.TextField(null=True, blank=True)

    materials = models.JSONField(default=dict, help_text='{"instance": [...], "type": [...]}')
    psets = models.JSONField(default=dict)
    type_psets = models.JSONField(default=dict)
    qtos = models.JSONField(default=dict)
    type_qtos = models.JSONField(default=dict)
    classification = models.JSONField(default=list)

    has_body = models.BooleanField()
    is_opening = models.BooleanField()
    is_spatial = models.BooleanField()
    # Number of elements in this version's file that carried this GlobalId (> 1: ambiguous; the lowest STEP
    # id was stored and the anchor is flagged for review).
    duplicate_count = models.PositiveSmallIntegerField(default=1)

    class Meta:
        db_table = "element_snapshot"
        constraints = [models.UniqueConstraint(fields=["version", "global_id"], name="uniq_snapshot_version_gid")]
        indexes = [
            models.Index(fields=["version", "ifc_class"], name="idx_snapshot_version_class"),
            models.Index(fields=["version", "storey_global_id"], name="idx_snapshot_version_storey"),
        ]

    def __str__(self) -> str:
        return f"{self.ifc_class} {self.global_id} @ {self.version_id}"

    # Fields copied 1:1 from bim.ifc_extract.snapshot_record()
    RECORD_FIELDS = (
        "global_id", "step_id", "ifc_class", "predefined_type", "object_type", "name", "description",
        "type_global_id", "type_class", "type_name", "container_global_id", "container_class", "container_name",
        "storey_global_id", "storey_name", "materials", "psets", "type_psets", "qtos", "type_qtos",
        "classification", "has_body", "is_opening", "is_spatial",
    )  # fmt: skip

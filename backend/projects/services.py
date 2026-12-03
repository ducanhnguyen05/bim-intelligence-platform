"""Write operations on projects and models. Views call these; they hold no HTTP logic."""

from __future__ import annotations

from django.db import transaction
from django.db.models import Max

from .models import IfcModel, ModelVersion, Project, ProjectMembership
from .storage import install, stage_upload

MAX_FILENAME = 255


@transaction.atomic
def create_project(user, name: str, description: str = "") -> Project:
    project = Project.objects.create(name=name, description=description, created_by=user)
    ProjectMembership.objects.create(project=project, user=user, role=ProjectMembership.Role.OWNER)
    return project


def add_version(model: IfcModel, user, chunks, original_filename: str) -> tuple[ModelVersion, bool]:
    """Store an uploaded file and queue it as the model's next version.

    Returns (version, created). Uploading bytes that are already a version of this model returns that
    version with created=False and changes nothing (including which version is current).
    """
    staged = stage_upload(chunks)  # validated and hashed on disk; no database rows yet
    try:
        # One transaction: the stored file is installed under its digest lock and stays locked until the
        # version referencing it is committed, so garbage collection cannot delete it in between.
        with transaction.atomic():
            IfcModel.objects.select_for_update().get(pk=model.pk)  # serialize version numbering per model
            stored = install(staged)
            existing = ModelVersion.objects.filter(model=model, file=stored).first()
            if existing is not None:
                return existing, False
            number = (ModelVersion.objects.filter(model=model).aggregate(n=Max("number"))["n"] or 0) + 1
            version = ModelVersion.objects.create(
                model=model,
                number=number,
                file=stored,
                original_filename=(original_filename or "model.ifc")[:MAX_FILENAME],
                uploaded_by=user,
                ifc_schema=staged.header.schema,
            )
    finally:
        staged.discard()  # after commit (or rollback); a no-op if the file was moved into place
    return version, True


def retry_version(version: ModelVersion) -> ModelVersion:
    """Queue a failed version again. Only failed versions can be retried."""
    with transaction.atomic():
        v = ModelVersion.objects.select_for_update().get(pk=version.pk)
        if v.status != ModelVersion.Status.FAILED:
            raise ValueError("only failed versions can be retried")
        v.status = ModelVersion.Status.QUEUED
        v.attempts = 0
        v.error = None
        v.claim_token = None
        v.started_at = v.heartbeat_at = v.finished_at = None
        v.save(
            update_fields=["status", "attempts", "error", "claim_token", "started_at", "heartbeat_at", "finished_at"]
        )
    return v

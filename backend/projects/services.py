"""Write operations on projects and models. Views call these; they hold no HTTP logic."""

from __future__ import annotations

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Max

from . import provenance
from .models import IfcModel, ModelVersion, Project, ProjectMembership
from .storage import UploadRejected, install, stage_upload

MAX_FILENAME = 255
USER_UPLOAD_LOCK_NAMESPACE = 0x1FE  # pg_advisory_xact_lock(namespace, user id): serializes the quota check
PENDING = (ModelVersion.Status.QUEUED, ModelVersion.Status.PROCESSING)


def pending_uploads(user) -> int:
    return ModelVersion.objects.filter(uploaded_by=user, status__in=PENDING).count()


def too_many_pending(user) -> UploadRejected | None:
    cap = settings.MAX_PENDING_UPLOADS_PER_USER
    if cap and pending_uploads(user) >= cap:
        return UploadRejected(
            429,
            "too_many_pending",
            f"You already have {cap} uploads waiting to be processed. Try again when some have finished.",
        )
    return None


@transaction.atomic
def create_project(user, name: str, description: str = "", *, synthetic_demo: bool = False) -> Project:
    """synthetic_demo=True is for the demo seed only (inside provenance.trusted_seed()); the API never sets it."""
    if synthetic_demo and not provenance.in_trusted_seed():
        raise RuntimeError("Only the demo seed can create a synthetic demo project.")
    kind = Project.Provenance.SYNTHETIC_DEMO if synthetic_demo else Project.Provenance.PRIVATE
    project = Project.objects.create(name=name, description=description, created_by=user, data_provenance=kind)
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
            existing = ModelVersion.objects.filter(model=model, file_id=staged.sha256).first()
            if existing is not None:
                install(staged)  # restores the bytes if they were lost; creates nothing new
                return existing, False
            # The pending-upload quota, checked under a per-user lock so concurrent uploads cannot overshoot it.
            with connection.cursor() as c:
                c.execute("SELECT pg_advisory_xact_lock(%s, %s)", [USER_UPLOAD_LOCK_NAMESPACE, user.pk])
            if rejected := too_many_pending(user):
                raise rejected
            stored = install(staged)
            number = (ModelVersion.objects.filter(model=model).aggregate(n=Max("number"))["n"] or 0) + 1
            version = ModelVersion.objects.create(
                model=model,
                number=number,
                file=stored,
                original_filename=(original_filename or "model.ifc")[:MAX_FILENAME],
                uploaded_by=user,
                ifc_schema=staged.header.schema,
            )
            provenance.taint(model.project_id)  # new data: a synthetic demo project becomes private (ADR-005)
    finally:
        staged.discard()  # after commit (or rollback); a no-op if the file was moved into place
    return version, True


class Conflict(Exception):
    """The request does not fit the resource's current state (HTTP 409)."""


def retry_version(version: ModelVersion) -> ModelVersion:
    """Queue a failed version again. Only failed versions can be retried; checked under the row lock, so of two
    simultaneous retries exactly one succeeds."""
    with transaction.atomic():
        v = ModelVersion.objects.select_for_update().get(pk=version.pk)
        if v.status != ModelVersion.Status.FAILED:
            raise Conflict("Only failed versions can be retried.")
        v.status = ModelVersion.Status.QUEUED
        v.attempts = 0
        v.error = None
        v.claim_token = None
        v.started_at = v.heartbeat_at = v.finished_at = None
        v.save(
            update_fields=["status", "attempts", "error", "claim_token", "started_at", "heartbeat_at", "finished_at"]
        )
    return v

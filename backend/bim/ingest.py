"""Ingestion of one model version: extract with IfcOpenShell, then store everything in ONE transaction.

Rules:
- Extraction runs outside the transaction (slow, needs no database).
- Snapshots, BIM object reconciliation, statistics, status and the model's current version are written
  atomically. Any failure rolls all of it back and marks the version failed with a readable error.
- The model's current version only moves forward: a version that finishes after a newer one became
  current is stored, but does not change which version is current or which objects are active.
- BIM objects are never deleted. An object missing from the new current version becomes 'removed'.
- Every write belongs to one processing attempt (ModelVersion.claim_token). The version row is locked and the
  token checked inside the storing transaction, so an attempt that no longer owns the job commits nothing.
"""

from __future__ import annotations

import logging
import resource
import time
import uuid

import ifcopenshell
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from projects.models import IfcModel, ModelVersion
from projects.storage import absolute_path

from .ifc_extract import EXTRACTOR_VERSION, ExtractionError, ExtractResult, extract
from .models import BimObject, ElementSnapshot

log = logging.getLogger(__name__)

BATCH = 2000
# Warn when a new version drops more than this share of the previously active objects (min. 10 objects):
# usually the exporter regenerated GlobalIds rather than the model losing that much.
MASS_REMOVAL_SHARE = 0.5
MASS_REMOVAL_MIN = 10


class StaleAttempt(Exception):
    """This processing attempt no longer owns the version (it was requeued, reclaimed or finished)."""


def take(version_id) -> uuid.UUID | None:
    """Claim one specific queued version for a direct (non-worker) run; returns its claim token, or None."""
    token = uuid.uuid4()
    now = timezone.now()
    n = ModelVersion.objects.filter(pk=version_id, status=ModelVersion.Status.QUEUED).update(
        status=ModelVersion.Status.PROCESSING,
        claim_token=token,
        attempts=F("attempts") + 1,
        started_at=now,
        heartbeat_at=now,
        finished_at=None,
    )
    return token if n else None


def ingest(version_id, claim_token=None) -> ModelVersion:
    """Process one version as the attempt identified by claim_token.

    The worker passes the token it claimed the job with. Called without one (tests, synchronous use), ingest
    claims the version itself, and only if it is queued.
    """
    if claim_token is None:
        claim_token = take(version_id)
        if claim_token is None:
            log.info("version %s is not queued; not processing it", version_id)
            return ModelVersion.objects.get(pk=version_id)
    token = uuid.UUID(str(claim_token))
    version = ModelVersion.objects.select_related("model", "file").get(pk=version_id)
    t0 = time.perf_counter()
    try:
        result = extract(absolute_path(version.file))
    except ExtractionError as e:
        return fail(version, token, e.stage, e.code, e.message)
    except FileNotFoundError:
        return fail(version, token, "open", "file_missing", "The stored file is missing from storage.")
    result.stats["timing"] = {"extract_seconds": round(time.perf_counter() - t0, 2)}
    try:
        with transaction.atomic():
            store(version, result, token, started=t0)
    except StaleAttempt:
        log.warning("version %s: this attempt no longer owns the job; its results were discarded", version_id)
    except MemoryError:  # out of the job's memory budget: let the worker record it
        raise
    except Exception:
        log.exception("storing extraction results failed for version %s", version_id)
        return fail(version, token, "store", "store_failed", "The extracted data could not be saved.")
    version.refresh_from_db()
    return version


def fail(version: ModelVersion, token, stage: str, code: str, message: str) -> ModelVersion:
    """Record a failure, but only while this attempt still owns the version."""
    n = ModelVersion.objects.filter(pk=version.pk, status=ModelVersion.Status.PROCESSING, claim_token=token).update(
        status=ModelVersion.Status.FAILED,
        error={"stage": stage, "code": code, "message": message},
        claim_token=None,
        finished_at=timezone.now(),
    )
    if not n:
        log.warning("version %s: stale attempt failed (%s); status left unchanged", version.pk, code)
    version.refresh_from_db()
    return version


def duplicated_global_ids(warnings: list[dict]) -> dict[str, dict]:
    """GlobalIds shared by several elements in this file: {gid: {kept_step_id, skipped_step_ids, elements}}."""
    found: dict[str, dict] = {}
    for w in warnings:
        if w.get("code") == "duplicate_global_id":
            d = found.setdefault(w["global_id"], {"kept_step_id": w["kept_step_id"], "skipped_step_ids": []})
            d["skipped_step_ids"].append(w["skipped_step_id"])
    for d in found.values():
        d["elements"] = 1 + len(d["skipped_step_ids"])
    return found


def flag(obj: BimObject, code: str, version: ModelVersion, detail: dict) -> bool:
    """Mark an anchor's identity as needing human review. Returns True if a new reason was added."""
    if any(r.get("code") == code and r.get("version") == version.number for r in obj.review_reasons):
        return False
    obj.review_reasons = [*obj.review_reasons, {"code": code, "version": version.number, **detail}]
    obj.needs_review = True
    return True


def store(version: ModelVersion, result: ExtractResult, token, started: float | None = None) -> None:
    """Write one version's extraction result. Must run inside a transaction.

    Locks the version row first and checks ownership: until this transaction commits, a requeue (or any other
    attempt) waits on that lock and then no longer finds the version in `processing` with this token.
    """
    locked = ModelVersion.objects.select_for_update().filter(pk=version.pk).values("status", "claim_token").first()
    if locked is None or locked["status"] != ModelVersion.Status.PROCESSING or locked["claim_token"] != token:
        raise StaleAttempt
    model = IfcModel.objects.select_for_update(of=("self",)).select_related("current_version").get(pk=version.model_id)
    current = model.current_version
    becomes_current = current is None or version.number > current.number
    warnings = list(result.warnings)

    anchors = {
        o.global_id: o
        for o in BimObject.objects.filter(model=model).select_related("first_version", "last_seen_version")
    }
    present = {r["global_id"] for r in result.records}
    previously_active = sum(1 for o in anchors.values() if o.status == BimObject.Status.ACTIVE)
    duplicates = duplicated_global_ids(result.warnings)

    new_objects, changed = [], []
    for r in result.records:
        gid = r["global_id"]
        obj = anchors.get(gid)
        dirty = is_new = False
        if obj is None:
            is_new = True
            obj = BimObject(
                model=model,
                global_id=gid,
                ifc_class=r["ifc_class"],
                status=BimObject.Status.ACTIVE if becomes_current else BimObject.Status.REMOVED,
                first_version=version,
                last_seen_version=version,
            )
            anchors[gid] = obj
            new_objects.append(obj)
        else:
            if version.number < obj.first_version.number:  # an older version finished after a newer one
                obj.first_version = version
                dirty = True
            if obj.ifc_class != r["ifc_class"]:
                warnings.append(
                    {"code": "class_changed", "global_id": gid, "from": obj.ifc_class, "to": r["ifc_class"]}
                )
                dirty |= flag(obj, "class_changed", version, {"from": obj.ifc_class, "to": r["ifc_class"]})
            if obj.last_seen_version.number < version.number:
                obj.last_seen_version = version
                obj.ifc_class = r["ifc_class"]
                if becomes_current:
                    obj.status = BimObject.Status.ACTIVE
                dirty = True
        if gid in duplicates:
            dirty |= flag(obj, "duplicate_global_id", version, duplicates[gid])
        if dirty and not is_new:
            changed.append(obj)

    removed = 0
    if becomes_current:
        for gid, obj in anchors.items():
            if gid not in present and obj.status == BimObject.Status.ACTIVE:
                obj.status = BimObject.Status.REMOVED
                changed.append(obj)
                removed += 1
        if previously_active >= MASS_REMOVAL_MIN and removed > MASS_REMOVAL_SHARE * previously_active:
            warnings.append(
                {
                    "code": "possible_global_id_regeneration",
                    "removed": removed,
                    "previously_active": previously_active,
                    "message": "Most elements disappeared from this version. The exporter may have regenerated "
                    "GlobalIds; links to the old elements are kept and marked removed.",
                }
            )
    if not result.records:
        warnings.append({"code": "no_elements", "message": "The file contains no building elements."})

    now = timezone.now()
    for obj in changed:
        obj.updated_at = now  # bulk_update does not apply auto_now
    BimObject.objects.bulk_create(new_objects, batch_size=BATCH)
    BimObject.objects.bulk_update(
        changed,
        ["status", "first_version", "last_seen_version", "ifc_class", "needs_review", "review_reasons", "updated_at"],
        batch_size=BATCH,
    )
    ElementSnapshot.objects.bulk_create(
        (
            ElementSnapshot(
                version=version,
                bim_object=anchors[r["global_id"]],
                duplicate_count=duplicates.get(r["global_id"], {}).get("elements", 1),
                **{f: r[f] for f in ElementSnapshot.RECORD_FIELDS},
            )
            for r in result.records
        ),
        batch_size=BATCH,
    )

    stats = dict(result.stats)
    stats["objects"] = {"new": len(new_objects), "removed": removed, "became_current": becomes_current}
    if started is not None:
        stats.setdefault("timing", {})["total_seconds"] = round(time.perf_counter() - started, 2)
    # Peak memory of this process. The worker runs each job in its own child process, so this is per file.
    stats["peak_rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
    ModelVersion.objects.filter(pk=version.pk, claim_token=token).update(
        status=ModelVersion.Status.READY_WITH_WARNINGS if warnings else ModelVersion.Status.READY,
        claim_token=None,
        ifc_schema=result.schema_identifier,
        length_unit_scale=result.length_unit_scale,
        warnings=warnings,
        stats=stats,
        error=None,
        extractor_version=EXTRACTOR_VERSION,
        ifcopenshell_version=ifcopenshell.version,
        finished_at=timezone.now(),
    )
    if becomes_current:
        IfcModel.objects.filter(pk=model.pk).update(current_version=version)

"""Ingestion of one model version: extract with IfcOpenShell, then store everything in ONE transaction.

Rules:
- Extraction runs outside the transaction (slow, needs no database).
- Snapshots, BIM object reconciliation, statistics, status and the model's current version are written
  atomically. Any failure rolls all of it back and marks the version failed with a readable error.
- The model's current version only moves forward: a version that finishes after a newer one became
  current is stored, but does not change which version is current or which objects are active.
- BIM objects are never deleted. An object missing from the new current version becomes 'removed'.
"""

from __future__ import annotations

import logging
import resource
import time

import ifcopenshell
from django.db import transaction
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


class StoreError(Exception):
    pass


def ingest(version_id) -> ModelVersion:
    """Process one version. Safe to call for a version in any non-ready state."""
    version = ModelVersion.objects.select_related("model", "file").get(pk=version_id)
    t0 = time.perf_counter()
    try:
        result = extract(absolute_path(version.file))
    except ExtractionError as e:
        return fail(version, e.stage, e.code, e.message)
    except FileNotFoundError:
        return fail(version, "open", "file_missing", "The stored file is missing from storage.")
    result.stats["timing"] = {"extract_seconds": round(time.perf_counter() - t0, 2)}
    try:
        with transaction.atomic():
            store(version, result, started=t0)
    except Exception:
        log.exception("storing extraction results failed for version %s", version_id)
        return fail(version, "store", "store_failed", "The extracted data could not be saved.")
    version.refresh_from_db()
    return version


def fail(version: ModelVersion, stage: str, code: str, message: str) -> ModelVersion:
    ModelVersion.objects.filter(pk=version.pk).update(
        status=ModelVersion.Status.FAILED,
        error={"stage": stage, "code": code, "message": message},
        finished_at=timezone.now(),
    )
    version.refresh_from_db()
    return version


def store(version: ModelVersion, result: ExtractResult, started: float | None = None) -> None:
    """Write one version's extraction result. Must run inside a transaction."""
    model = IfcModel.objects.select_for_update(of=("self",)).select_related("current_version").get(pk=version.model_id)
    current = model.current_version
    becomes_current = current is None or version.number > current.number
    warnings = list(result.warnings)

    anchors = {o.global_id: o for o in BimObject.objects.filter(model=model).select_related("last_seen_version")}
    present = {r["global_id"] for r in result.records}
    previously_active = sum(1 for o in anchors.values() if o.status == BimObject.Status.ACTIVE)

    new_objects, changed = [], []
    for r in result.records:
        obj = anchors.get(r["global_id"])
        if obj is None:
            obj = BimObject(
                model=model,
                global_id=r["global_id"],
                ifc_class=r["ifc_class"],
                status=BimObject.Status.ACTIVE if becomes_current else BimObject.Status.REMOVED,
                first_version=version,
                last_seen_version=version,
            )
            anchors[r["global_id"]] = obj
            new_objects.append(obj)
            continue
        if obj.last_seen_version.number < version.number:
            obj.last_seen_version = version
            if obj.ifc_class != r["ifc_class"]:
                warnings.append(
                    {"code": "class_changed", "global_id": obj.global_id, "from": obj.ifc_class, "to": r["ifc_class"]}
                )
                obj.ifc_class = r["ifc_class"]
            if becomes_current:
                obj.status = BimObject.Status.ACTIVE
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
    BimObject.objects.bulk_update(changed, ["status", "last_seen_version", "ifc_class", "updated_at"], batch_size=BATCH)
    ElementSnapshot.objects.bulk_create(
        (
            ElementSnapshot(
                version=version,
                bim_object=anchors[r["global_id"]],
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
    ModelVersion.objects.filter(pk=version.pk).update(
        status=ModelVersion.Status.READY_WITH_WARNINGS if warnings else ModelVersion.Status.READY,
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

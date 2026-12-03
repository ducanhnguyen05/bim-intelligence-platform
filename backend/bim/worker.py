"""The ingestion worker: claims queued versions from PostgreSQL and runs each in a child process.

Why a child process per job: IfcOpenShell is a C++ library. A crash (or a memory spike on a huge file) then
affects only that job; the worker survives, records the failure and moves on, and memory is returned to
the OS after every file.

Job states live on ModelVersion: queued -> processing -> ready | ready_with_warnings | failed.
A job whose heartbeat stops (worker killed, machine rebooted) is requeued, up to MAX_ATTEMPTS.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import time
from datetime import timedelta

from django.db import connection, transaction
from django.utils import timezone

from projects.models import ModelVersion

from . import worker_child

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
HEARTBEAT_SECONDS = 10
STALE_AFTER = timedelta(seconds=120)
DEFAULT_TIMEOUT_SECONDS = 1800


def claim():
    """Atomically take the oldest queued version, or return None. Safe with several workers."""
    with transaction.atomic():
        v = (
            ModelVersion.objects.select_for_update(skip_locked=True)
            .filter(status=ModelVersion.Status.QUEUED)
            .order_by("uploaded_at")
            .first()
        )
        if v is None:
            return None
        now = timezone.now()
        v.status = ModelVersion.Status.PROCESSING
        v.attempts += 1
        v.started_at = v.heartbeat_at = now
        v.finished_at = None
        v.save(update_fields=["status", "attempts", "started_at", "heartbeat_at", "finished_at"])
        return v


def requeue_stale(now=None) -> int:
    """Requeue processing versions whose heartbeat stopped; fail them after MAX_ATTEMPTS."""
    now = now or timezone.now()
    n = 0
    with transaction.atomic():
        stale = ModelVersion.objects.select_for_update(skip_locked=True).filter(
            status=ModelVersion.Status.PROCESSING, heartbeat_at__lt=now - STALE_AFTER
        )
        for v in stale:
            give_up(v, "stale", "Processing stopped unexpectedly (worker restarted or lost).")
            n += 1
    return n


def give_up(v: ModelVersion, code: str, message: str) -> None:
    """After a crash/timeout/stale job: requeue while attempts remain, otherwise fail."""
    if v.attempts < MAX_ATTEMPTS:
        ModelVersion.objects.filter(pk=v.pk).update(status=ModelVersion.Status.QUEUED, heartbeat_at=None)
        log.warning("version %s: %s, requeued (attempt %s of %s)", v.pk, code, v.attempts, MAX_ATTEMPTS)
    else:
        ModelVersion.objects.filter(pk=v.pk).update(
            status=ModelVersion.Status.FAILED,
            error={"stage": "worker", "code": code, "message": f"{message} Gave up after {v.attempts} attempts."},
            finished_at=timezone.now(),
        )
        log.error("version %s: %s, failed after %s attempts", v.pk, code, v.attempts)


def run_job(v: ModelVersion, timeout: float = DEFAULT_TIMEOUT_SECONDS, target: str = "bim.ingest.ingest") -> None:
    """Run one claimed version in a child process, keeping its heartbeat fresh."""
    from django.conf import settings

    overrides = {"db_name": connection.settings_dict["NAME"], "storage_root": str(settings.STORAGE_ROOT)}
    proc = mp.get_context("spawn").Process(target=worker_child.main, args=(str(v.pk), overrides, target), daemon=True)
    started = last_beat = time.monotonic()
    proc.start()
    while True:
        proc.join(1.0)
        if not proc.is_alive():
            break
        now = time.monotonic()
        if now - started > timeout:
            proc.kill()
            proc.join()
            give_up(v, "timeout", f"Processing took longer than {int(timeout)} seconds.")
            return
        if now - last_beat >= HEARTBEAT_SECONDS:
            last_beat = now
            ModelVersion.objects.filter(pk=v.pk, status=ModelVersion.Status.PROCESSING).update(
                heartbeat_at=timezone.now()
            )
    v.refresh_from_db()
    if proc.exitcode != 0 and v.status == ModelVersion.Status.PROCESSING:
        give_up(v, "crashed", f"The processing step crashed (exit code {proc.exitcode}).")


def work(once: bool = False, poll_seconds: float = 2.0, timeout: float = DEFAULT_TIMEOUT_SECONDS, stop=None) -> int:
    """Main loop. With once=True, process until the queue is empty, then return the number of jobs run."""
    done = 0
    while stop is None or not stop():
        requeue_stale()
        v = claim()
        if v is None:
            if once:
                return done
            time.sleep(poll_seconds)
            continue
        log.info("ingesting version %s (%s v%s, attempt %s)", v.pk, v.model_id, v.number, v.attempts)
        run_job(v, timeout=timeout)
        done += 1
    return done

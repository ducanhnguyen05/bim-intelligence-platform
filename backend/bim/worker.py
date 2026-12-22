"""The ingestion worker: claims queued versions from PostgreSQL and runs each in a child process.

Why a child process per job: IfcOpenShell is a C++ library. A crash (or a memory spike on a huge file) then
affects only that job; the worker survives, records the failure and moves on, and memory is returned to
the OS after every file.

Job states live on ModelVersion: queued -> processing -> ready | ready_with_warnings | failed.
A job whose heartbeat stops (worker killed, machine rebooted) is requeued, up to MAX_ATTEMPTS.

Ownership: every claim gets a fresh claim_token. Heartbeats, results, failures and requeues only apply while
the version is still `processing` with that token, so an attempt that was given up on (e.g. its worker was
paused past STALE_AFTER and the job was reclaimed) can neither commit results nor change the status.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import os
import signal
import time
import uuid
from datetime import timedelta

from django.db import connection, transaction
from django.utils import timezone

from projects.models import ModelVersion

from . import worker_child

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
HEARTBEAT_SECONDS = 10
WATCH_SECONDS = 0.25  # how often the worker checks its job's memory and timeout
CLAIM_LOCK = (0x1FD, 0)  # pg_advisory_xact_lock key: serializes claims so the concurrency cap holds
STALE_AFTER = timedelta(seconds=120)
DEFAULT_TIMEOUT_SECONDS = 1800


def claim():
    """Atomically take the oldest queued version, or return None. Safe with several workers.

    At most INGEST_MAX_CONCURRENT versions are processing at once, across all workers: claims are serialized by
    an advisory lock, so the count and the claim are consistent even when workers claim at the same moment.
    """
    from django.conf import settings

    with transaction.atomic():
        with connection.cursor() as c:
            c.execute("SELECT pg_advisory_xact_lock(%s, %s)", CLAIM_LOCK)
        cap = settings.INGEST_MAX_CONCURRENT
        if cap and ModelVersion.objects.filter(status=ModelVersion.Status.PROCESSING).count() >= cap:
            return None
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
        v.claim_token = uuid.uuid4()
        v.started_at = v.heartbeat_at = now
        v.finished_at = None
        v.save(update_fields=["status", "attempts", "claim_token", "started_at", "heartbeat_at", "finished_at"])
        return v


def owned(v: ModelVersion):
    """Queryset matching the version only while this attempt (its claim_token) still owns it."""
    return ModelVersion.objects.filter(pk=v.pk, status=ModelVersion.Status.PROCESSING, claim_token=v.claim_token)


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
    """After a crash/timeout/stale job: requeue while attempts remain, otherwise fail. Only for the owner."""
    if v.attempts < MAX_ATTEMPTS:
        n = owned(v).update(status=ModelVersion.Status.QUEUED, heartbeat_at=None, claim_token=None)
        if n:
            log.warning("version %s: %s, requeued (attempt %s of %s)", v.pk, code, v.attempts, MAX_ATTEMPTS)
    else:
        n = owned(v).update(
            status=ModelVersion.Status.FAILED,
            error={"stage": "worker", "code": code, "message": f"{message} Gave up after {v.attempts} attempts."},
            claim_token=None,
            finished_at=timezone.now(),
        )
        if n:
            log.error("version %s: %s, failed after %s attempts", v.pk, code, v.attempts)
    if not n:
        log.info("version %s: attempt %s no longer owns the job; nothing changed", v.pk, v.attempts)


def run_job(v: ModelVersion, timeout: float = DEFAULT_TIMEOUT_SECONDS, target: str = "bim.ingest.ingest") -> None:
    """Run one claimed version in a child process, keeping its heartbeat fresh."""
    from django.conf import settings

    memory_limit_mb = settings.INGEST_MEMORY_LIMIT_MB
    overrides = {
        "db_name": connection.settings_dict["NAME"],
        "storage_root": str(settings.STORAGE_ROOT),
        "address_space_limit_mb": settings.INGEST_ADDRESS_SPACE_LIMIT_MB,
    }
    proc = mp.get_context("spawn").Process(
        target=worker_child.main,
        args=(str(v.pk), str(v.claim_token), overrides, target, os.getpid()),
        daemon=True,
    )
    started = last_beat = time.monotonic()
    proc.start()
    peak_mb = 0
    while True:
        proc.join(WATCH_SECONDS)
        if not proc.is_alive():
            break
        rss = resident_mb(proc.pid)
        peak_mb = max(peak_mb, rss or 0)
        if memory_limit_mb and rss is not None and rss > memory_limit_mb:
            proc.kill()
            proc.join()
            fail_now(v, "memory_limit", memory_message(memory_limit_mb))
            return
        now = time.monotonic()
        if now - started > timeout:
            proc.kill()
            proc.join()
            give_up(v, "timeout", f"Processing took longer than {int(timeout)} seconds.")
            return
        if now - last_beat >= HEARTBEAT_SECONDS:
            last_beat = now
            owned(v).update(heartbeat_at=timezone.now())
    # No refresh_from_db() here: `v` must keep this attempt's claim token. give_up() only acts while this
    # attempt still owns the job (a child that recorded its own failure has already left `processing`).
    if proc.exitcode == worker_child.MEMORY_EXIT_CODE:
        fail_now(v, "memory_limit", memory_message(memory_limit_mb))
    elif proc.exitcode == -signal.SIGKILL:  # not killed by us: the kernel or an operator (e.g. out of memory)
        fail_now(v, "killed", "The processing step was killed by the system (possibly out of memory).")
    elif proc.exitcode != 0:
        give_up(v, "crashed", f"The processing step crashed (exit code {proc.exitcode}).")


def memory_message(limit_mb: int) -> str:
    return (
        f"Processing this file needed more than the {limit_mb} MB memory limit for one job. "
        "An administrator can raise INGEST_MEMORY_LIMIT_MB and retry it."
    )


def fail_now(v: ModelVersion, code: str, message: str) -> None:
    """Fail without automatic retry: repeating the same file would exhaust the same resources again."""
    n = owned(v).update(
        status=ModelVersion.Status.FAILED,
        error={"stage": "worker", "code": code, "message": message},
        claim_token=None,
        finished_at=timezone.now(),
    )
    if n:
        log.error("version %s: %s (attempt %s), not retried automatically", v.pk, code, v.attempts)


def resident_mb(pid: int) -> int | None:
    """Resident (physical) memory of a process in MB, from /proc (Linux); None where unavailable."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError):
        return None
    return None


def work(
    once: bool = False,
    poll_seconds: float = 2.0,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    stop=None,
    periodic=None,
    side=None,
) -> int:
    """Main loop. With once=True, process until the queue is empty, then return the number of jobs run. `periodic`
    is called before every queue check (between jobs, never during one): the service scheduler decides itself
    whether its time has come. `side` runs one smaller job of another queue (document text extraction) and returns
    whether it found one; it is only called when no IFC version is waiting, so models keep priority."""
    done = 0
    while stop is None or not stop():
        if periodic is not None:
            periodic()
        requeue_stale()
        v = claim()
        if v is None:
            if side is not None and side():
                done += 1
                continue
            if once:
                return done
            time.sleep(poll_seconds)
            continue
        log.info("ingesting version %s (%s v%s, attempt %s)", v.pk, v.model_id, v.number, v.attempts)
        run_job(v, timeout=timeout)
        done += 1
    return done

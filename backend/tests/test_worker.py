"""The worker runs jobs in spawned child processes, so these tests commit data (transaction=True)."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from bim import worker
from bim.models import ElementSnapshot
from projects.models import ModelVersion
from projects.services import add_version

from .ifc_edits import MINIMAL_IFC4, demo_bytes

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def storage(tmp_path, settings):
    settings.STORAGE_ROOT = tmp_path / "storage"


@pytest.fixture
def queued(ifc_model, alice):
    v, _ = add_version(ifc_model, alice, [demo_bytes()], "house.ifc")
    return v


def test_the_worker_processes_the_queue_in_a_child_process(queued):
    assert worker.work(once=True) == 1
    queued.refresh_from_db()
    assert (queued.status, queued.attempts) == ("ready", 1)
    assert ElementSnapshot.objects.filter(version=queued).count() == 11


def test_claim_takes_the_oldest_queued_version(queued, ifc_model, alice, settings):
    settings.INGEST_MAX_CONCURRENT = 2  # this test holds two claims at once
    newer, _ = add_version(ifc_model, alice, [MINIMAL_IFC4], "later.ifc")
    first = worker.claim()
    assert first.pk == queued.pk
    assert (first.status, first.attempts) == ("processing", 1) and first.heartbeat_at
    assert worker.claim().pk == newer.pk
    assert worker.claim() is None


def test_a_crashing_job_is_retried_then_failed(queued):
    for attempt in (1, 2, 3):
        v = worker.claim()
        assert v.attempts == attempt
        worker.run_job(v, target="tests.worker_targets.crash")
        v.refresh_from_db()
        assert v.status == ("queued" if attempt < 3 else "failed")
    assert (v.error["stage"], v.error["code"]) == ("worker", "crashed")
    assert "exit code 3" in v.error["message"]
    assert worker.claim() is None


def test_a_hanging_job_is_killed_at_the_timeout(queued):
    v = worker.claim()
    worker.run_job(v, timeout=1, target="tests.worker_targets.hang")
    v.refresh_from_db()
    assert (v.status, v.attempts) == ("queued", 1)


def test_stale_jobs_are_requeued_and_eventually_failed(queued):
    old = timezone.now() - worker.STALE_AFTER - timedelta(seconds=1)
    ModelVersion.objects.filter(pk=queued.pk).update(status="processing", heartbeat_at=old, attempts=1)
    assert worker.requeue_stale() == 1
    queued.refresh_from_db()
    assert queued.status == "queued"
    ModelVersion.objects.filter(pk=queued.pk).update(status="processing", heartbeat_at=old, attempts=3)
    worker.requeue_stale()
    queued.refresh_from_db()
    assert (queued.status, queued.error["code"]) == ("failed", "stale")


def test_a_fresh_heartbeat_is_not_stale(queued):
    ModelVersion.objects.filter(pk=queued.pk).update(status="processing", heartbeat_at=timezone.now(), attempts=1)
    assert worker.requeue_stale() == 0


def test_management_command_once(queued, capsys):
    call_command("ingest_worker", "--once")
    queued.refresh_from_db()
    assert queued.status == "ready"
    assert "stopped after 1 job(s)" in capsys.readouterr().out


def test_management_command_heartbeat_file(queued, tmp_path):
    beat = tmp_path / "heartbeat"
    call_command("ingest_worker", "--once", "--heartbeat-file", str(beat))
    assert beat.is_file()  # touched on every queue check, so a container health check can see the loop is alive

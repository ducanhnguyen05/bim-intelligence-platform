"""Concurrent document operations (lock order 1, 4b, 4g-4j). As in test_service_concurrency: the first operation stops
inside its transaction after taking its locks, the second is seen waiting for a lock, then both finish."""

from __future__ import annotations

import pytest

from documents import extraction, services, storage
from documents import synthetic as pdfs
from documents.models import DocumentBlob, DocumentRevision

from .document_helpers import META, extract_all, latest, new_document, published
from .test_task_concurrency import code, in_thread, pause_in, race

pytestmark = pytest.mark.django_db(transaction=True)


def staged(body: bytes) -> storage.Staged:
    return storage.stage([body], 10**9)


def create(dv, user, body, title):
    s = staged(body)
    try:
        return services.create_document(user, dv.project.pk, META | {"title": title}, s, "x.pdf")
    finally:
        s.discard()


def test_two_uploads_of_the_same_bytes_share_one_stored_file(dv, monkeypatch):
    r = race(
        monkeypatch,
        services,
        "event",
        lambda: create(dv, dv.fiona, pdfs.manual(), "A"),
        lambda: create(dv, dv.frank, pdfs.manual(), "B"),
    )
    assert [code(x) for x in r] == ["ok", "ok"]
    assert DocumentBlob.objects.count() == 1
    assert DocumentRevision.objects.count() == 2


def test_two_uploads_racing_for_the_last_quota(dv, monkeypatch, settings):
    settings.DOCUMENT_PROJECT_QUOTA_BYTES = len(pdfs.manual()) + 10
    r = race(
        monkeypatch,
        services,
        "event",
        lambda: create(dv, dv.fiona, pdfs.manual(), "A"),
        lambda: create(dv, dv.frank, pdfs.manual(revision="Z"), "B"),
    )
    assert [code(x) for x in r] == ["ok", "quota_exceeded"]
    assert DocumentRevision.objects.count() == 1


def test_a_link_waits_for_a_withdrawal_and_is_then_refused_as_stale(dv, monkeypatch):
    doc = published(dv)
    version = doc.row_version
    r = race(
        monkeypatch,
        services,
        "event",
        lambda: services.withdraw(dv.fiona, doc.pk, version, "Recalled"),
        lambda: services.add_link(dv.frank, doc.pk, version, {"kind": "project"}, applies=True, reason="x"),
    )
    assert [code(x) for x in r] == ["ok", "stale"]


def test_a_publication_and_a_discard_of_the_same_draft(dv, monkeypatch):
    doc = new_document(dv)
    extract_all()
    services.add_link(dv.fiona, doc.pk, doc.row_version, {"kind": "asset", "id": str(dv.asset.pk)})
    rev = latest(doc)
    v = rev.row_version
    r = race(
        monkeypatch,
        services,
        "event",
        lambda: services.publish(dv.fiona, rev.pk, v, applies=True),
        lambda: services.discard(dv.frank, rev.pk, v, "Duplicate"),
    )
    assert [code(x) for x in r] == ["ok", "stale"]
    assert latest(doc).review_state == "published"


def test_a_worker_skips_a_revision_that_is_being_discarded(dv, monkeypatch):
    doc = new_document(dv)
    rev = latest(doc)
    paused, release = pause_in(monkeypatch, services, "event")
    t1, r1 = in_thread(lambda: services.discard(dv.fiona, rev.pk, rev.row_version, "Wrong file"))
    assert paused.wait(30)
    t2, r2 = in_thread(extraction.run_next)  # SKIP LOCKED: does not wait for the discard
    t2.join(30)
    assert r2 == {"value": False}
    release.set()
    t1.join(30)
    assert code(r1) == "ok"
    rev.refresh_from_db()
    assert (rev.review_state, rev.extraction_state, rev.extraction_code) == ("discarded", "failed", "cancelled")
    assert extraction.run_next() is False


def test_a_worker_result_after_a_discard_is_dropped_without_an_error(dv, monkeypatch):
    doc = new_document(dv)
    real = extraction.run_child

    def discard_meanwhile(path, heartbeat=None):
        result = real(path, heartbeat)
        rev = latest(doc)
        services.discard(dv.fiona, rev.pk, rev.row_version, "Changed my mind")
        return result

    monkeypatch.setattr(extraction, "run_child", discard_meanwhile)
    assert extraction.run_next() is True
    rev = latest(doc)
    assert (rev.review_state, rev.extraction_state) == ("discarded", "failed")
    assert not rev.pages.exists()
    assert extraction.requeue_stale() == 0


def test_two_workers_never_claim_the_same_revision(dv, monkeypatch):
    new_document(dv)
    paused, release = pause_in(monkeypatch, DocumentRevision, "save")
    t1, r1 = in_thread(extraction.claim)
    assert paused.wait(30)
    t2, r2 = in_thread(extraction.claim)
    t2.join(30)
    assert r2 == {"value": None}  # the row is locked by the first claim: skipped, not waited for
    release.set()
    t1.join(30)
    assert r1["value"].extraction_state == "running"

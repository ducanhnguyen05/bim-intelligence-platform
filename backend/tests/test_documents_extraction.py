"""CP3.1 S3: PDF text extraction in a limited child process, run by the ingest worker between IFC jobs."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from bim import worker
from documents import extraction, storage
from documents import synthetic as pdfs
from documents.models import DocumentEvent, DocumentPage, DocumentRevision

from .document_helpers import META, extract_all, latest, new_document

X = DocumentRevision.Extraction


def extracted(dv, body, meta=None) -> DocumentRevision:
    doc = new_document(dv, body, meta)
    assert extraction.run_next() is True
    rev = latest(doc)
    rev.refresh_from_db()
    return rev


def test_a_text_pdf_becomes_ready_with_labelled_pages_quality_and_codes(dv):
    rev = extracted(dv, pdfs.manual())
    assert (rev.extraction_state, rev.page_count, rev.pages_with_text) == ("ready", 4, 4)
    assert rev.engine.startswith("pypdf 7.4.")
    assert rev.normaliser_version == 1
    pages = list(rev.pages.order_by("page_number"))
    assert [p.label for p in pages] == ["i", "1", "2", "3"]
    assert "Käyttö- ja huolto-ohje" in pages[0].text
    assert "f7592x592h1" in pages[2].codes.split()
    assert "ahuh1" in pages[2].codes.split()
    assert rev.claim_token is None and rev.heartbeat_at is None
    assert DocumentEvent.objects.filter(revision=rev, kind="extraction").count() == 1


def test_scanned_and_mixed_files_are_marked_no_text_and_partial(dv):
    scan = extracted(dv, pdfs.scanned(2))
    assert (scan.extraction_state, scan.page_count, scan.pages_with_text) == ("no_text", 2, 0)
    mixed = extracted(dv, pdfs.mixed(), META | {"title": "Commissioning"})
    assert mixed.extraction_state == "partial"
    assert [p.quality for p in mixed.pages.order_by("page_number")] == ["text", "no_text", "partial"]


@pytest.mark.parametrize("user_password", ["", "user-secret"])
def test_every_encrypted_pdf_is_unsupported_even_with_an_owner_password_only(dv, user_password):
    rev = extracted(dv, pdfs.encrypted(pdfs.manual(), user_password=user_password))
    assert (rev.extraction_state, rev.extraction_code) == ("unsupported", "encrypted")
    assert "password" in rev.extraction_detail
    assert not rev.pages.exists()
    assert rev.page_count is None


def test_a_damaged_pdf_fails_without_pages(dv):
    rev = extracted(dv, pdfs.manual()[:1500])
    assert (rev.extraction_state, rev.extraction_code) == ("failed", "invalid_pdf")
    assert not rev.pages.exists()


def test_limits_make_a_file_unsupported_and_store_no_partial_text(dv, settings):
    settings.DOCUMENT_MAX_PAGES = 10
    rev = extracted(dv, pdfs.many_pages(11))
    assert (rev.extraction_state, rev.extraction_code) == ("unsupported", "limit_pages")
    settings.DOCUMENT_MAX_PAGES = 2000
    settings.DOCUMENT_MAX_PAGE_CHARS = 100
    rev = extracted(dv, pdfs.manual(), META | {"title": "Long page"})
    assert (rev.extraction_state, rev.extraction_code) == ("unsupported", "limit_page_text")
    settings.DOCUMENT_MAX_PAGE_CHARS = 100_000
    settings.DOCUMENT_MAX_TOTAL_CHARS = 500
    rev = extracted(dv, pdfs.many_pages(40), META | {"title": "Many pages"})
    assert (rev.extraction_state, rev.extraction_code) == ("unsupported", "limit_total_text")
    assert not DocumentPage.objects.exists()


def test_a_child_over_its_time_limit_is_killed_and_the_file_fails_without_retry(dv, monkeypatch, tmp_path):
    slow = tmp_path / "slow_child.py"
    slow.write_text("import time\nwhile True:\n    time.sleep(0.05)\n")
    monkeypatch.setattr(extraction, "CHILD", slow)
    monkeypatch.setattr(extraction.settings, "DOCUMENT_EXTRACT_TIMEOUT_SECONDS", 1)
    rev = extracted(dv, pdfs.manual())
    assert (rev.extraction_state, rev.extraction_code, rev.attempts) == ("failed", "timeout", 1)


def test_a_child_over_its_memory_limit_fails_without_retry(dv, monkeypatch, tmp_path):
    hungry = tmp_path / "hungry_child.py"
    hungry.write_text("import os\ntry:\n    x = bytearray(4 * 1024**3)\nexcept MemoryError:\n    os._exit(75)\n")
    monkeypatch.setattr(extraction, "CHILD", hungry)
    monkeypatch.setattr(extraction.settings, "DOCUMENT_EXTRACT_MEMORY_MB", 256)
    rev = extracted(dv, pdfs.manual())
    assert (rev.extraction_state, rev.extraction_code) == ("failed", "memory_limit")


def test_the_child_gets_no_secrets_and_cannot_write_files(dv, monkeypatch, tmp_path):
    spy = tmp_path / "spy_child.py"
    target = tmp_path / "written.txt"
    spy.write_text(
        "import json, os, sys\n"
        "env = sorted(os.environ)\n"
        "try:\n"
        f"    open({str(target)!r}, 'w').write('x' * 10)\n"
        "    wrote = True\n"
        "except OSError:\n"
        "    wrote = False\n"
        "print(json.dumps({'t': 'error', 'code': 'invalid_pdf', 'env': env, 'wrote': wrote, 'cwd': os.getcwd()}))\n"
    )
    monkeypatch.setattr(extraction, "CHILD", spy)
    seen = {}
    real_parse = extraction.parse

    def capture(output):
        seen.update(json.loads(output.decode().splitlines()[-1]))
        return real_parse(output)

    monkeypatch.setattr(extraction, "parse", capture)
    extracted(dv, pdfs.manual())
    assert set(seen["env"]) <= {"PATH", "LANG", "LC_ALL", "HOME", "LC_CTYPE"}
    assert seen["cwd"] == "/"
    assert not (target.exists() and target.stat().st_size > 0)  # RLIMIT_FSIZE=0: no file grows


def test_a_crashing_child_is_retried_three_times_then_fails(dv, monkeypatch, tmp_path):
    crash = tmp_path / "crash_child.py"
    crash.write_text("import os\nos._exit(3)\n")
    monkeypatch.setattr(extraction, "CHILD", crash)
    doc = new_document(dv)
    assert extract_all() == 3
    rev = latest(doc)
    assert (rev.extraction_state, rev.extraction_code, rev.attempts) == ("failed", "crashed", 3)


@pytest.mark.parametrize(
    "output",
    [
        b"",
        b"not json\n",
        b'{"t": "head", "pages": 2}\n{"t": "page", "n": 1, "label": "", "text": "a", "images": false}\n{"t": "end"}\n',
        b'{"t": "head", "pages": 1}\n{"t": "page", "n": 2, "label": "", "text": "a", "images": false}\n{"t": "end"}\n',
        b'{"t": "error", "code": "made_up"}\n',
    ],
)
def test_output_that_breaks_the_protocol_fails_and_writes_nothing(dv, monkeypatch, output):
    monkeypatch.setattr(extraction, "run_child", lambda path, heartbeat=None: ("ok", output))
    rev = extracted(dv, pdfs.manual())
    assert (rev.extraction_state, rev.extraction_code) == ("failed", "bad_output")
    assert not rev.pages.exists()


def test_text_is_normalised_and_cannot_carry_control_or_marker_characters(dv, monkeypatch):
    text = "Cafe\u0301 \x00bad\x07\r\nline   \n\n\n\nnext \ue000mark\ue001"
    page = {"t": "page", "n": 1, "label": "i\x00", "text": text, "images": False}
    out = b"\n".join(json.dumps(x).encode() for x in ({"t": "head", "pages": 1}, page, {"t": "end"})) + b"\n"
    monkeypatch.setattr(extraction, "run_child", lambda path, heartbeat=None: ("ok", out))
    rev = extracted(dv, pdfs.manual())
    page = rev.pages.get()
    assert page.text == "Café  bad\nline\n\nnext  mark"  # NFC, controls and markers become spaces
    assert page.label == "i"


def test_a_result_is_dropped_when_the_attempt_no_longer_owns_the_revision(dv, monkeypatch):
    doc = new_document(dv)
    real = extraction.run_child

    def steal(path, heartbeat=None):
        result = real(path, heartbeat)
        DocumentRevision.objects.filter(document=doc).update(claim_token=uuid.uuid4())  # another attempt took it
        return result

    monkeypatch.setattr(extraction, "run_child", steal)
    extraction.run_next()
    rev = latest(doc)
    assert rev.extraction_state == "running"
    assert not rev.pages.exists()


def test_a_stale_claim_is_queued_again_and_then_completes(dv):
    doc = new_document(dv)
    rev = extraction.claim()
    DocumentRevision.objects.filter(pk=rev.pk).update(heartbeat_at=timezone.now() - timedelta(minutes=10))
    assert extraction.requeue_stale() == 1
    rev.refresh_from_db()
    assert (rev.extraction_state, rev.claim_token) == ("queued", None)
    extract_all()
    assert latest(doc).extraction_state == "ready"
    assert latest(doc).attempts == 2


def test_extraction_waits_without_using_an_attempt_when_the_database_disk_is_short(dv, settings, monkeypatch):
    doc = new_document(dv)
    settings.DOCUMENT_DB_DISK_PATH = str(dv.tmp)
    monkeypatch.setattr(storage, "free_bytes", lambda path: 1024)
    assert extraction.run_next() is False
    rev = latest(doc)
    assert (rev.extraction_state, rev.attempts) == ("deferred", 0)
    assert rev.defer_until > timezone.now()
    monkeypatch.setattr(storage, "free_bytes", lambda path: 10**15)
    assert extraction.run_next() is False  # not before defer_until
    DocumentRevision.objects.filter(pk=rev.pk).update(defer_until=timezone.now() - timedelta(seconds=1))
    assert extraction.run_next() is True
    assert latest(doc).extraction_state == "ready"


def test_a_missing_or_replaced_stored_file_fails_the_extraction(dv):
    doc = new_document(dv)
    path = storage.blob_path(latest(doc).blob)
    path.unlink()
    path.symlink_to(dv.tmp)
    extraction.run_next()
    assert (latest(doc).extraction_state, latest(doc).extraction_code) == ("failed", "missing_file")


def test_the_worker_runs_ifc_jobs_first_then_documents(dv, monkeypatch):
    order = []
    from types import SimpleNamespace

    claims = iter([SimpleNamespace(pk=1, model_id=1, number=1, attempts=1), None, None, None])
    monkeypatch.setattr(worker, "claim", lambda: next(claims))
    monkeypatch.setattr(worker, "requeue_stale", lambda now=None: 0)
    monkeypatch.setattr(worker, "run_job", lambda v, timeout=None: order.append("ifc"))
    side = iter([True, False])
    assert worker.work(once=True, side=lambda: order.append("doc") or next(side)) == 2
    assert order == ["ifc", "doc", "doc"]


def test_pages_cannot_be_changed_or_added_after_extraction(dv):
    rev = extracted(dv, pdfs.manual())
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as c:
        c.execute("UPDATE document_page SET text = 'changed' WHERE revision_id = %s", [rev.pk])
    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentPage.objects.create(revision=rev, page_number=5, text="x", char_count=1, quality="text")
    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentRevision.objects.filter(pk=rev.pk).update(page_count=9)

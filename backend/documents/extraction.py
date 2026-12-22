"""Text extraction of uploaded PDFs, run by the ingestion worker between IFC jobs (ADR-007, S3).

States on DocumentRevision.extraction_state: queued -> running -> ready | partial | no_text | unsupported | failed,
and deferred (waiting for disk space, no attempt used). Same ownership rules as IFC ingestion (bim/worker.py): every
claim gets a fresh claim_token, and results only count while the revision is still `running` with that token.

The child (pdf_child.py) runs pypdf in a separate interpreter started with `-I -B`, a minimal environment (no Django
settings, no database credentials), and limits set before it starts: address space, CPU time, no file writes, few
open files, killed with the worker (PR_SET_PDEATHSIG). This container does not allow network namespaces, so the
child is not cut off from the network; it has nothing to connect with and pypdf opens no connections. Same-user
process limits are not a sandbox: before untrusted public uploads, stronger isolation needs its own decision.

Retries: a crash of the child or a lost worker is retried (3 attempts). A timeout or the memory limit is not: the same
file would hit it again. An encrypted file or one over a limit is `unsupported`; a malformed one `failed`. Neither
can be published. Nothing is written to the database unless the child's output passed every check; pages, page
count and the final state are committed together.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import logging
import os
import re
import resource
import selectors
import signal
import subprocess
import sys
import time
import unicodedata
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import storage
from .models import DocumentEvent, DocumentPage, DocumentRevision

log = logging.getLogger(__name__)

X = DocumentRevision.Extraction
MAX_ATTEMPTS = 3
STALE_AFTER = timedelta(seconds=120)
HEARTBEAT_SECONDS = 10
DEFER_FOR = timedelta(minutes=5)
NORMALISER_VERSION = 1
CHILD = Path(__file__).with_name("pdf_child.py")
MEMORY_EXIT_CODE = 75
PR_SET_PDEATHSIG = 1
INSERT_BATCH = 200
LOW_TEXT = 80  # characters: below this, a page with images counts as partly scanned

UNSUPPORTED = {
    "encrypted": "The PDF is encrypted or password-protected. Upload a copy without protection.",
    "limit_pages": "The PDF has more pages than allowed.",
    "limit_page_text": "A page has more text than allowed.",
    "limit_total_text": "The PDF has more text than allowed.",
    "limit_output": "The PDF produced more output than allowed.",
}
FAILED = {
    "invalid_pdf": "The file could not be read as a PDF (damaged or not a PDF).",
    "no_pages": "The PDF has no pages.",
    "bad_output": "The text could not be read reliably.",
    "timeout": "Reading the PDF took too long.",
    "memory_limit": "Reading the PDF needed more memory than allowed.",
    "crashed": "Reading the PDF failed repeatedly.",
    "stale": "Processing stopped unexpectedly (worker restarted).",
    "missing_file": "The stored file is missing or damaged. An administrator has to check the storage.",
    "cancelled": "Processing stopped: the revision was discarded or rejected.",  # set by services, not the worker
}


# --- claiming ---------------------------------------------------------------------------------------------------------


def owned(rev: DocumentRevision):
    return DocumentRevision.objects.filter(
        pk=rev.pk,
        extraction_state=X.RUNNING,
        claim_token=rev.claim_token,
        review_state__in=DocumentRevision.UNPUBLISHED,
    )


def _record(rev_id, state: str, code: str = "") -> None:
    rev = DocumentRevision.objects.get(pk=rev_id)
    DocumentEvent.objects.create(
        project_id=rev.project_id, document_id=rev.document_id, revision=rev, actor=None, actor_name="",
        operation="extraction", at=timezone.now(), kind=DocumentEvent.Kind.EXTRACTION,
        changes={"extraction_state": [X.RUNNING, state], **({"code": code} if code else {})},
    )  # fmt: skip


def claim() -> DocumentRevision | None:
    """Take the oldest queued (or due deferred) revision of an unpublished draft, or None. Safe with several workers.

    With too little database space, the candidate is marked `deferred` for a while instead, without using an attempt,
    and nothing runs (no busy loop on a full disk)."""
    now = timezone.now()
    with transaction.atomic():
        rev = (
            DocumentRevision.objects.select_for_update(skip_locked=True)
            .filter(review_state__in=DocumentRevision.UNPUBLISHED)
            .filter(Q(extraction_state=X.QUEUED) | Q(extraction_state=X.DEFERRED, defer_until__lte=now))
            .order_by("uploaded_at")
            .first()
        )
        if rev is None:
            return None
        if not storage.database_has_room():
            if rev.extraction_state != X.DEFERRED:
                log.warning("document revision %s: deferred, the database disk is short of space", rev.pk)
            rev.extraction_state, rev.defer_until = X.DEFERRED, now + DEFER_FOR
            rev.save(update_fields=["extraction_state", "defer_until"])
            return None
        rev.extraction_state, rev.attempts, rev.claim_token = X.RUNNING, rev.attempts + 1, uuid.uuid4()
        rev.heartbeat_at, rev.defer_until = now, None
        rev.save(update_fields=["extraction_state", "attempts", "claim_token", "heartbeat_at", "defer_until"])
        return rev


def requeue_stale(now=None) -> int:
    now = now or timezone.now()
    n = 0
    with transaction.atomic():
        stale = DocumentRevision.objects.select_for_update(skip_locked=True).filter(
            extraction_state=X.RUNNING,
            review_state__in=DocumentRevision.UNPUBLISHED,
            heartbeat_at__lt=now - STALE_AFTER,
        )
        for rev in stale:
            give_up(rev, "stale")
            n += 1
    return n


def give_up(rev: DocumentRevision, code: str) -> None:
    """A retryable problem: queue again while attempts remain, otherwise fail. Only for the owning attempt."""
    if rev.attempts < MAX_ATTEMPTS:
        owned(rev).update(extraction_state=X.QUEUED, claim_token=None, heartbeat_at=None)
        log.warning("document revision %s: %s, queued again (attempt %s of %s)", rev.pk, code, rev.attempts,
                    MAX_ATTEMPTS)  # fmt: skip
    else:
        finish(rev, X.FAILED, "crashed" if code != "stale" else "stale")


def finish(rev: DocumentRevision, state: str, code: str) -> bool:
    """End an attempt without pages: unsupported or failed, with a safe explanation. Returns False if not owned."""
    detail = (UNSUPPORTED if state == X.UNSUPPORTED else FAILED).get(code, "")
    with transaction.atomic():
        n = owned(rev).update(
            extraction_state=state, extraction_code=code, extraction_detail=detail, claim_token=None,
            heartbeat_at=None, extracted_at=timezone.now(), engine=engine(),
        )  # fmt: skip
        if n:
            _record(rev.pk, state, code)
    if n:
        log.info("document revision %s: %s (%s)", rev.pk, state, code)
    return bool(n)


def engine() -> str:
    try:
        from pypdf import __version__
    except ImportError:  # pragma: no cover
        __version__ = "?"
    return f"pypdf {__version__}"[:32]


# --- the child process ------------------------------------------------------------------------------------------------


def _limits(timeout: int, memory_mb: int, parent: int):
    def apply():
        mb = 1024 * 1024
        for res, value in (
            (resource.RLIMIT_AS, memory_mb * mb),
            (resource.RLIMIT_CPU, timeout + 5),
            (resource.RLIMIT_FSIZE, 0),  # no file writes
            (resource.RLIMIT_NOFILE, 32),
            (resource.RLIMIT_CORE, 0),
        ):
            _, hard = resource.getrlimit(res)
            soft = value if hard == resource.RLIM_INFINITY else min(value, hard)
            resource.setrlimit(res, (soft, hard))
        with contextlib.suppress(OSError, AttributeError):
            ctypes.CDLL("libc.so.6", use_errno=True).prctl(PR_SET_PDEATHSIG, signal.SIGKILL)
        if os.getppid() != parent:
            os._exit(1)

    return apply


def output_cap() -> int:
    """Upper bound of the child's output: escaped text (up to 6 bytes per character) plus per-page overhead."""
    return settings.DOCUMENT_MAX_TOTAL_CHARS * 6 + settings.DOCUMENT_MAX_PAGES * 512 + 64 * 1024


def run_child(path: Path, heartbeat=lambda: None) -> tuple[str, bytes]:
    """Run the child on one file. Returns (outcome, output): ok, timeout, memory_limit, limit_output or crashed."""
    timeout = settings.DOCUMENT_EXTRACT_TIMEOUT_SECONDS
    cmd = [sys.executable, "-I", "-B", str(CHILD), str(path), str(settings.DOCUMENT_MAX_PAGES),
           str(settings.DOCUMENT_MAX_PAGE_CHARS), str(settings.DOCUMENT_MAX_TOTAL_CHARS)]  # fmt: skip
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "HOME": "/nonexistent"}
    proc = subprocess.Popen(  # noqa: S603 - fixed interpreter and script, the path is ours
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, cwd="/",
        close_fds=True, preexec_fn=_limits(timeout, settings.DOCUMENT_EXTRACT_MEMORY_MB, os.getpid()),
    )  # fmt: skip
    cap, out, outcome = output_cap(), bytearray(), None
    started = last_beat = time.monotonic()
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ)
    try:
        while True:
            now = time.monotonic()
            if now - started > timeout:
                outcome = "timeout"
                break
            if now - last_beat >= HEARTBEAT_SECONDS:
                last_beat = now
                heartbeat()
            if not sel.select(timeout=0.25):
                continue
            chunk = os.read(proc.stdout.fileno(), 1024 * 1024)
            if not chunk:
                break
            out += chunk
            if len(out) > cap:
                outcome = "limit_output"
                break
    finally:
        sel.close()
        if outcome is not None:
            proc.kill()
        try:
            code = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            code = proc.wait()
        proc.stdout.close()
    if outcome is not None:
        return outcome, b""
    if code == MEMORY_EXIT_CODE:
        return "memory_limit", b""
    if code == -signal.SIGXCPU:
        return "timeout", b""
    if code == -signal.SIGKILL:  # killed by the kernel (out of memory) or an operator
        return "memory_limit", b""
    if code != 0:
        return "crashed", b""
    return "ok", bytes(out)


# --- checking and normalising the output ----------------------------------------------------------------------

CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\ue000\ue001]")  # and the two search snippet markers
BLANK_RUNS = re.compile(r"\n{3,}")
TRAILING = re.compile(r"[ \t]+\n")
# Equipment and product codes: letters and digits joined by - _ . / or digits inside a word (AHU-01, F7-592x592-H1).
CODE = re.compile(r"\b(?=[A-Za-z0-9._/-]*\d)(?=[A-Za-z0-9._/-]*[A-Za-z])[A-Za-z0-9]+(?:[-_./][A-Za-z0-9]+)*\b")
MAX_CODES = 2000


def normalise(text: str) -> str:
    """Deterministic, version NORMALISER_VERSION: NFC, no control characters but newline and tab, no trailing blanks,
    at most one empty line in a row."""
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    text = CONTROL.sub(" ", text)
    text = TRAILING.sub("\n", text)
    return BLANK_RUNS.sub("\n\n", text).strip()


def codes(text: str) -> str:
    """Codes on the page, letters and digits only and lower-case (AHU-01 -> ahu01), for code search."""
    seen = []
    for m in CODE.finditer(text):
        c = re.sub(r"[^0-9a-z]", "", m.group(0).lower())
        if 3 <= len(c) <= 40 and c not in seen:
            seen.append(c)
            if len(seen) >= MAX_CODES:
                break
    return " ".join(seen)


class BadOutput(Exception):
    pass


def parse(output: bytes) -> tuple[str, list[dict] | str]:
    """('pages', [...]) or ('unsupported'|'failed', code). Re-checks the order, the counts and every limit."""
    try:
        lines = [json.loads(line) for line in output.decode("ascii").splitlines() if line]
    except (UnicodeDecodeError, ValueError) as exc:
        raise BadOutput from exc
    if not lines or not isinstance(lines[-1], dict):
        raise BadOutput
    last = lines[-1]
    if last.get("t") == "error":
        code = last.get("code")
        if code in UNSUPPORTED:
            return X.UNSUPPORTED, code
        if code in FAILED:
            return X.FAILED, code
        raise BadOutput
    head = lines[0]
    if head.get("t") != "head" or last.get("t") != "end" or type(head.get("pages")) is not int:
        raise BadOutput
    n = head["pages"]
    pages = lines[1:-1]
    if not 1 <= n <= settings.DOCUMENT_MAX_PAGES or len(pages) != n:
        raise BadOutput
    total, out = 0, []
    for i, p in enumerate(pages, start=1):
        text, label = p.get("text"), p.get("label")
        if p.get("t") != "page" or p.get("n") != i or not isinstance(text, str) or not isinstance(label, str):
            raise BadOutput
        if len(text) > settings.DOCUMENT_MAX_PAGE_CHARS:
            return X.UNSUPPORTED, "limit_page_text"
        total += len(text)
        if total > settings.DOCUMENT_MAX_TOTAL_CHARS:
            return X.UNSUPPORTED, "limit_total_text"
        text = normalise(text)
        label = CONTROL.sub("", unicodedata.normalize("NFC", label)).strip()[:64]
        images = p.get("images") is True
        chars = len(text)
        q = DocumentPage.Quality
        quality = q.NO_TEXT if chars == 0 else q.PARTIAL if images and chars < LOW_TEXT else q.TEXT
        out.append({"page_number": i, "label": label, "text": text, "char_count": chars, "quality": quality,
                    "has_images": images, "codes": codes(text)})  # fmt: skip
    return "pages", out


def save_pages(rev: DocumentRevision, pages: list[dict]) -> bool:
    """Commit pages, page count and the final state together, only while this attempt still owns the revision."""
    q = DocumentPage.Quality
    with_text = sum(1 for p in pages if p["quality"] == q.TEXT)
    state = (X.READY if with_text == len(pages) else
             X.NO_TEXT if all(p["quality"] == q.NO_TEXT for p in pages) else X.PARTIAL)  # fmt: skip
    with transaction.atomic():
        locked = owned(rev).select_for_update().first()
        if locked is None:
            log.info("document revision %s: attempt %s no longer owns the job; nothing saved", rev.pk, rev.attempts)
            return False
        DocumentRevision.objects.filter(pk=rev.pk).update(page_count=len(pages))
        for i in range(0, len(pages), INSERT_BATCH):
            DocumentPage.objects.bulk_create(
                [DocumentPage(revision_id=rev.pk, **p) for p in pages[i : i + INSERT_BATCH]]
            )
        DocumentRevision.objects.filter(pk=rev.pk).update(
            extraction_state=state, pages_with_text=with_text, text_chars=sum(p["char_count"] for p in pages),
            extracted_at=timezone.now(), engine=engine(), normaliser_version=NORMALISER_VERSION,
            claim_token=None, heartbeat_at=None, extraction_code="", extraction_detail="",
        )  # fmt: skip
        _record(rev.pk, state)
    log.info("document revision %s: %s, %s page(s)", rev.pk, state, len(pages))
    return True


# --- one job ---------------------------------------------------------------------------------------------------------


def run(rev: DocumentRevision) -> None:
    path = storage.blob_path(rev.blob)
    if path.is_symlink() or not storage.same_bytes(path, rev.blob.sha256, rev.blob.size_bytes):
        finish(rev, X.FAILED, "missing_file")
        return
    outcome, output = run_child(path, heartbeat=lambda: owned(rev).update(heartbeat_at=timezone.now()))
    if outcome == "crashed":
        give_up(rev, "crashed")
        return
    if outcome == "limit_output":
        finish(rev, X.UNSUPPORTED, "limit_output")
        return
    if outcome != "ok":
        finish(rev, X.FAILED, outcome)  # timeout, memory_limit: not retried
        return
    try:
        kind, result = parse(output)
    except BadOutput:
        finish(rev, X.FAILED, "bad_output")
        return
    if kind == "pages":
        save_pages(rev, result)
    else:
        finish(rev, kind, result)


def run_next() -> bool:
    """One extraction if one is waiting (called by the worker between IFC jobs). Returns True if one ran."""
    requeue_stale()
    rev = claim()
    if rev is None:
        return False
    rev = DocumentRevision.objects.select_related("blob").get(pk=rev.pk)
    log.info("extracting document revision %s (attempt %s)", rev.pk, rev.attempts)
    try:
        run(rev)
    except Exception:  # noqa: BLE001 - never stop the worker; the attempt is retried or failed
        log.exception("document revision %s: unexpected error", rev.pk)
        give_up(rev, "crashed")
    return True

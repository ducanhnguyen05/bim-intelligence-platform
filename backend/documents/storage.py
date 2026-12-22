"""Stored PDF bytes of operational documents (ADR-007). Separate from the IFC files in every way.

Layout: STORAGE_ROOT/documents/<project id>/<first two hex chars>/<sha256>.pdf, mode 0440, written once (atomic rename,
never over an existing file). Uploads are staged in STORAGE_ROOT/documents/tmp, never in the IFC staging folder, and
neither `gc_files` nor `storage_check` touches anything here (`documents_check` does).

Identical bytes are stored once **per project** (CP3-D5): a project can never learn what another project stores, and
each revision is still charged to its project's quota in full.

Crash states, all safe:
- staged file left behind (upload failed or the process died): an unreferenced file in documents/tmp, removed by
  `documents_check --delete` once older than 24 hours;
- final file written, transaction rolled back: an unreferenced final file, reported and removable the same way;
- a row never exists without its final file: the file is fsynced and renamed into place under the project-digest lock
  before the row that references it is inserted, in the same transaction that holds the lock.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.db import connection

from projects.storage import UploadRejected

PDF_MAGIC = b"%PDF-"
MAGIC_WINDOW = 1024  # the PDF header must appear within the first 1024 bytes
DIGEST_LOCK_NAMESPACE = 0x203  # pg_advisory_xact_lock(int, int): one project's stored document bytes
QUOTA_LOCK_NAMESPACE = 0x204  # a project's document quota
PENDING_LOCK_NAMESPACE = 0x205  # a user's pending document uploads
CHUNK = 1024 * 1024


def root() -> Path:
    return Path(settings.STORAGE_ROOT) / "documents"


def staging_dir() -> Path:
    return root() / "tmp"


def relative_path(project_id, sha256: str) -> str:
    if len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256):
        raise ValueError("invalid sha256")
    return f"documents/{uuid.UUID(str(project_id))}/{sha256[:2]}/{sha256}.pdf"


def blob_path(blob) -> Path:
    """Absolute path of a blob, refusing a folder that leads out of the documents folder. The file itself is not
    resolved: a symlink in its place is refused when it is opened (O_NOFOLLOW) or checked."""
    base = root().resolve()
    path = Path(settings.STORAGE_ROOT).resolve() / relative_path(blob.project_id, blob.sha256)
    if base not in path.parent.resolve().parents:
        raise ValueError("document path escapes the documents folder")
    return path


# --- disk guards (CP3-D5) ---------------------------------------------------------------------------------------------


def free_bytes(path: Path) -> int | None:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def storage_free() -> int | None:
    Path(settings.STORAGE_ROOT).mkdir(parents=True, exist_ok=True)
    return free_bytes(Path(settings.STORAGE_ROOT))


def database_free() -> int | None:
    """Free bytes on the database's filesystem, or None when DOCUMENT_DB_DISK_PATH is not set (cannot check)."""
    path = settings.DOCUMENT_DB_DISK_PATH
    return free_bytes(Path(path)) if path else None


def database_has_room() -> bool:
    """The worker's guard before an extraction. Without a configured path it cannot check (see documents.I001)."""
    free = database_free()
    need = settings.DOCUMENT_MIN_FREE_DB_BYTES + settings.DOCUMENT_EXTRACT_DB_RESERVE_BYTES
    return free is None or free >= need


def check_capacity(size: int) -> None:
    """The upload's guard: storage keeps its minimum after the staged and the final copy; the database keeps room for
    the extraction that follows. Raises UploadRejected (507)."""
    free = storage_free()
    if free is not None and free < settings.DOCUMENT_MIN_FREE_STORAGE_BYTES + 2 * size:
        raise UploadRejected(507, "storage_full", "The server is short of storage space. Ask the administrator.")
    if not database_has_room():
        raise UploadRejected(507, "database_full", "The server is short of database space. Ask the administrator.")


# --- staging and installing -------------------------------------------------------------------------------------------


@dataclass
class Staged:
    path: Path
    sha256: str
    size: int

    def discard(self) -> None:
        self.path.unlink(missing_ok=True)


def stage(chunks, limit: int) -> Staged:
    """Stream an upload into documents/tmp while hashing it. Refuses (and leaves nothing) when it is empty, larger than
    `limit` (counted on the bytes actually received) or does not start like a PDF."""
    staging_dir().mkdir(parents=True, exist_ok=True)
    digest, size, head = hashlib.sha256(), 0, b""
    fd, name = tempfile.mkstemp(dir=staging_dir(), suffix=".upload")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            for chunk in chunks:
                size += len(chunk)
                if size > limit:
                    raise UploadRejected(
                        413, "too_large", f"The file is larger than the {limit // (1024 * 1024)} MB limit."
                    )
                if len(head) < MAGIC_WINDOW:
                    head += chunk[: MAGIC_WINDOW - len(head)]
                    if len(head) >= MAGIC_WINDOW and PDF_MAGIC not in head:
                        raise not_pdf()
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if size == 0:
            raise UploadRejected(400, "empty", "The file is empty.")
        if PDF_MAGIC not in head:
            raise not_pdf()
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return Staged(path=tmp, sha256=digest.hexdigest(), size=size)


def not_pdf() -> UploadRejected:
    return UploadRejected(415, "not_pdf", "This is not a PDF file. Only PDF documents can be uploaded.")


def digest_lock(project_id, sha256: str) -> None:
    """Serializes installing and checking one project's bytes (transaction-scoped)."""
    if not connection.in_atomic_block:
        raise RuntimeError("digest_lock() must be called inside a transaction")
    key = int.from_bytes(hashlib.sha256(f"{project_id}:{sha256}".encode()).digest()[:4], "big", signed=True)
    with connection.cursor() as c:
        c.execute("SELECT pg_advisory_xact_lock(%s, %s)", [DIGEST_LOCK_NAMESPACE, key])


def project_lock(namespace: int, key) -> None:
    with connection.cursor() as c:
        c.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", [namespace, str(key)])


def same_bytes(path: Path, sha256: str, size: int) -> bool:
    """Re-hash an existing stored file: its existence alone is not trusted."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)  # a symlink in a file's place is never trusted
        with os.fdopen(fd, "rb") as f:
            if os.fstat(f.fileno()).st_size != size:
                return False
            h = hashlib.sha256()
            for chunk in iter(lambda: f.read(CHUNK), b""):
                h.update(chunk)
        return h.hexdigest() == sha256
    except OSError:
        return False


def install(project_id, staged: Staged):
    """The project's blob row and its verified bytes. Must run inside the transaction that references the blob.

    Takes the project-digest lock. An existing final file is re-hashed; if it is missing or differs (lost or damaged),
    it is not overwritten in place: the staged copy is renamed over it only after the damaged file was moved aside,
    and the event is logged by the caller's check command, never hidden.
    """
    from .models import DocumentBlob

    digest_lock(project_id, staged.sha256)
    blob, _ = DocumentBlob.objects.get_or_create(
        project_id=project_id, sha256=staged.sha256, defaults={"size_bytes": staged.size}
    )
    final = blob_path(blob)
    if not same_bytes(final, staged.sha256, staged.size):
        final.parent.mkdir(parents=True, exist_ok=True)
        if final.exists() or final.is_symlink():
            final.rename(final.with_name(f"{final.name}.damaged-{uuid.uuid4().hex[:8]}"))
        os.chmod(staged.path, 0o440)
        os.link(staged.path, final)  # fails instead of replacing anything that appeared meanwhile
        staged.discard()
        _fsync_dir(final.parent)
    return blob


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def open_verified(blob):
    """Open a blob for reading, refusing symlinks and files whose size does not match (fail closed)."""
    path = blob_path(blob)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    f = os.fdopen(fd, "rb")
    if os.fstat(f.fileno()).st_size != blob.size_bytes:
        f.close()
        raise FileNotFoundError("stored document does not match its record")
    return f

"""Uploaded IFC files: validation and content-addressed storage.

Layout: STORAGE_ROOT/ifc/<first two hex chars>/<sha256>.ifc, written once (atomic rename), mode 0440.
The user's file name never becomes part of a filesystem path. Files are only read back through the
authorized API, never served directly.

Header checks mirror the viewer (apps/viewer/src/ifc/header.ts), so a file the viewer rejects is also
rejected here, with the same kind of message.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.db import connection, transaction

from bim.ifc_extract import READABLE_DECLARED_SCHEMAS, SUPPORTED_TEXT

from .models import StoredFile

HEADER_PROBE_BYTES = 64 * 1024
DIGEST_LOCK_NAMESPACE = 0x1FC  # first key of pg_advisory_xact_lock(int, int): "stored file" locks
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
FILE_SCHEMA_RE = re.compile(rb"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", re.IGNORECASE)


class UploadRejected(Exception):
    """The upload is not acceptable. `status` is the HTTP status the API returns."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


@dataclass(frozen=True)
class HeaderInfo:
    schema: str


def inspect_header(head: bytes) -> HeaderInfo:
    """Validate the first bytes of an upload. Raises UploadRejected (415) for anything but readable IFC STEP."""
    if head[:4] == b"PK\x03\x04":
        raise UploadRejected(
            415, "zip", "This is a zip archive (for example .ifczip). Unzip it and upload the .ifc file inside."
        )
    if not head[:256].decode("latin1").lstrip().upper().startswith("ISO-10303-21"):
        raise UploadRejected(415, "not_ifc", "This is not an IFC file (expected an ISO-10303-21 STEP text file).")
    m = FILE_SCHEMA_RE.search(head[:HEADER_PROBE_BYTES])
    if not m:
        raise UploadRejected(415, "no_schema", "The IFC header does not declare a FILE_SCHEMA.")
    schema = m.group(1).decode("latin1").upper()
    if schema not in READABLE_DECLARED_SCHEMAS:
        raise UploadRejected(415, "unsupported_schema", f"Schema {schema} is not supported. {SUPPORTED_TEXT}")
    return HeaderInfo(schema=schema)


def storage_root() -> Path:
    return Path(settings.STORAGE_ROOT)


def relative_path_for(sha256: str) -> str:
    if not SHA256_RE.match(sha256):
        raise ValueError("invalid sha256")
    return f"ifc/{sha256[:2]}/{sha256}.ifc"


def absolute_path(stored: StoredFile) -> Path:
    """Resolve a stored file's path, refusing anything that would leave STORAGE_ROOT."""
    root = storage_root().resolve()
    path = (root / relative_path_for(stored.sha256)).resolve()
    if root not in path.parents:
        raise ValueError("stored file path escapes STORAGE_ROOT")
    return path


@dataclass
class Staged:
    """A validated upload in STORAGE_ROOT/tmp, not yet installed or referenced by the database."""

    path: Path
    sha256: str
    size: int
    header: HeaderInfo

    def discard(self) -> None:
        self.path.unlink(missing_ok=True)


def stage_upload(chunks, max_bytes: int | None = None) -> Staged:
    """Stream an upload to a staging file while hashing and validating it. Touches no database rows.

    `chunks` is an iterable of bytes. Raises UploadRejected (and leaves nothing behind) for oversized, empty
    or non-IFC input. The caller must install() or discard() the result.
    """
    limit = settings.MAX_UPLOAD_BYTES if max_bytes is None else max_bytes
    tmp_dir = storage_root() / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    digest, size, head = hashlib.sha256(), 0, b""
    fd, tmp_name = tempfile.mkstemp(dir=tmp_dir, suffix=".upload")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out:
            for chunk in chunks:
                size += len(chunk)
                if size > limit:
                    raise UploadRejected(
                        413, "too_large", f"The file is larger than the {limit // (1024 * 1024)} MB upload limit."
                    )
                if len(head) < HEADER_PROBE_BYTES:
                    head += chunk[: HEADER_PROBE_BYTES - len(head)]
                    if len(head) >= 4:
                        inspect_header_prefix(head)
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())  # the bytes are on disk before the file can be installed and referenced
        if size == 0:
            raise UploadRejected(400, "empty", "The file is empty.")
        info = inspect_header(head)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return Staged(path=tmp, sha256=digest.hexdigest(), size=size, header=info)


def digest_lock(sha256: str) -> None:
    """Serialize everything that installs, references or deletes one stored file (transaction-scoped).

    Uploads hold this lock from installing the file until the version that references it is committed;
    garbage collection holds it while it re-checks references and deletes. So a file can never be deleted
    between an upload's existence check and its version's commit.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("digest_lock() must be called inside a transaction")
    key = int.from_bytes(bytes.fromhex(sha256[:8]), "big", signed=True)  # a collision only serializes two files
    with connection.cursor() as c:
        c.execute("SELECT pg_advisory_xact_lock(%s, %s)", [DIGEST_LOCK_NAMESPACE, key])


def install(staged: Staged) -> StoredFile:
    """Make sure the stored file row and its bytes exist. Must run inside the transaction that references it.

    Takes the digest lock. If the bytes are missing (garbage-collected meanwhile, or lost), they are restored
    from the staged copy, so an accepted upload always has its file.
    """
    digest_lock(staged.sha256)
    obj, _ = StoredFile.objects.get_or_create(
        sha256=staged.sha256, defaults={"size_bytes": staged.size, "path": relative_path_for(staged.sha256)}
    )
    final = absolute_path(obj)
    if not final.exists() or final.stat().st_size != staged.size:
        final.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(staged.path, 0o440)
        os.replace(staged.path, final)  # atomic within the same filesystem
    return obj


def store_upload(chunks, max_bytes: int | None = None) -> tuple[StoredFile, HeaderInfo]:
    """Stage and install a file in one transaction (no version). Returns the StoredFile and header info."""
    staged = stage_upload(chunks, max_bytes)
    try:
        with transaction.atomic():
            return install(staged), staged.header
    finally:
        staged.discard()


def remove_blob(path: Path) -> None:
    path.unlink(missing_ok=True)


def delete_unreferenced(sha256: str) -> bool:
    """Delete a stored file (row and bytes) if no version references it. Returns True if deleted.

    Runs in its own transaction under the digest lock. The bytes are removed before commit, while the lock
    is held; if the transaction then fails, the row stays and `storage_check` reports the missing bytes
    (the next upload of the same file restores them).
    """
    with transaction.atomic():
        digest_lock(sha256)
        stored = StoredFile.objects.select_for_update().filter(pk=sha256).first()
        if stored is None or stored.versions.exists():
            return False
        path = absolute_path(stored)
        stored.delete()
        remove_blob(path)
    return True


def inspect_header_prefix(head: bytes) -> None:
    """Reject obviously wrong files (zip, binary) as soon as the first bytes arrive."""
    if head[:4] == b"PK\x03\x04" or (
        len(head) >= 256 and not head[:256].decode("latin1").lstrip().upper().startswith("ISO-10303-21")
    ):
        inspect_header(head)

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
from django.db import IntegrityError, transaction

from bim.ifc_extract import READABLE_DECLARED_SCHEMAS, SUPPORTED_TEXT

from .models import StoredFile

HEADER_PROBE_BYTES = 64 * 1024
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


def store_upload(chunks, max_bytes: int | None = None) -> tuple[StoredFile, HeaderInfo]:
    """Stream an upload into storage. `chunks` is an iterable of bytes (e.g. UploadedFile.chunks()).

    Returns the StoredFile (existing one if the same bytes were stored before) and the header info.
    Nothing is left behind when the upload is rejected.
    """
    limit = settings.MAX_UPLOAD_BYTES if max_bytes is None else max_bytes
    root = storage_root()
    tmp_dir = root / "tmp"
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
        if size == 0:
            raise UploadRejected(400, "empty", "The file is empty.")
        info = inspect_header(head)
        sha = digest.hexdigest()
        final = root / relative_path_for(sha)
        final.parent.mkdir(parents=True, exist_ok=True)
        if final.exists():
            tmp.unlink()
        else:
            os.chmod(tmp, 0o440)
            os.replace(tmp, final)  # atomic within the same filesystem
        return _stored_file_row(sha, size), info
    finally:
        if tmp.exists():
            tmp.unlink()


def inspect_header_prefix(head: bytes) -> None:
    """Reject obviously wrong files (zip, binary) as soon as the first bytes arrive."""
    if head[:4] == b"PK\x03\x04" or (
        len(head) >= 256 and not head[:256].decode("latin1").lstrip().upper().startswith("ISO-10303-21")
    ):
        inspect_header(head)


def _stored_file_row(sha: str, size: int) -> StoredFile:
    try:
        with transaction.atomic():
            obj, _ = StoredFile.objects.get_or_create(
                sha256=sha, defaults={"size_bytes": size, "path": relative_path_for(sha)}
            )
    except IntegrityError:  # a concurrent upload of the same bytes won the race
        obj = StoredFile.objects.get(sha256=sha)
    return obj

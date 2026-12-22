"""CP3.1: `documents_check` (dry run by default, deletes only old unreferenced files under the upload locks), and the
IFC storage commands never touching document storage."""

from __future__ import annotations

import contextlib
import os
import time

import pytest
from django.core.management import call_command

from documents import storage
from documents import synthetic as pdfs

from .document_helpers import latest, new_document


def check(*args) -> tuple[int, str]:
    from io import StringIO

    out = StringIO()
    try:
        call_command("documents_check", *args, stdout=out)
        status = 0
    except SystemExit as e:
        status = e.code
    return status, out.getvalue()


def age(path, hours=48):
    t = time.time() - hours * 3600
    os.utime(path, (t, t), follow_symlinks=False)


def test_a_consistent_store_passes(dv):
    new_document(dv)
    assert check("--verify") == (0, "document storage is consistent\n")


def test_orphans_and_staging_files_are_reported_and_deleted_only_when_old_and_asked(dv):
    doc = new_document(dv)
    kept = storage.blob_path(latest(doc).blob)
    orphan = kept.parent.parent / "ab" / ("ab" + "0" * 62 + ".pdf")
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"%PDF-1.7 orphan")
    stale = storage.staging_dir() / "x.upload"
    stale.write_bytes(b"partial")
    status, out = check()
    assert status == 1 and "orphan" in out and "stale" in out
    assert orphan.exists() and stale.exists()  # a dry run by default
    status, out = check("--delete")
    assert orphan.exists() and stale.exists()  # too new
    age(orphan)
    age(stale)
    status, out = check("--delete")
    assert status == 0, out
    assert not orphan.exists() and not stale.exists()
    assert kept.exists()


def test_missing_damaged_and_unknown_files_are_reported_never_deleted(dv):
    doc = new_document(dv)
    path = storage.blob_path(latest(doc).blob)
    os.chmod(path, 0o640)
    path.write_bytes(b"%PDF-1.7 same size? no")
    status, out = check("--verify")
    assert status == 1 and "missing" in out
    path.unlink()
    path.symlink_to(dv.tmp)
    age(path)
    status, out = check("--delete")
    assert status == 1 and "missing" in out and "unknown" in out
    assert path.is_symlink()
    damaged = path.with_name(path.name + ".damaged-0123abcd")
    damaged.write_bytes(b"x")
    age(damaged)
    status, out = check("--delete")
    assert "damaged" in out and damaged.exists()


def test_min_age_cannot_be_below_one_hour(dv):
    from django.core.management.base import CommandError

    with pytest.raises(CommandError):
        call_command("documents_check", "--delete", "--min-age-hours", "0")


def test_ifc_storage_commands_leave_document_storage_alone(dv):
    doc = new_document(dv)
    path = storage.blob_path(latest(doc).blob)
    stale = storage.staging_dir() / "y.upload"
    stale.write_bytes(b"partial")
    age(stale)
    call_command("gc_files")
    with contextlib.suppress(SystemExit):
        call_command("storage_check", "--delete-orphans")
    assert path.read_bytes() == pdfs.manual() and stale.exists()


def test_a_symlink_in_place_of_a_stored_file_is_never_served(dv):
    from .document_helpers import extract_all, link, publish

    doc = new_document(dv)
    extract_all()
    link(dv, doc, {"kind": "asset", "id": str(dv.asset.pk)})
    publish(dv, latest(doc), applies=True)
    path = storage.blob_path(latest(doc).blob)
    secret = dv.tmp / "secret.pdf"
    secret.write_bytes(pdfs.manual())  # same size, so only O_NOFOLLOW stops it
    os.chmod(path, 0o640)
    path.unlink()
    path.symlink_to(secret)
    r = dv.get("fiona", f"/api/document-revisions/{latest(doc).pk}/file")
    assert (r.status_code, r.json()["code"]) == (503, "file_unavailable")

"""Check the stored document PDFs against their database rows; optionally remove files nothing refers to.

Read-only unless --delete is given (the default is a dry run). It never touches a file that a row refers to, and it
never touches IFC storage (`storage_check` and `gc_files` never touch document storage either).

Reported:
- missing:  a blob row whose file is gone, a symlink, or the wrong size (with --verify: the wrong SHA-256). The
            revisions that need it are listed; uploading the same PDF again to that project restores it.
- orphan:   a file under documents/<project>/ with no row (a crash between installing a file and committing).
- damaged:  a file moved aside as *.damaged-* because it did not match its row when the same PDF was uploaded again.
            Kept for inspection; never deleted by this command.
- stale:    upload staging files in documents/tmp.
- unknown:  anything else under documents/.
- stuck:    extractions running without a heartbeat (the worker requeues or fails them itself).

--delete removes orphans and stale staging files, only when older than --min-age-hours (default 24, at least 1),
each orphan re-checked under the project-digest lock that uploads take, in its own transaction.
Exits with status 1 while anything inconsistent remains, so it can run from cron or monitoring.
"""

from __future__ import annotations

import re
import time
import uuid
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from documents import extraction, storage
from documents.models import DocumentBlob, DocumentRevision

FINAL = re.compile(r"^[0-9a-f]{64}\.pdf$")
DAMAGED = re.compile(r"^[0-9a-f]{64}\.pdf\.damaged-[0-9a-f]{8}$")


class Command(BaseCommand):
    help = "Check stored document PDFs against the database; with --delete, remove old unreferenced files."

    def add_arguments(self, parser):
        parser.add_argument("--delete", action="store_true", help="Delete old orphaned and staging files.")
        parser.add_argument("--min-age-hours", type=float, default=24.0)
        parser.add_argument("--verify", action="store_true", help="Re-hash every stored file (reads all bytes).")

    def handle(self, *args, delete, min_age_hours, verify, **options):
        if min_age_hours < 1:
            raise CommandError("--min-age-hours must be at least 1.")
        root = storage.root().parent  # STORAGE_ROOT: paths are reported as documents/...
        cutoff = time.time() - min_age_hours * 3600
        self.problems = 0
        self.check_rows(verify)
        known = {(str(p), s) for p, s in DocumentBlob.objects.values_list("project_id", "sha256")}
        base = storage.root()
        for project_dir in sorted(base.iterdir()) if base.exists() else []:
            if project_dir.name == "tmp":
                continue
            if not self.is_uuid(project_dir.name) or not project_dir.is_dir() or project_dir.is_symlink():
                self.report("unknown", project_dir.relative_to(root))
                continue
            for path in sorted(project_dir.glob("*/*")):
                rel = path.relative_to(root)
                if path.is_symlink() or not path.is_file():
                    self.report("unknown", rel)
                elif DAMAGED.match(path.name):
                    self.report("damaged", f"{rel} (kept for inspection)")
                elif not FINAL.match(path.name) or path.parent.name != path.name[:2]:
                    self.report("unknown", rel)
                elif (project_dir.name, path.name[:64]) not in known:
                    if delete and path.stat().st_mtime < cutoff and self.delete_orphan(project_dir.name, path):
                        self.stdout.write(f"deleted  orphan {rel}")
                    else:
                        self.report("orphan", rel)
        tmp = storage.staging_dir()
        for path in sorted(tmp.iterdir()) if tmp.exists() else []:
            if path.is_symlink() or not path.is_file():
                self.report("unknown", path.relative_to(root))
            elif delete and path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
                self.stdout.write(f"deleted  staging file {path.name}")
            else:
                self.report("stale", f"documents/tmp/{path.name}")
        stuck = DocumentRevision.objects.filter(
            extraction_state=DocumentRevision.Extraction.RUNNING,
            heartbeat_at__lt=timezone.now() - extraction.STALE_AFTER - timedelta(minutes=5),
        )
        for rev in stuck.values_list("pk", flat=True):
            self.report("stuck", f"revision {rev} (is the ingest worker running?)")
        if self.problems:
            self.stdout.write(f"{self.problems} problem(s)")
            raise SystemExit(1)
        self.stdout.write("document storage is consistent")

    def report(self, kind: str, what) -> None:
        self.stdout.write(f"{kind:<8} {what}")
        self.problems += 1

    @staticmethod
    def is_uuid(name: str) -> bool:
        try:
            return str(uuid.UUID(name)) == name
        except ValueError:
            return False

    def check_rows(self, verify: bool) -> None:
        for blob in DocumentBlob.objects.order_by("project_id", "sha256").iterator():
            path = storage.blob_path(blob)
            ok = not path.is_symlink() and path.is_file() and path.stat().st_size == blob.size_bytes
            if ok and verify:
                ok = storage.same_bytes(path, blob.sha256, blob.size_bytes)
            if not ok:
                revs = list(DocumentRevision.objects.filter(blob=blob).values_list("pk", flat=True))
                self.report("missing", f"{path.relative_to(storage.root().resolve().parent)} ({len(revs)} revision(s): "
                            f"{', '.join(map(str, revs))})")  # fmt: skip

    @staticmethod
    def delete_orphan(project_id: str, path) -> bool:
        """Re-checked under the project-digest lock: an upload that is installing the same bytes wins."""
        sha = path.name[:64]
        with transaction.atomic():
            storage.digest_lock(project_id, sha)
            if DocumentBlob.objects.filter(project_id=project_id, sha256=sha).exists():
                return False
            path.unlink(missing_ok=True)
        return True

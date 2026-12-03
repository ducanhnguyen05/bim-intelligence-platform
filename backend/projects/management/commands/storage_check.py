"""Compare stored file rows with the files in STORAGE_ROOT and report (optionally clean up) inconsistencies.

- missing: a StoredFile row whose bytes are gone (e.g. a crash during garbage collection, or files lost from
  the disk). Listed with the versions that need them; uploading the same file again restores the bytes.
- orphans: files under ifc/ with no row (e.g. a crash between installing a file and committing its version).
  Removed with --delete-orphans, re-checked under the file's digest lock.
- stale staging files in tmp/ older than --tmp-age-hours. Removed with --delete-orphans.

Exits with status 1 when anything inconsistent remains, so it can run from cron or monitoring.
"""

import time

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from projects.models import ModelVersion, StoredFile
from projects.storage import SHA256_RE, absolute_path, digest_lock, remove_blob, storage_root


class Command(BaseCommand):
    help = "Check that stored IFC files and their database rows agree; optionally delete orphaned files."

    def add_arguments(self, parser):
        parser.add_argument("--delete-orphans", action="store_true", help="Delete orphaned and stale temp files.")
        parser.add_argument("--tmp-age-hours", type=float, default=24.0)

    def handle(self, *args, delete_orphans, tmp_age_hours, **options):
        root = storage_root()
        problems = 0

        for stored in StoredFile.objects.all().iterator():
            if not absolute_path(stored).exists():
                versions = list(ModelVersion.objects.filter(file=stored).values_list("pk", flat=True))
                self.stdout.write(f"missing  {stored.sha256} ({len(versions)} version(s) need it: {versions})")
                problems += 1

        known = set(StoredFile.objects.values_list("sha256", flat=True))
        for path in sorted((root / "ifc").glob("*/*")) if (root / "ifc").exists() else []:
            sha = path.stem
            if not SHA256_RE.match(sha) or path.suffix != ".ifc":
                self.stdout.write(f"unknown  {path.relative_to(root)} (not a stored file name; left alone)")
                problems += 1
            elif sha not in known:
                if delete_orphans and self.delete_orphan(sha, path):
                    self.stdout.write(f"deleted  orphan {sha}")
                else:
                    self.stdout.write(f"orphan   {sha} (file without a database row)")
                    problems += 1

        cutoff = time.time() - tmp_age_hours * 3600
        for path in sorted((root / "tmp").glob("*")) if (root / "tmp").exists() else []:
            if path.stat().st_mtime < cutoff:
                if delete_orphans:
                    path.unlink(missing_ok=True)
                    self.stdout.write(f"deleted  stale temp file {path.name}")
                else:
                    self.stdout.write(f"stale    tmp/{path.name}")
                    problems += 1

        self.stdout.write(f"{problems} problem(s)")
        if problems:
            raise CommandError("storage is inconsistent", returncode=1)

    @staticmethod
    def delete_orphan(sha: str, path) -> bool:
        with transaction.atomic():
            digest_lock(sha)
            if StoredFile.objects.filter(pk=sha).exists():  # an upload installed it meanwhile: no orphan
                return False
            remove_blob(path)
        return True

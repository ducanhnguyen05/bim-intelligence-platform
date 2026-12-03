from django.core.management.base import BaseCommand
from django.db import transaction

from projects.models import ModelVersion, StoredFile
from projects.storage import absolute_path


class Command(BaseCommand):
    help = "Delete stored IFC files that no model version references any more (e.g. after deleting a project)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, dry_run, **options):
        removed = freed = 0
        for stored in StoredFile.objects.filter(versions__isnull=True):
            path = absolute_path(stored)
            if dry_run:
                self.stdout.write(f"would delete {stored.sha256} ({stored.size_bytes} bytes)")
                continue
            with transaction.atomic():
                locked = StoredFile.objects.select_for_update().filter(pk=stored.pk).first()
                if locked is None or ModelVersion.objects.filter(file=locked).exists():  # referenced again meanwhile
                    continue
                locked.delete()
                if path.exists():
                    path.unlink()
            removed += 1
            freed += stored.size_bytes
        self.stdout.write(f"deleted {removed} file(s), {freed} bytes")

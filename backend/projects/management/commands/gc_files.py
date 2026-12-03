from django.core.management.base import BaseCommand

from projects.models import StoredFile
from projects.storage import delete_unreferenced


class Command(BaseCommand):
    help = "Delete stored IFC files that no model version references any more (e.g. after deleting a project)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, dry_run, **options):
        removed = freed = 0
        for sha, size in StoredFile.objects.filter(versions__isnull=True).values_list("sha256", "size_bytes"):
            if dry_run:
                self.stdout.write(f"would delete {sha} ({size} bytes)")
                continue
            # Re-checked under the file's digest lock: an upload that is about to reference it wins.
            if delete_unreferenced(sha):
                removed += 1
                freed += size
        self.stdout.write(f"deleted {removed} file(s), {freed} bytes")

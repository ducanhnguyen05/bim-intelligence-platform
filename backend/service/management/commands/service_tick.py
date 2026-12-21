"""Run the maintenance scheduler once, as the worker does (service/scheduler.py)."""

import json
import os
from datetime import date

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from service import scheduler


def isolated_database() -> bool:
    """Only test databases may pretend another day: pytest's own, the end-to-end one, or BIM_ENV=test."""
    name = settings.DATABASES["default"]["NAME"] or ""
    return os.environ.get("BIM_ENV") == "test" or name.startswith("test_") or name.endswith("_e2e")


class Command(BaseCommand):
    help = "Create the work orders that enabled maintenance plans are due for, once. Same function as the worker."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report what would happen, then roll back.")
        parser.add_argument("--date", help="Act as if today were this date (YYYY-MM-DD). Isolated test databases only.")
        parser.add_argument("--json", action="store_true", help="Print the result as JSON.")

    def handle(self, *args, dry_run, date: str | None, json: bool, **options):
        day = None
        if date is not None:
            if not isolated_database():
                raise CommandError("--date is refused here: it is only for isolated test databases.")
            try:
                day = _parse(date)
            except ValueError:
                raise CommandError("--date must be YYYY-MM-DD.") from None
        result = scheduler.tick(day, source="command", dry_run=dry_run)
        if json:
            self.stdout.write(_json.dumps(result, indent=2))
        else:
            self.stdout.write(
                f"reference date {result['reference_date']}{' (dry run, rolled back)' if dry_run else ''}\n"
                f"plans evaluated: {result['evaluated']}\n"
                f"orders created: {result['orders_created']}\n"
                f"occurrences skipped: {result['skipped_occurrences']}\n"
                f"failures: {len(result['failures'])}"
            )
            for f in result["failures"]:
                self.stdout.write(f"  plan {f['plan']}: {f['error']}")
        if result["failures"]:
            raise CommandError(f"{len(result['failures'])} plan(s) failed; the others were handled.")


_json = json
_parse = date.fromisoformat

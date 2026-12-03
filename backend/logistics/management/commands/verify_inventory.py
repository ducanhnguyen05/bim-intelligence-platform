"""Recompute every inventory counter from the ledger and report differences (exit status 1 if any)."""

import uuid

from django.core.management.base import BaseCommand, CommandError

from logistics.integrity import totals, verify


class Command(BaseCommand):
    help = "Check that stock balances, requirement and delivery-line quantities equal the inventory ledger."

    def add_arguments(self, parser):
        parser.add_argument("--project", type=uuid.UUID, help="Only this project (id).")

    def handle(self, *args, project=None, **options):
        problems = verify(project)
        checked = totals(project)
        if problems:
            for line in problems:
                self.stderr.write(line)
            raise CommandError(f"{len(problems)} inventory difference(s) found.")
        self.stdout.write(
            self.style.SUCCESS(
                f"Inventory consistent: {checked['materials']} materials, {checked['ledger_rows']} ledger rows."
            )
        )

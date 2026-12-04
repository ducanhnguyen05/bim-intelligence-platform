"""Delete assistant run metadata older than AI_RUN_RETENTION_DAYS, and apply the proposal retention (ADR-005)."""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from assistant import proposals
from assistant.models import AiRun


class Command(BaseCommand):
    help = "Delete ai_run records older than AI_RUN_RETENTION_DAYS."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=None, help="override AI_RUN_RETENTION_DAYS")

    def handle(self, *args, days, **opts):
        days = settings.AI_RUN_RETENTION_DAYS if days is None else days
        cutoff = timezone.now() - timedelta(days=max(0, days))
        deleted, _ = AiRun.objects.filter(started_at__lt=cutoff).delete()
        self.stdout.write(f"deleted {deleted} run(s) older than {days} day(s)")
        p = proposals.purge()
        self.stdout.write(f"proposals: {p['expired']} expired, {p['deleted_closed']} rejected/expired and "
                          f"{p['deleted_failed']} failed deleted; confirmed proposals are kept")  # fmt: skip

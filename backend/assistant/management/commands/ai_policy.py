"""Show or set a project's assistant mode (ADR-005). The only way ai_mode changes: there is no API for it.

    manage.py ai_policy --project "Riverside Clinic (demo)"                 # show
    manage.py ai_policy --project <name or id> --mode local                 # synthetic demo projects
    manage.py ai_policy --project <name or id> --mode local --approve-private-local
    manage.py ai_policy --project <name or id> --mode disabled

A private project (any project with uploaded or imported data) needs --approve-private-local: the operator
confirms that processing its data on this server's local model is acceptable. Hosted providers do not exist in
this release, so no mode sends project data off the server.
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from projects.models import Project


def find_project(ref: str) -> Project:
    try:
        return Project.objects.get(pk=uuid.UUID(ref))
    except (ValueError, Project.DoesNotExist):
        pass
    matches = list(Project.objects.filter(name=ref)[:2])
    if len(matches) != 1:
        raise CommandError(f"{'No' if not matches else 'More than one'} project named {ref!r}; use its id.")
    return matches[0]


class Command(BaseCommand):
    help = "Show or set a project's assistant mode (disabled or local)."

    def add_arguments(self, parser):
        parser.add_argument("--project", required=True, help="project id or exact name")
        parser.add_argument("--mode", choices=[m.value for m in Project.AiMode])
        parser.add_argument("--approve-private-local", action="store_true",
                            help="allow local processing of a private project's data")  # fmt: skip

    def handle(self, *args, project, mode, approve_private_local, **opts):
        p = find_project(project)
        if mode is not None:
            if (mode == Project.AiMode.LOCAL and p.data_provenance != Project.Provenance.SYNTHETIC_DEMO
                    and not approve_private_local):  # fmt: skip
                raise CommandError(
                    "This project holds private data. Enabling the local assistant needs --approve-private-local."
                )
            Project.objects.filter(pk=p.pk).update(ai_mode=mode)
            p.refresh_from_db()
        self.stdout.write(
            f"project: {p.name} ({p.pk})\n"
            f"data_provenance: {p.data_provenance}\n"
            f"ai_mode: {p.ai_mode}\n"
            f"server: AI_ENABLED={settings.AI_ENABLED} AI_PROVIDER={settings.AI_PROVIDER}"
        )

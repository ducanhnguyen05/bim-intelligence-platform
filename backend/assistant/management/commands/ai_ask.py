"""Ask the assistant from the command line, as a given user (ADR-005). For operators and the local evaluation:
the same path as the API (membership, policy, tools, validation), without the HTTP layer and its rate limit.

    manage.py ai_ask --project "Riverside Clinic (demo)" --user demo.manager --question "Which tasks are overdue?"
    manage.py ai_ask ... --language fi --conversation-file /tmp/conv.txt   # multi-turn: reads and rewrites the token

Prints the JSON response (or the error code) on stdout.
"""

from __future__ import annotations

import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.http import Http404

from assistant import orchestrator
from assistant.policy import AssistantError

from .ai_policy import find_project


class Command(BaseCommand):
    help = "Ask the assistant one question as a user."

    def add_arguments(self, parser):
        parser.add_argument("--project", required=True)
        parser.add_argument("--user", required=True)
        parser.add_argument("--question", required=True)
        parser.add_argument("--language", default="en", choices=orchestrator.LANGUAGES)
        parser.add_argument("--conversation-file", default=None)

    def handle(self, *args, project, user, question, language, conversation_file, **opts):
        p = find_project(project)
        try:
            u = get_user_model().objects.get(username=user)
        except get_user_model().DoesNotExist:
            raise CommandError(f"No user {user!r}.") from None
        conv_path = Path(conversation_file) if conversation_file else None
        token = conv_path.read_text().strip() if conv_path and conv_path.exists() else None
        req = orchestrator.Ask(u, p.pk, question, language, token or None, None, "cli")
        try:
            out = orchestrator.ask(req)
        except Http404:
            out = {"error": {"code": "not_found", "detail": "Not a member of this project."}}
        except AssistantError as e:
            out = {"error": {"code": e.code, "detail": e.detail, **e.extra}}
        else:
            if conv_path:
                conv_path.write_text(out["conversation"])
        self.stdout.write(json.dumps(out, ensure_ascii=False, indent=2))

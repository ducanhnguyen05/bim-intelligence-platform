"""Dump, per role and with the operation gate closed (read questions) and open (change requests), the fixed part of every request (system message + tool definitions) for the token budget check.

Run from backend/ with the Django settings of the evaluation database (bim_platform_ai, seeded Riverside Clinic):
    .venv/bin/python ../bench/ai/cp3/dump_prompts.py OUT.json
Then count with the model's own tokenizer: count_tokens.py (llm venv, offline).
"""

import json
import os
import sys

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.utils import timezone  # noqa: E402

from assistant import answer, context, tools  # noqa: E402
from assistant.handles import Handles  # noqa: E402
from projects import access  # noqa: E402
from projects.management.commands.seed_demo import PROJECT  # noqa: E402
from projects.models import Project, ProjectMembership  # noqa: E402

project = Project.objects.get(name=PROJECT)
out = {}
for m in ProjectMembership.objects.filter(project=project).select_related("user").order_by("role"):
    if m.role in out:
        continue
    for operations in (False, True):
        ctx = tools.RunContext(m.user, project, access.role_in(m.user, project), Handles(), timezone.localdate(),
                               operations=operations)  # fmt: skip
        names = tools.registry(ctx.role, operations)
        q = "Muuta tehtävän Hang door G-01 prioriteetti korkeaksi." if operations else "Mitkä tehtävät ovat myöhässä?"
        out[f"{m.role}{'+ops' if operations else ''}"] = {
            "tools": tools.specs(ctx, answer.SCHEMA),
            "messages": [context.system_message(ctx, "fi", names), {"role": "user", "content": q}],
        }
json.dump(out, open(sys.argv[1], "w"), ensure_ascii=False)
print({r: len(json.dumps(v, ensure_ascii=False)) for r, v in out.items()})

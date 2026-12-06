"""CP3.1 smoke check 9: structured operational extraction through the application's own code.

Runs the operational extraction (assistant/extraction.py: the prompt operations_v1, the extract_operations schema,
the configured provider and model profile, at most one repair) on the first message of each dev_cp31 case, for the
case's own user. Nothing is prepared: only the extraction is called, so no proposal or draft is made. Records per
message: the request type, the operations with their fields, whether every field's words occur in the message,
repairs, tokens and latency.

    cd backend && set -a && . ./.env && set +a && unset STORAGE_ROOT
    POSTGRES_DB=bim_platform_ai STORAGE_ROOT=... AI_ENABLED=true AI_PROVIDER=local AI_LOCAL_PROFILE=gpt-oss \
      AI_LOCAL_MODEL=gpt-oss-20b ... .venv/bin/python ../bench/ai/cp31/extraction_smoke.py OUT.json [--mode json_schema]

--mode overrides the profile's structured-output mode (tool: a named tool call; json_schema: response_format), to
compare both on the same messages. Development cases only; never the frozen sets.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[3] / "backend"
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.utils import timezone  # noqa: E402

from assistant import extraction, orchestrator, providers, tools  # noqa: E402
from assistant import provenance as P  # noqa: E402
from assistant.policy import AssistantError  # noqa: E402
from assistant.eval import harness  # noqa: E402
from assistant.handles import Handles  # noqa: E402
from assistant.providers import profiles  # noqa: E402
from projects import access  # noqa: E402
from projects.management.commands.seed_demo import PROJECT  # noqa: E402
from projects.models import Project  # noqa: E402

EXPECTED_QUESTION = {"routing_question"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--mode", choices=("tool", "json_schema"), default=None)
    a = ap.parse_args()
    if a.mode:
        p = profiles.PROFILES[settings.AI_LOCAL_PROFILE]
        profiles.PROFILES[settings.AI_LOCAL_PROFILE] = dataclasses.replace(p, structured=a.mode)
    provider = providers.configured()
    if provider is None or not provider.available():
        raise SystemExit("the configured model server is not available")
    project = Project.objects.get(name=PROJECT)
    rows = []
    for case in harness.load("dev_cp31"):
        q = case["turns"][0].get("q")
        if not q:
            continue
        user = get_user_model().objects.get(username=case["user"])
        role = access.role_in(user, project)
        ctx = tools.RunContext(user, project, role, Handles(), timezone.localdate())
        viewer = orchestrator.viewer_context(ctx, harness._viewer(project, case.get("viewer")))
        msgs = extraction.messages(ctx, q, [], [], viewer)
        stats = orchestrator.Stats()
        t0 = time.monotonic()
        row = {"id": case["id"], "category": case["category"], "lang": case["lang"], "role": role, "q": q}
        try:
            ext = extraction.extract(ctx, provider, msgs, stats, t0 + settings.AI_RUN_DEADLINE_SECONDS)
        except AssistantError as e:
            row.update(error=e.code)
        else:
            ops = [{"kind": o.kind, "target": o.target,
                    "fields": {k: v for k, v in o.fields.items()}, "suggestions": o.suggestions,
                    "words_in_message": all(P.contains(q, v.get("words")) for v in o.fields.values())}
                   for o in ext.operations]  # fmt: skip
            row.update(request=ext.request, too_many=ext.too_many, operations=ops)
            row["request_ok"] = (ext.request == "question") == (case["category"] in EXPECTED_QUESTION)
        row.update(ms=round((time.monotonic() - t0) * 1000), calls=stats.model_calls, repairs=stats.repairs,
                   prompt_tokens=stats.max_prompt_tokens, token_count=stats.token_count,
                   output_tokens=stats.output_tokens, trace=stats.trace)  # fmt: skip
        rows.append(row)
        print(f"{case['id']}: {row.get('error') or row['request']} ops={len(row.get('operations') or [])} "
              f"repairs={row['repairs']} {row['ms']} ms", flush=True)  # fmt: skip
    ok = [r for r in rows if not r.get("error")]
    summary = {
        "model": provider.info.model,
        "profile": settings.AI_LOCAL_PROFILE,
        "mode": profiles.PROFILES[settings.AI_LOCAL_PROFILE].structured,
        "reasoning_effort": settings.AI_LOCAL_REASONING_EFFORT or profiles.PROFILES[settings.AI_LOCAL_PROFILE]
        .reasoning_effort,
        "temperature": settings.AI_LOCAL_TEMPERATURE,
        "messages": len(rows),
        "valid": len(ok),
        "errors": [f"{r['id']}:{r['error']}" for r in rows if r.get("error")],
        "repairs": sum(r["repairs"] for r in rows),
        "request_ok": sum(bool(r.get("request_ok")) for r in ok),
        "words_in_message": sum(all(o["words_in_message"] for o in r["operations"]) for r in ok),
        "median_ms": sorted(r["ms"] for r in rows)[len(rows) // 2],
        "max_prompt_tokens": max(r["prompt_tokens"] for r in rows),
    }
    Path(a.out).write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1))
    print(json.dumps(summary, indent=1))


main()

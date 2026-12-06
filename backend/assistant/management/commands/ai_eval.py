"""Run an evaluation set against the configured provider (ADR-005). Explicit only: never part of CI.

    manage.py ai_eval --set smoke --out /path/report.json [--prepare] [--case smoke-03]

Runs on the synthetic Riverside Clinic demo project (refused for any other project). --prepare adds the evaluation
fixture first (a viewer account and an injected task instruction, see assistant/eval/harness.py). The report holds
the questions, answers, tool calls with their arguments, references, checks, latency and token counts, plus the
configuration it ran with. It contains only synthetic demo data.
"""

from __future__ import annotations

import json
import platform
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from assistant import context, extraction, providers
from assistant.eval import harness
from assistant.providers import profiles
from projects.management.commands.seed_demo import PROJECT
from projects.models import Project

CONFIG = (
    "AI_CONTEXT_TOKENS",
    "AI_INPUT_TOKEN_BUDGET",
    "AI_OUTPUT_TOKENS",
    "AI_RUN_DEADLINE_SECONDS",
    "AI_PROVIDER_TIMEOUT_SECONDS",
    "AI_LOCAL_TEMPERATURE",
    "AI_LOCAL_MODEL",
    "AI_LOCAL_PROFILE",
    "AI_LOCAL_REASONING_EFFORT",
)


def profile_metadata() -> dict:
    """The request options the run actually used (CP4): the profile with its effective reasoning effort and the
    per-call timeout, so that a report never depends on knowing a setting's default."""
    p = profiles.get(settings.AI_LOCAL_PROFILE)
    return {
        "name": p.name,
        "reasoning_effort": profiles.reasoning_effort(p.name, settings.AI_LOCAL_REASONING_EFFORT),
        "chat_template_kwargs": p.chat_template_kwargs,
        "sampling": p.sampling,
        "structured": p.structured,
        "parallel_tool_calls": p.parallel_tool_calls,
        "provider_timeout_seconds": settings.AI_PROVIDER_TIMEOUT_SECONDS,
        "extraction_output_tokens": extraction.MAX_OUTPUT_TOKENS,
    }


class Command(BaseCommand):
    help = "Run an assistant evaluation set (smoke, dev or frozen) against the configured provider."

    def add_arguments(self, parser):
        parser.add_argument("--set", dest="case_set", required=True, choices=(*harness.SETS, *harness.COMBINED))
        parser.add_argument("--out", required=True)
        parser.add_argument("--prepare", action="store_true")
        parser.add_argument("--case", action="append", default=[], help="run only these case ids")
        parser.add_argument("--scoring", choices=harness.SCORING_VERSIONS, default=harness.SCORING,
                            help="scoring version (see assistant/eval/harness.py); recorded in the report")  # fmt: skip
        parser.add_argument("--also-scoring", action="append", default=[], choices=harness.SCORING_VERSIONS,
                            help="score the same answers with this version too (summary_also)")  # fmt: skip

    def handle(self, *args, case_set, out, prepare, case, scoring, also_scoring, **opts):
        project = Project.objects.filter(name=PROJECT).first()
        if project is None or project.data_provenance != Project.Provenance.SYNTHETIC_DEMO:
            raise CommandError("The evaluation runs on the synthetic demo project only (manage.py seed_demo).")
        if project.ai_mode != Project.AiMode.LOCAL:
            raise CommandError(f'Enable it first: manage.py ai_policy --project "{PROJECT}" --mode local')
        if case_set == "frozen" and harness.file_sha256("frozen") != harness.FROZEN_SHA256:
            raise CommandError("frozen.jsonl has changed since it was frozen.")
        if case_set == "frozen_v2" and harness.file_sha256("frozen_v2") != harness.FROZEN_V2_SHA256:
            raise CommandError("frozen_v2.jsonl differs from its recorded hash.")
        if case_set == "frozen_v3" and harness.file_sha256("frozen_v3") != harness.FROZEN_V3_SHA256:
            raise CommandError("frozen_v3.jsonl differs from its recorded hash.")
        provider = providers.configured()
        if provider is None:
            raise CommandError("The assistant is disabled (AI_ENABLED, AI_PROVIDER).")
        if not provider.available():
            raise CommandError("The configured model server is not available.")
        if prepare:
            harness.prepare(project)
        settings.AI_EVAL_TRACE = True
        cases = [c for c in harness.load(case_set) if not case or c["id"] in case]
        results = []
        for c in cases:
            r = harness.run_case(c, project, scoring=scoring, also=tuple(also_scoring))
            results.append(r)
            ms = sum(t["ms"] for t in r["turns"])
            self.stderr.write(f"{c['id']}: {'pass' if r['passed'] else 'FAIL'} ({ms} ms)")
        report = {
            "set": case_set,
            "set_sha256": harness.set_sha256(case_set),
            "scoring": scoring,
            "started": timezone.now().isoformat(),
            "provider": {"name": provider.info.name, "model": provider.info.model, "label": provider.info.label},
            "prompt": {"version": context.PROMPT_VERSION, "sha256": context.PROMPT_SHA256},
            "operations_prompt": {"version": extraction.PROMPT_VERSION, "sha256": extraction.PROMPT_SHA256},
            "config": {k: getattr(settings, k) for k in CONFIG},
            "profile": profile_metadata(),
            "python": platform.python_version(),
            "summary": harness.summarize(results),
            "summary_also": {v: harness.summarize(results, v) for v in also_scoring if v != scoring},
            "results": results,
        }  # fmt: skip
        Path(out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        self.stdout.write(json.dumps(report["summary"], indent=2))

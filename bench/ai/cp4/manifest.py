"""CP4 reproducibility manifest, written before the first frozen run (brief §4). Run with the backend's Python and the
evaluation environment (bench/ai/cp4/run_eval.sh sets it; POSTGRES_DB names the template database):

    python bench/ai/cp4/manifest.py OUT.json

Records the application commit and its trees, prompt and schema versions and hashes, the dataset and its
composition, the scorer and harness, both model profiles with their effective settings, the serving
configuration, limits, hardware, software, the fixture and reference date, the quotas and the planned run order.
Nothing secret: the key file's path is recorded, never its content.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
BACKEND = REPO / "backend"
LLM = Path("/home/user/persistent/llm")
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection  # noqa: E402

from assistant import answer, context, extraction, orchestrator, tools  # noqa: E402
from assistant.eval import harness  # noqa: E402
from assistant.providers import profiles  # noqa: E402


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sha256_json(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=True).stdout.strip()


def run(*args: str) -> str:
    r = subprocess.run(list(args), capture_output=True, text=True, check=False)
    return r.stdout.strip()


def dist_version(name: str) -> str | None:
    site = next((LLM / "venv/lib").glob("python3*/site-packages"), None)
    hit = next(site.glob(f"{name}-*.dist-info"), None) if site else None
    return hit.name[len(name) + 1 : -len(".dist-info")] if hit else None


def serve_script(name: str) -> dict:
    text = (REPO / "deploy/ai" / name).read_text(encoding="utf-8")
    command = " ".join(line.strip().rstrip("\\") for line in text.splitlines() if not line.startswith("#"))
    flags = re.findall(r"(--[a-z0-9-]+)(?:\s+(?!--)([^\s>&]+))?", command[command.index(" serve ") :])
    return {"script": f"deploy/ai/{name}", "sha256": sha256_file(REPO / "deploy/ai" / name),
            "model": re.search(r" serve (\S+)", command).group(1),
            "revision": re.search(r"^REVISION=(\S+)", text, re.M).group(1),
            "flags": {f: v.strip('"') if v else True for f, v in flags}}  # fmt: skip


def profile_settings(profile: str) -> dict:
    """The effective settings of a fresh start with this profile and no AI_* overrides but the evaluation's."""
    code = ("import django, json; django.setup(); from django.conf import settings; "
            "from assistant.management.commands.ai_eval import CONFIG, profile_metadata; "
            "print(json.dumps({'config': {k: getattr(settings, k) for k in CONFIG}, 'profile': profile_metadata()}))")  # fmt: skip
    env = {k: v for k, v in os.environ.items() if not k.startswith("AI_LOCAL_")}
    model = {"qwen3.5": ("qwen3.5-9b", "Qwen3.5-9B", "0.7"), "gpt-oss": ("gpt-oss-20b", "gpt-oss-20b", "1.0")}[profile]
    env.update({"AI_LOCAL_PROFILE": profile, "AI_LOCAL_MODEL": model[0], "AI_LOCAL_MODEL_LABEL": model[1],
                "AI_LOCAL_TEMPERATURE": model[2]})  # fmt: skip
    r = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env, capture_output=True, text=True, check=True)
    return json.loads(r.stdout)


def composition(case_set: str) -> dict:
    cases = harness.load(case_set)
    turns = [t for c in cases for t in c["turns"]]
    return {"cases": len(cases), "turns": len(turns),
            "multi_turn_cases": sum(1 for c in cases if len(c["turns"]) > 1),
            "languages": dict(Counter(c["lang"] for c in cases)),
            "users": dict(Counter(c["user"] for c in cases)),
            "categories": dict(Counter(c["category"] for c in cases)),
            "cases_with_setup": sum(1 for c in cases if c.get("setup")),
            "cases_with_viewer_selection": sum(1 for c in cases if c.get("viewer")),
            "draft_action_turns": sum(1 for t in turns if "action" in t),
            "turns_with_proposal_expectations": sum(1 for t in turns if {"proposals", "proposals_count"} & set(t.get("expect") or {})),
            "expectation_keys": dict(Counter(k for t in turns for k in (t.get("expect") or {})))}  # fmt: skip


def main(out: str) -> None:
    status = git("status", "--porcelain")
    gpu = run("nvidia-smi", "--query-gpu=name,driver_version,memory.total,compute_cap", "--format=csv,noheader")
    with connection.cursor() as cur:
        cur.execute("SHOW server_version")
        pg = cur.fetchone()[0]
    manifest = {
        "written": run("date", "-u", "+%Y-%m-%dT%H:%M:%SZ"),
        "application": {
            "commit": git("rev-parse", "HEAD"), "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
            "working_tree_clean": status == "", "backend_tree": git("rev-parse", "HEAD:backend"),
            "viewer_tree": git("rev-parse", "HEAD:apps/viewer"), "deploy_ai_tree": git("rev-parse", "HEAD:deploy/ai"),
        },
        "prompts": {
            "read_loop": {"version": context.PROMPT_VERSION, "sha256": context.PROMPT_SHA256},
            "operations": {"version": extraction.PROMPT_VERSION, "sha256": extraction.PROMPT_SHA256},
            "files": {p.name: sha256_file(p) for p in sorted((BACKEND / "assistant/prompts").glob("*"))},
        },
        "schemas": {"final_answer": sha256_json(answer.SCHEMA), "extract_operations": sha256_json(extraction.SCHEMA),
                    "tools_py": sha256_file(BACKEND / "assistant/tools.py")},  # fmt: skip
        "dataset": {
            "set": "frozen_v3", "file": "backend/assistant/eval/cases/frozen_v3.jsonl",
            "sha256": harness.file_sha256("frozen_v3"), "expected_sha256": harness.FROZEN_V3_SHA256,
            "frozen_sha256": harness.file_sha256("frozen"), "frozen_v2_sha256": harness.file_sha256("frozen_v2"),
            "composition": composition("frozen_v3"),
        },
        "development_set": {"set": "dev_v3", "sha256": harness.set_sha256("dev_v3"), "composition": composition("dev_v3")},
        "scorer": {"version": harness.SCORING, "also": ["v3"], "versions": list(harness.SCORING_VERSIONS),
                   "harness_py_sha256": sha256_file(BACKEND / "assistant/eval/harness.py"),
                   "ai_eval_py_sha256": sha256_file(BACKEND / "assistant/management/commands/ai_eval.py"),
                   "oracle_ops_sha256": sha256_file(BACKEND / "assistant/eval/cases/oracle_ops.json"),
                   "llm_judge": None},  # fmt: skip
        "profiles": {p: profile_settings(p) for p in profiles.PROFILES},
        "serving": {"qwen3.5": serve_script("serve-qwen.sh"), "gpt-oss": serve_script("serve-gpt-oss.sh"),
                    "endpoint": settings.AI_LOCAL_BASE_URL, "key_file": settings.AI_LOCAL_API_KEY_FILE,
                    "weights_cache": str(LLM / "hf-cache")},  # fmt: skip
        "limits": {
            "read_loop_model_calls": orchestrator.MAX_MODEL_CALLS, "read_loop_tool_calls": orchestrator.MAX_TOOL_CALLS,
            "repairs": orchestrator.MAX_REPAIRS, "tool_result_bytes": tools.MAX_RESULT_BYTES,
            "extraction_output_tokens": extraction.MAX_OUTPUT_TOKENS, "extraction_attempts": 2,
            "operations_per_message": extraction.MAX_PER_MESSAGE, "operations_read": extraction.MAX_OPERATIONS,
            "context_tokens": settings.AI_CONTEXT_TOKENS, "input_token_budget": settings.AI_INPUT_TOKEN_BUDGET,
            "read_output_tokens": settings.AI_OUTPUT_TOKENS, "run_deadline_seconds": settings.AI_RUN_DEADLINE_SECONDS,
            "max_concurrent_runs": settings.AI_MAX_CONCURRENT_RUNS,
        },
        "quotas": {"AI_USER_DAILY_TOKENS": settings.AI_USER_DAILY_TOKENS,
                   "AI_EVALUATION_ENVIRONMENT": settings.AI_EVALUATION_ENVIRONMENT,
                   "normal_default_AI_USER_DAILY_TOKENS": 500_000,
                   "note": "0 (no daily allowance) only in the evaluation processes, as approved in CP1"},  # fmt: skip
        "hardware": {"gpu": gpu, "cpu_max": Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
                     "memory_max_bytes": Path("/sys/fs/cgroup/memory.max").read_text().strip(),
                     "nproc": os.cpu_count()},  # fmt: skip
        "software": {"vllm": dist_version("vllm"), "torch": dist_version("torch"),
                     "transformers": dist_version("transformers"), "xgrammar": dist_version("xgrammar"),
                     "flashinfer_python": dist_version("flashinfer_python"), "triton": dist_version("triton"),
                     "backend_python": platform.python_version(), "django": django.get_version(),
                     "postgresql": pg, "kernel": platform.release()},  # fmt: skip
        "fixture": {"database": settings.DATABASES["default"]["NAME"], "seed": "manage.py seed_demo (synthetic)",
                    "reference_date": date.today().isoformat(), "time_zone": settings.TIME_ZONE,
                    "relation": "seeded and run on the same day (UTC), as the CI reachability check"},  # fmt: skip
        "run_order": ["qwen3.5 frozen run 1", "qwen3.5 frozen run 2", "gpt-oss frozen run 1", "gpt-oss frozen run 2"],
    }
    Path(out).write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"manifest: commit {manifest['application']['commit'][:7]}, clean {manifest['application']['working_tree_clean']}")


if __name__ == "__main__":
    main(sys.argv[1])

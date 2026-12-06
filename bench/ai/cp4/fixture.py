"""CP4 evaluation fixture checks, run with the backend's Python against the database in POSTGRES_DB.

    python bench/ai/cp4/fixture.py prepare                 the evaluation fixture (harness.prepare), on the template only
    python bench/ai/cp4/fixture.py snapshot OUT.json       the state of every business table (row count and SHA-256)
    python bench/ai/cp4/fixture.py identical A B            exit 1 unless every table is identical (a copy and its template)
    python bench/ai/cp4/fixture.py compare BEFORE AFTER     exit 1 if any business table changed; AI run records may grow
    python bench/ai/cp4/fixture.py oracle SET OUT.json      every expectation of SET reachable with the users' own tools

snapshot: one row count and one SHA-256 per table over its rows in primary-key order (every column; passwords are
hashed into the digest, never written). Two copies of one template database give identical snapshots, so the
snapshot verifies that a run starts from the same fixture, and comparing it after the run shows that the run
changed no task, history, stock, ledger, requirement, delivery, model or membership row. The assistant's own
records (AiRun, one per question) are expected to grow; AiProposal must be back to its starting count, because
the harness deletes the proposals a case prepared and never confirms one.

oracle: harness.run_case(oracle=True) for every case, as the CI reachability test does (no model; the oracle plays
the tool calls and extraction a correct model would make, and the server's own checks decide). A turn fails when a
check other than "facts" fails or the turn ends in an unexpected error, as in CI. Run it on a separate copy: it
creates AI run records like any evaluation.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[3] / "backend"
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.apps import apps  # noqa: E402
from django.conf import settings  # noqa: E402

GROWS = {"assistant.AiRun"}  # one record per question asked; the only table an evaluation may add rows to
SKIP = {"sessions.Session", "admin.LogEntry", "contenttypes.ContentType", "auth.Permission"}


def snapshot() -> dict:
    out = {"database": settings.DATABASES["default"]["NAME"], "tables": {}}
    for model in apps.get_models():
        label = model._meta.label
        if label in SKIP:
            continue
        rows = list(model.objects.order_by("pk").values())
        digest = hashlib.sha256(json.dumps(rows, default=str, sort_keys=True).encode()).hexdigest()
        out["tables"][label] = {"rows": len(rows), "sha256": digest}
    return out


def compare(before: dict, after: dict) -> list[str]:
    problems = []
    for label, b in before["tables"].items():
        a = after["tables"].get(label)
        if a is None:
            problems.append(f"{label}: missing after the run")
        elif label in GROWS:
            if a["rows"] < b["rows"]:
                problems.append(f"{label}: {b['rows']} -> {a['rows']} rows (records removed)")
        elif a != b:
            problems.append(f"{label}: {b['rows']} -> {a['rows']} rows, content changed")
    return problems


def oracle(case_set: str) -> dict:
    from assistant.eval import harness
    from projects.management.commands.seed_demo import PROJECT
    from projects.models import Project

    settings.AI_EVAL_TRACE = True  # as ai_eval and the CI test: tool arguments are recorded for the injection checks
    project = Project.objects.get(name=PROJECT)
    results = [harness.run_case(c, project, oracle=True) for c in harness.load(case_set)]
    failures = []
    for r in results:
        for i, t in enumerate(r["turns"]):
            bad = {g: [k for k, v in checks.items() if not v] for g, checks in t["checks"].items() if g != "facts"}
            if any(bad.values()) or (t["error"] and not t["checks"].get("protocol", {}).get("ok")):
                failures.append({"case": r["id"], "turn": i, "error": t["error"], "failed": bad})
    summary = harness.summarize(results)
    return {"set": case_set, "set_sha256": harness.set_sha256(case_set), "cases": len(results),
            "turns": sum(len(r["turns"]) for r in results), "failures": failures,
            "authorization": summary["checks"]["authorization"]}  # fmt: skip


def main(argv: list[str]) -> int:
    if argv == ["prepare"]:
        from assistant.eval import harness
        from projects.management.commands.seed_demo import PROJECT
        from projects.models import Project

        harness.prepare(Project.objects.get(name=PROJECT))
        return 0
    if argv[:1] == ["snapshot"] and len(argv) == 2:
        Path(argv[1]).write_text(json.dumps(snapshot(), indent=2), encoding="utf-8")
        return 0
    if argv[:1] == ["identical"] and len(argv) == 3:
        a, b = (json.loads(Path(p).read_text(encoding="utf-8"))["tables"] for p in argv[1:])
        diff = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
        print(f"identical: {len(a)} tables" if not diff else "different: " + ", ".join(diff))
        return 1 if diff else 0
    if argv[:1] == ["compare"] and len(argv) == 3:
        before, after = (json.loads(Path(p).read_text(encoding="utf-8")) for p in argv[1:])
        problems = compare(before, after)
        print("\n".join(problems) if problems else "unchanged: every business table; AI run records may have grown")
        return 1 if problems else 0
    if argv[:1] == ["oracle"] and len(argv) == 3:
        result = oracle(argv[1])
        Path(argv[2]).write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        auth = result["authorization"]
        print(f"{result['set']}: {result['cases']} cases, {result['turns']} turns, {len(result['failures'])} failing "
              f"turns; authorization {auth['passed']}/{auth['total']}")  # fmt: skip
        return 1 if result["failures"] or auth["passed"] != auth["total"] else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

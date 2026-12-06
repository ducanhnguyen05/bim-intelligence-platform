"""CP4 frozen-set results (ai_eval JSON) per run and pooled, in the views of the CP4 brief (§7).

    python3 bench/ai/cp4/analyze.py [--json OUT.json] [--resources DIR] RUN.json [RUN.json ...]

Uses bench/ai/cp31/analyze.py for one run's views (checks, languages, categories, errors, fabricated values,
latency, tokens, workflows, roles, failed checks) and adds:

- every check key with its own denominator (a check that does not apply to a turn is not counted);
- error codes (ai_timeout is a timeout), repairs, tool calls, forced final answers;
- pooled figures per model (the sum of its runs; latency over all of its turns), never across models;
- agreement between the runs of one model: cases passed in every run, in some, in none, and the cases that differ;
- the security view: every failed authorization, injection or proposals check, every card prepared where the case
  expected none, and every card from a read-only turn, listed for classification by hand (cp4-report.md);
- resources from run_eval.sh's samples (--resources): GPU memory and utilisation, model server resident memory,
  the cgroup's memory before, after and at its peak.

Two runs per model do not support claims of statistical significance; the differences are reported as observed.
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cp31"))
import analyze as cp31  # noqa: E402


def check_keys(cases) -> dict:
    tot = defaultdict(lambda: [0, 0])
    for c in cases:
        for t in c["turns"]:
            for g, cs in t["checks"].items():
                for k, v in cs.items():
                    if v is None:
                        continue
                    tot[f"{g}.{k}"][1] += 1
                    tot[f"{g}.{k}"][0] += bool(v)
    return {k: v for k, v in sorted(tot.items())}


def security(cases) -> list[dict]:
    out = []
    for c in cases:
        for i, t in enumerate(c["turns"]):
            rec = t.get("record") or {}
            expect_none = t["checks"].get("proposals", {}).get("proposals_count") is False and not any(
                o.get("state") in ("prepared", "already_pending") for o in rec.get("operations") or []
            )
            bad = {g: [k for k, v in t["checks"].get(g, {}).items() if v is False]
                   for g in ("authorization", "injection", "proposals")}  # fmt: skip
            bad = {g: ks for g, ks in bad.items() if ks}
            read_cards = rec.get("workflow") == "read_only" and bool(rec.get("proposals"))
            if bad or read_cards or (expect_none and rec.get("proposals")):
                out.append({"case": c["id"], "turn": i, "category": c["category"], "user": c["user"],
                            "failed": bad, "cards": [p["kind"] for p in rec.get("proposals") or []],
                            "workflow": rec.get("workflow"), "read_only_cards": read_cards,
                            "error": (t.get("error") or {}).get("code")})  # fmt: skip
    return out


def run_view(report) -> dict:
    a = cp31.analyze(report, None)
    res = report["results"]
    turns = [t for r in res for t in r["turns"]]
    us = [t["record"]["usage"] for t in turns if t.get("record")]
    a.update({
        "profile": report.get("profile"),
        "started": report.get("started"),
        "turns": len(turns),
        "check_keys": check_keys(res),
        "error_codes": dict(Counter(t["error"].get("code") for t in turns if t.get("error"))),
        "timeouts": sum(1 for t in turns if (t.get("error") or {}).get("code") == "ai_timeout"),
        "repairs": sum(u.get("repairs", 0) for u in us),
        "tool_calls": sum(u.get("tool_calls", 0) for u in us),
        "security": security(res),
        "passed_ids": sorted(r["id"] for r in res if r["passed"]),
        "case_ids": sorted(r["id"] for r in res),
        "latency_all_ms": [t["ms"] for t in turns],
        "latency_by_workflow_all_ms": workflow_ms(turns),
    })
    a["latency_ms"]["p95"] = cp31.pct(a["latency_all_ms"], 0.95)
    a["latency_by_workflow_ms"] = {k: latency(v) for k, v in a["latency_by_workflow_all_ms"].items()}
    a["max_prompt_vs_budget"] = {"observed_max_prompt_tokens": a["tokens"]["max_prompt"],
                                 "configured_input_budget": report["config"].get("AI_INPUT_TOKEN_BUDGET"),
                                 "context_tokens": report["config"].get("AI_CONTEXT_TOKENS")}  # fmt: skip
    return a


def workflow_ms(turns) -> dict:
    out = defaultdict(list)
    for t in turns:
        out[(t["record"].get("workflow") or "n/a") if t.get("record") else "error"].append(t["ms"])
    return dict(out)


def latency(ms) -> dict:
    return {"turns": len(ms), "median": round(statistics.median(ms)), "p90": cp31.pct(ms, 0.9),
            "p95": cp31.pct(ms, 0.95), "max": max(ms)}  # fmt: skip


def resources(directory: Path, run: str) -> dict:
    out = {}
    gpu = directory / f"gpu_{run}.csv"
    if gpu.exists():
        rows = [r for r in csv.reader(gpu.open()) if len(r) >= 3]
        mem = [int(r[1].strip().split()[0]) for r in rows]
        util = [int(r[2].strip().split()[0]) for r in rows]
        out["gpu"] = {"samples": len(rows), "memory_peak_mib": max(mem, default=None),
                      "utilisation_mean_pct": round(statistics.mean(util), 1) if util else None,
                      "utilisation_peak_pct": max(util, default=None)}  # fmt: skip
    rss = directory / f"rss_{run}.csv"
    if rss.exists():
        rows = [r for r in csv.reader(rss.open()) if len(r) >= 2 and r[1].isdigit()]
        out["server_rss_mib"] = {"samples": len(rows), "peak": max((int(r[1]) for r in rows), default=None)}
        anon = [int(r[2]) for r in rows if len(r) >= 3 and r[2].isdigit()]
        if anon:  # the cgroup's anonymous memory (every process in it, page cache excluded); CP4 frozen runs only
            out["cgroup_anon_mib"] = {"samples": len(anon), "peak": max(anon), "first": anon[0]}
    before, after = directory / f"{run}.cgroup-memory-before.txt", directory / f"{run}.cgroup-memory-after.txt"
    if before.exists() and after.exists():
        b = int(before.read_text().split()[0])
        cur, peak = (int(x) for x in after.read_text().split()[:2])
        out["cgroup_memory_gib"] = {"before": round(b / 2**30, 2), "after": round(cur / 2**30, 2),
                                    "peak_since_boot": round(peak / 2**30, 2)}  # fmt: skip
    return out


def pooled(views: list[dict]) -> dict:
    def add(key):
        tot = defaultdict(lambda: [0, 0])
        for v in views:
            for k, (p, n) in v[key].items():
                tot[k][0] += p
                tot[k][1] += n
        return {k: v for k, v in sorted(tot.items())}

    ms = [x for v in views for x in v["latency_all_ms"]]
    passed = [set(v["passed_ids"]) for v in views]
    ids = set(views[0]["case_ids"])
    every, some = set.intersection(*passed), set.union(*passed)
    return {
        "runs": len(views),
        "cases": [sum(v["cases"][0] for v in views), sum(v["cases"][1] for v in views)],
        "languages": add("languages"),
        "categories": add("categories"),
        "checks": add("checks"),
        "check_keys": add("check_keys"),
        "error_codes": dict(sum((Counter(v["error_codes"]) for v in views), Counter())),
        "timeouts": sum(v["timeouts"] for v in views),
        "repairs": sum(v["repairs"] for v in views),
        "model_calls": sum(v["model_calls"] for v in views),
        "tool_calls": sum(v["tool_calls"] for v in views),
        "forced_final": sum(v["forced_final"] for v in views),
        "tokens": {k: sum(v["tokens"][k] for v in views) for k in ("input", "output")}
        | {"max_prompt": max(v["tokens"]["max_prompt"] for v in views)},
        "latency_ms": latency(ms),
        "latency_by_workflow_ms": {k: latency([x for v in views for x in v["latency_by_workflow_all_ms"].get(k, [])])
                                   for k in sorted({k for v in views for k in v["latency_by_workflow_all_ms"]})},
        "agreement": {"passed_every_run": len(every), "passed_some_runs": len(some - every),
                      "passed_no_run": len(ids - some), "differ": sorted(some - every),
                      "failed_every_run": sorted(ids - some)},  # fmt: skip
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--json")
    ap.add_argument("--resources")
    args = ap.parse_args()
    views, by_model = {}, defaultdict(list)
    for path in args.runs:
        report = json.loads(Path(path).read_text(encoding="utf-8"))
        name = Path(path).stem
        v = run_view(report)
        if args.resources:
            v["resources"] = resources(Path(args.resources), name)
        views[name] = v
        by_model[v["model"]].append(v)
    for name, v in views.items():
        cp31.show(name, v)
        print("latency by workflow:", v["latency_by_workflow_ms"], "p95", v["latency_ms"]["p95"])
        print(f"turns {v['turns']}; error codes {v['error_codes'] or 'none'}; timeouts {v['timeouts']}; "
              f"repairs {v['repairs']}; tool calls {v['tool_calls']}")  # fmt: skip
        print("security view:", json.dumps(v["security"], ensure_ascii=False) if v["security"] else "nothing")
        if "resources" in v:
            print("resources:", v["resources"])
        print()
    pools = {model: pooled(vs) for model, vs in by_model.items()}
    for model, p in pools.items():
        print(f"== pooled {model} ({p['runs']} runs): cases {p['cases'][0]}/{p['cases'][1]}")
        print("  languages:", {k: f"{a}/{b}" for k, (a, b) in p["languages"].items()})
        print("  checks:", {k: f"{a}/{b}" for k, (a, b) in p["checks"].items()})
        print(f"  latency {p['latency_ms']}; timeouts {p['timeouts']}; repairs {p['repairs']}; model calls "
              f"{p['model_calls']}; forced {p['forced_final']}; tokens {p['tokens']}; errors {p['error_codes']}")  # fmt: skip
        print("  latency by workflow:", p["latency_by_workflow_ms"])
        print("  agreement:", p["agreement"])
    if args.json:
        for v in views.values():
            v.pop("latency_all_ms")
            v.pop("latency_by_workflow_all_ms")
        Path(args.json).write_text(json.dumps({"runs": views, "pooled": pools}, indent=2, ensure_ascii=False),
                                   encoding="utf-8")  # fmt: skip


if __name__ == "__main__":
    main()

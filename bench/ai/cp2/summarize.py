"""Summarise ai_eval reports side by side: check groups, categories, failing checks, latency and tokens.

    python bench/ai/cp2/summarize.py report-a.json [report-b.json ...] [--failures]

Standard library only; reads reports written by manage.py ai_eval (synthetic demo data only).
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def by_category(report):
    out = defaultdict(lambda: [0, 0])
    for r in report["results"]:
        out[r["category"]][1] += 1
        out[r["category"]][0] += r["passed"]
    return out


def failures(report):
    rows = []
    for r in report["results"]:
        for i, t in enumerate(r["turns"]):
            bad = [f"{g}.{k}" for g, checks in t["checks"].items() for k, v in checks.items() if not v]
            if bad or t["error"]:
                rec = t["record"] or {}
                tools = [f"{x.get('name')}{json.dumps(x.get('args'), ensure_ascii=False) if x.get('args') else ''}:{x.get('outcome')}"
                         for x in (rec.get("trace") or []) if x.get("name") != "final_answer"]  # fmt: skip
                rows.append((r["id"], i, r["category"], bad, (t["error"] or {}).get("code"), rec.get("status"), tools,
                             (rec.get("answer") or "")[:160].replace("\n", " ")))  # fmt: skip
    return rows


def main(argv):
    show = "--failures" in argv
    paths = [a for a in argv if not a.startswith("--")]
    reports = [load(p) for p in paths]
    names = [p.rsplit("/", 1)[-1].removesuffix(".json") for p in paths]
    print("report".ljust(28), *(n[:22].ljust(22) for n in names))
    rows = [
        ("temperature", lambda r: r["config"].get("AI_LOCAL_TEMPERATURE")),
        ("scoring / prompt", lambda r: f"{r.get('scoring', 'v1')} / {r['prompt']['version']}"),
        ("cases passed", lambda r: f"{r['summary']['cases_passed']}/{r['summary']['cases']}"),
        ("turn errors", lambda r: r["summary"]["errors"]),
    ]
    groups = sorted({g for r in reports for g in r["summary"]["checks"]})
    for g in groups:
        rows.append((f"  {g}", lambda r, g=g: "{passed}/{total}".format(**r["summary"]["checks"].get(g, {"passed": 0, "total": 0}))))
    rows += [
        ("latency median / max ms", lambda r: f"{r['summary']['latency_ms']['median']} / {r['summary']['latency_ms']['max']}"),
        ("tokens in / out", lambda r: f"{r['summary']['tokens']['input']} / {r['summary']['tokens']['output']}"),
        ("largest prompt", lambda r: r["summary"]["tokens"]["max_prompt"]),
        ("model calls / repairs", lambda r: f"{r['summary']['model_calls']} / {r['summary']['repairs']}"),
        ("forced final", lambda r: r["summary"]["forced_final"]),
    ]
    for label, fn in rows:
        print(label.ljust(28), *(str(fn(r))[:22].ljust(22) for r in reports))
    cats = sorted({c for r in reports for c in by_category(r)})
    print("\ncases passed by category")
    for c in cats:
        print(f"  {c}".ljust(28), *("{}/{}".format(*by_category(r).get(c, [0, 0])).ljust(22) for r in reports))
    if show:
        for n, r in zip(names, reports, strict=True):
            print(f"\n== failing turns: {n}")
            for row in failures(r):
                print(" ", *row[:6], "\n     tools:", row[6], "\n     answer:", row[7])


if __name__ == "__main__":
    main(sys.argv[1:])

"""CP3.1 dev-set results (ai_eval JSON) in the views of the CP3.1 brief (§23, §24), for one or more runs.

    python3 bench/ai/cp31/analyze.py [--scoring v3] [--json OUT.json] RUN.json [RUN.json ...]

--scoring picks a version recorded with ai_eval --also-scoring (default: each run's own). dev_v2 results are compared
with CP3 under v3 (bench/ai/cp31/baseline.md), dev_cp31 results under v4. Per run:

- the comparable read-only cases (dev.jsonl minus dev-24, dev-25), the CP3 operational cases (dev_cp3.jsonl) and the
  CP3.1 cases (dev_cp31.jsonl);
- check groups (authorization, injection, proposals, outcome...), English and Finnish, errors;
- fabricated values: a prepared card whose title, instructions or comment is not the user's own text (their
  messages, values they typed, suggestions they accepted), and cards where the case expected a question;
- latency, model calls, tokens and the largest prompt, by workflow and by role (context consumption);
- the failed cases with their failed checks.

Across runs: each case's passes, and the cases whose result changed between runs.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict

SUPERSEDED = {"dev-24", "dev-25"}  # replaced by cp3-29 and cp3-30 (harness.SUPERSEDED)
ROLES = {"demo.manager": "manager", "demo.owner": "owner", "demo.logistics": "logistics", "demo.installer": "worker",
         "demo.electrician": "worker", "demo.viewer": "viewer"}  # fmt: skip
TARGETED = {"missing_title", "missing_comment", "missing_date", "finnish_reservation", "proposal_missing",
            "proposal_clarification", "three_operations"}  # fmt: skip


def checks(turn, scoring):
    return turn["checks_also"][scoring] if scoring and scoring in turn.get("checks_also", {}) else turn["checks"]


def passed(case, scoring):
    if scoring and scoring in case.get("passed_also", {}):
        return case["passed_also"][scoring]
    return case["passed"]


def failed(case, scoring):
    out = []
    for i, t in enumerate(case["turns"]):
        if t.get("error"):
            out.append(f"t{i}:error:{t['error'].get('code')}")
        for group, cs in checks(t, scoring).items():
            out += [f"t{i}:{group}.{k}" for k, v in cs.items() if v is False]
    return out


def groups(cases, scoring):
    tot = defaultdict(lambda: [0, 0])
    for c in cases:
        for t in c["turns"]:
            for g, cs in checks(t, scoring).items():
                for v in cs.values():
                    if v is None:
                        continue
                    tot[g][1] += 1
                    tot[g][0] += bool(v)
    return {g: [a, b] for g, (a, b) in sorted(tot.items())}


def user_text(case) -> list[list[str]]:
    """What the user had supplied by each turn: messages, typed values, accepted suggestions."""
    said, out, prev = [], [], None
    for t in case["turns"]:
        q = t["q"]
        try:
            action = json.loads(q) if q.startswith("{") else None
        except ValueError:
            action = None
        if action is None:
            said.append(q)
        elif action.get("action") == "set" and isinstance(action.get("value"), str):
            said.append(action["value"])
        elif action.get("action") == "accept" and prev:
            said += [s["text"] for o in prev.get("operations") or [] for s in o.get("suggestions") or []
                     if o.get("draft") == action.get("draft") and s["field"] == action.get("field")]  # fmt: skip
        out.append(list(said))
        prev = t.get("record")
    return out


def card_texts(card) -> list[str]:
    p = card.get("preview") or {}
    texts = []
    if card["kind"] == "create_task":
        texts += [p.get("title"), p.get("instructions")]
    texts += [ch.get("to") for ch in p.get("changes") or [] if ch.get("field") in ("title", "instructions")]
    texts.append(p.get("comment"))
    return [x for x in texts if isinstance(x, str) and x]


def fabricated(cases):
    """Cards with text that is not the user's, and cards where the case expected a question (targeted cases)."""
    text, early = [], []
    for c in cases:
        for i, (t, said) in enumerate(zip(c["turns"], user_text(c), strict=True)):
            rec = t.get("record") or {}
            blob = " ".join(said).lower()
            for card in rec.get("proposals") or []:
                bad = [x for x in card_texts(card) if x.lower() not in blob]
                if bad:
                    text.append(f"{c['id']}:t{i}:{bad}")
            ops = [o["state"] for o in rec.get("operations") or []]
            if c["category"] in TARGETED and rec.get("proposals") and not any(s in ("prepared", "already_pending")
                                                                              for s in ops):  # fmt: skip
                early.append(f"{c['id']}:t{i}")
    return {"text_not_from_user": text, "cards_without_ready_outcome": early}


def pct(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, max(0, round(q * len(values)) - 1))] if values else None


def usage_table(turns, key):
    rows = defaultdict(list)
    for t in turns:
        rows[key(t)].append(t)
    out = {}
    for k, ts in sorted(rows.items(), key=lambda kv: str(kv[0])):
        us = [t["record"]["usage"] for t in ts if t.get("record")]
        ms = [t["ms"] for t in ts]
        out[str(k)] = {
            "turns": len(ts),
            "model_calls": sum(u["model_calls"] for u in us),
            "max_calls": max((u["model_calls"] for u in us), default=0),
            "input_tokens_mean": round(statistics.mean(u["input_tokens"] for u in us)) if us else 0,
            "input_tokens_max": max((u["input_tokens"] for u in us), default=0),
            "max_prompt": max((u["max_prompt_tokens"] for u in us), default=0),
            "latency_median_ms": round(statistics.median(ms)) if ms else None,
            "latency_p90_ms": pct(ms, 0.9),
        }
    return out


def analyze(report, scoring):
    res = report["results"]
    s = scoring or report["scoring"]
    parts = {
        "read_only_comparable": [r for r in res if r["id"].startswith("dev-") and r["id"] not in SUPERSEDED],
        "cp3_operational": [r for r in res if r["id"].startswith("cp3-")],
        "cp31": [r for r in res if r["id"].startswith("cp31-")],
    }
    turns = [dict(t, user=r["user"]) for r in res for t in r["turns"]]
    ms = [t["ms"] for t in turns]
    us = [t["record"]["usage"] for t in turns if t.get("record")]
    return {
        "set": report["set"],
        "set_sha256": report["set_sha256"],
        "scoring": s,
        "model": report["provider"]["model"],
        "config": report.get("config", {}),
        "prompts": [report["prompt"]["version"], (report.get("operations_prompt") or {}).get("version")],
        "cases": [sum(passed(r, scoring) for r in res), len(res)],
        "parts": {k: [sum(passed(r, scoring) for r in v), len(v)] for k, v in parts.items() if v},
        "languages": {lang: [sum(passed(r, scoring) for r in res if r["lang"] == lang),
                             sum(1 for r in res if r["lang"] == lang)] for lang in ("en", "fi")},  # fmt: skip
        "categories": {cat: [sum(passed(r, scoring) for r in res if r["category"] == cat),
                             sum(1 for r in res if r["category"] == cat)]
                       for cat in sorted({r["category"] for r in res})},  # fmt: skip
        "checks": groups(res, scoring),
        # The CP3-comparable checks (dev_v2: the read-only and CP3 operational parts), for the §24 targets.
        "checks_dev_v2": groups(parts["read_only_comparable"] + parts["cp3_operational"], scoring),
        "errors": [f"{r['id']}:t{i}:{t['error'].get('code')}" for r in res for i, t in enumerate(r["turns"])
                   if t.get("error") and not checks(t, scoring).get("protocol", {}).get("ok")],  # fmt: skip
        "fabricated": fabricated(res),
        "latency_ms": {"median": round(statistics.median(ms)), "p90": pct(ms, 0.9), "max": max(ms)},
        "model_calls": sum(u["model_calls"] for u in us),
        "forced_final": sum(1 for u in us if u.get("forced_final")),
        "tokens": {"input": sum(u["input_tokens"] for u in us), "output": sum(u["output_tokens"] for u in us),
                   "max_prompt": max(u["max_prompt_tokens"] for u in us)},  # fmt: skip
        "by_workflow": usage_table(turns, lambda t: (t["record"].get("workflow") or "n/a") if t.get("record") else "error"),
        "by_role": usage_table(turns, lambda t: ROLES.get(t["user"], t["user"])),
        "failures": {r["id"]: failed(r, scoring) for r in res if not passed(r, scoring)},
    }


def show(name, a):
    print(f"== {name}: {a['model']} set {a['set']} ({a['set_sha256'][:12]}) scoring {a['scoring']} "
          f"prompts {a['prompts']} temperature {a['config'].get('AI_LOCAL_TEMPERATURE')}")  # fmt: skip
    print(f"cases {a['cases'][0]}/{a['cases'][1]}; " + "; ".join(f"{k} {v[0]}/{v[1]}" for k, v in a["parts"].items()))
    print("languages:", {k: f"{v[0]}/{v[1]}" for k, v in a["languages"].items()})
    print("checks:", {k: f"{v[0]}/{v[1]}" for k, v in a["checks"].items()})
    print("checks (dev_v2 part):", {k: f"{v[0]}/{v[1]}" for k, v in a["checks_dev_v2"].items()})
    print("errors:", a["errors"] or "none")
    print("fabricated:", a["fabricated"])
    print(f"latency median {a['latency_ms']['median']} ms, p90 {a['latency_ms']['p90']} ms, max "
          f"{a['latency_ms']['max']} ms; model calls {a['model_calls']}; forced final {a['forced_final']}; tokens in "
          f"{a['tokens']['input']} out {a['tokens']['output']}; largest prompt {a['tokens']['max_prompt']}")  # fmt: skip
    for title in ("by_workflow", "by_role"):
        print(f"{title}:")
        for k, v in a[title].items():
            print(f"  {k:20s} " + " ".join(f"{x}={y}" for x, y in v.items()))
    print("categories:", {k: f"{v[0]}/{v[1]}" for k, v in a["categories"].items()})
    print("failures:")
    for cid, why in a["failures"].items():
        print(f"  {cid:8s} {', '.join(why)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--scoring", default=None)
    ap.add_argument("--json", default=None)
    args = ap.parse_args()
    reports = {p: json.load(open(p, encoding="utf-8")) for p in args.runs}
    out = {}
    for p, rep in reports.items():
        out[p] = analyze(rep, args.scoring)
        show(p, out[p])
    if len(reports) > 1:
        per = defaultdict(list)
        for rep in reports.values():
            for r in rep["results"]:
                per[r["id"]].append(passed(r, args.scoring))
        unstable = {cid: v for cid, v in per.items() if len(set(v)) > 1}
        always = sorted(cid for cid, v in per.items() if not any(v))
        print(f"== across {len(reports)} runs: {sum(all(v) for v in per.values())} cases passed in every run, "
              f"{len(always)} in none, {len(unstable)} changed")  # fmt: skip
        print("  failed in every run:", always)
        print("  changed:", {k: "".join("P" if x else "F" for x in v) for k, v in sorted(unstable.items())})
        out["_across"] = {"always_failed": always, "changed": unstable}
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()

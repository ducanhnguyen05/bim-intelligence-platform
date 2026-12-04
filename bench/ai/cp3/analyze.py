"""Split a CP3 dev-v2 result (ai_eval JSON) into the brief's §29 views, and compare the comparable read-only cases
with a CP2 run of the same cases.

    python3 bench/ai/cp3/analyze.py CP3_RESULT.json [CP2_RESULT.json]
"""

import json
import statistics
import sys
from collections import Counter, defaultdict

SUPERSEDED = {"dev-24", "dev-25"}  # replaced by cp3-29 and cp3-30 (harness.SUPERSEDED)


def load(p):
    return json.load(open(p))


def failed_checks(case):
    out = []
    for t in case["turns"]:
        if t.get("error"):
            out.append(f"error:{t['error']}")
        for group, checks in t["checks"].items():
            out += [f"{group}.{k}" for k, v in checks.items() if v is False]
    return out


def part(cases, title):
    n, ok = len(cases), sum(c["passed"] for c in cases)
    print(f"{title}: {ok}/{n} cases passed")


def group_totals(cases):
    tot = defaultdict(lambda: [0, 0])
    for c in cases:
        for t in c["turns"]:
            for g, checks in t["checks"].items():
                for v in checks.values():
                    if v is None:
                        continue
                    tot[g][1] += 1
                    tot[g][0] += bool(v)
    return {g: f"{a}/{b}" for g, (a, b) in sorted(tot.items())}


def main():
    cur = load(sys.argv[1])
    res = cur["results"]
    old = [r for r in res if r["id"].startswith("dev-")]
    new = [r for r in res if r["id"].startswith("cp3-")]
    print(f"set {cur['set']} {cur['set_sha256'][:12]} scoring {cur['scoring']}; {len(res)} cases")
    part(old, "comparable CP2 dev cases (dev-24/25 superseded)")
    part(new, "new CP3 cases (dev_cp3)")
    for lang in ("en", "fi"):
        part([r for r in res if r["lang"] == lang], f"  lang {lang}")
    print("check groups, all cases:", group_totals(res))
    print("check groups, new cases:", group_totals(new))
    print("categories:")
    by = defaultdict(list)
    for r in res:
        by[r["category"]].append(r["passed"])
    for cat, v in sorted(by.items()):
        print(f"  {cat:28s} {sum(v)}/{len(v)}")
    turns = [t for r in res for t in r["turns"]]
    ms = sorted(t["ms"] for t in turns)
    usage = [t["record"].get("usage", {}) for t in turns if t.get("record")]
    forced = sum(1 for u in usage if u.get("forced_final"))
    print(f"turns {len(turns)}; latency median {statistics.median(ms):.0f} ms, p90 {ms[int(0.9 * len(ms)) - 1]} ms, "
          f"max {ms[-1]} ms; forced final {forced}/{len(turns)} turns; "
          f"max prompt {max(u.get('max_prompt_tokens', 0) for u in usage)}; "
          f"compacted {sum(1 for u in usage if u.get('results_compacted'))} turns")
    print("failures:")
    for r in res:
        if not r["passed"]:
            print(f"  {r['id']:8s} {r['lang']} {r['user']:18s} {r['category']:24s} {', '.join(failed_checks(r))}")
    if len(sys.argv) > 2:
        prev = {r["id"]: r for r in load(sys.argv[2])["results"]}
        both = [r for r in old if r["id"] in prev and r["id"] not in SUPERSEDED]
        a, b = sum(prev[r["id"]]["passed"] for r in both), sum(r["passed"] for r in both)
        print(f"comparable cases in both runs: {len(both)}; CP2 {a} passed, CP3 {b} passed")
        flips = Counter()
        for r in both:
            p, c = prev[r["id"]]["passed"], r["passed"]
            if p != c:
                flips["fixed" if c else "regressed"] += 1
                print(f"  {r['id']}: {'fail→pass' if c else 'pass→fail'}")
        print(" ", dict(flips))


main()

"""CP0 supplementary checks (synthetic data only): zero-argument tool schemas in required mode,
and a realistic large-context workflow run to completion."""

from __future__ import annotations

import copy
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import cp0_check as c  # noqa: E402

MODEL = "qwen3.5-9b"


def zero_arg_variants():
    out = {}
    base = copy.deepcopy(c.TOOLS)
    variants = {"A_empty_properties": base}
    b = copy.deepcopy(base)
    for t in b:
        if t["function"]["name"] == "project_summary":
            t["function"]["parameters"]["properties"] = {
                "include_overdue_ids": {"type": "boolean", "description": "Also list overdue task ids (default true)."}}
    variants["B_one_optional_property"] = b
    s = copy.deepcopy(base)
    for t in s:
        t["function"]["strict"] = True
    variants["C_strict_flag"] = s
    qs = [("en", "Give me an overview of the project status."), ("fi", "Anna yleiskatsaus projektin tilanteesta."),
          ("en", "How is the project doing overall?"), ("fi", "Miten projekti etenee kokonaisuutena?"),
          ("fi", "Mitkä myöhässä olevat tehtävät eivät ole valmiita puuttuvien materiaalien vuoksi?")]
    for name, tools in variants.items():
        schemas = {t["function"]["name"]: t["function"]["parameters"] for t in tools}
        rows = []
        for rep in range(2):
            for lang, q in qs:
                st, r, dt = c.chat([{"role": "system", "content": c.SYSTEM}, {"role": "user", "content": q}], MODEL,
                                   tool_choice="required", tools=tools)
                if st != 200:
                    rows.append({"q": q, "http": st, "error": str(r)[:200]})
                    continue
                tcs = r["choices"][0]["message"].get("tool_calls") or []
                for tc in tcs[:1]:
                    args = json.loads(tc["function"]["arguments"] or "{}")
                    errs = c.validate(schemas[tc["function"]["name"]], args)
                    rows.append({"q": q, "tool": tc["function"]["name"], "args": args, "valid": not errs})
        out[name] = {"valid": sum(r.get("valid", False) for r in rows), "n": len(rows), "rows": rows}
    return out


def big_dataset(n):
    return [{"task_id": f"T{100 + i}", "title": f"Synthetic task {i}", "status": c.STATUS[i % 4],
             "storey": f"Floor {i % 5 + 1}", "due": f"2026-12-{i % 28 + 1:02d}", "assignee": f"worker_{chr(97 + i % 6)}",
             "overdue": c.STATUS[i % 4] != "done" and f"2026-12-{i % 28 + 1:02d}" < c.REF_DATE} for i in range(n)]


def realistic(n_records, mode, thinking=False):
    rows = big_dataset(n_records)

    def tool(name, args):
        if name == "search_tasks":
            out = rows
            if args.get("storey"):
                out = [r for r in out if r["storey"].lower() == args["storey"].lower()]
            if args.get("overdue") is not None:
                out = [r for r in out if r["overdue"] == args["overdue"]]
            if args.get("status"):
                out = [r for r in out if r["status"] in args["status"]]
            return {"reference_date": c.REF_DATE, "count": len(out), "tasks": out[: args.get("limit") or 200]}
        if name == "project_summary":
            return c.run_tool("project_summary", {})
        return {"error": "not_found"}

    hist = (c._hist("Which tasks are on Floor 1?", "Floor 1 has four tasks: T1, T2, T5 and T6.", ["T1", "T2", "T5", "T6"], "en")
            + c._hist("Mitkä niistä ovat myöhässä?", "Myöhässä ovat T1 ja T2.", ["T1", "T2"], "fi"))
    messages = [{"role": "system", "content": c.SYSTEM}] + hist + [
        {"role": "user", "content": "Here is the full task list. Which tasks on Floor 3 are overdue? List their ids."},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_big_1", "type": "function", "function": {"name": "search_tasks", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "call_big_1", "content": json.dumps(tool("search_tasks", {}))}]
    expected = {r["task_id"] for r in rows if r["storey"] == "Floor 3" and r["overdue"]}
    tr = {"records": n_records, "mode": mode, "thinking": thinking, "calls": [], "expected": sorted(expected), "prompt_tokens": [],
          "finish_reasons": [], "errors": []}
    t0 = time.perf_counter()
    for _ in range(5):
        st, r, dt = c.chat(messages, MODEL, tool_choice=mode, thinking=thinking, max_tokens=1500)
        if st != 200:
            tr["errors"].append({"http": st, "detail": str(r)[:300]})
            break
        tr["prompt_tokens"].append(r["usage"]["prompt_tokens"])
        ch = r["choices"][0]
        tr["finish_reasons"].append(ch.get("finish_reason"))
        tcs = ch["message"].get("tool_calls") or []
        if not tcs:
            tr["plain_text"] = (ch["message"].get("content") or "")[:400]
            break
        messages.append({"role": "assistant", "content": ch["message"].get("content") or "", "tool_calls": [
            {"id": t["id"], "type": "function", "function": t["function"]} for t in tcs]})
        done = False
        for t in tcs:
            name = t["function"]["name"]
            try:
                args = json.loads(t["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args = None
            errs = ["not JSON"] if args is None else (["unknown tool"] if name not in c.TOOL_SCHEMAS else c.validate(c.TOOL_SCHEMAS[name], args))
            tr["calls"].append({"name": name, "args": args if name != "final_answer" else None, "errors": errs})
            if name == "final_answer" and not errs:
                tr["final"] = args
                done = True
                res = {"ok": True}
            else:
                res = {"error": "invalid_arguments", "details": errs} if errs else tool(name, args)
            messages.append({"role": "tool", "tool_call_id": t["id"], "content": json.dumps(res)})
        if done:
            break
    tr["latency_s"] = round(time.perf_counter() - t0, 2)
    fin = tr.get("final") or {}
    got = set(re.findall(r"T1\d\d", (fin.get("answer") or "") + " " + " ".join(fin.get("evidence") or [])))
    tr["recall"] = round(len(got & expected) / max(1, len(expected)), 2)
    tr["spurious"] = sorted(got - expected)
    tr["completed"] = bool(fin)
    return tr


def main():
    out = {"started": time.strftime("%Y-%m-%dT%H:%M:%S")}
    out["zero_arg_required"] = zero_arg_variants()
    print("zero-arg:", {k: f"{v['valid']}/{v['n']}" for k, v in out["zero_arg_required"].items()}, flush=True)
    out["realistic"] = []
    for n in (40, 140, 190):
        for mode in ("auto", "required"):
            tr = realistic(n, mode)
            out["realistic"].append(tr)
            print(n, mode, "completed", tr["completed"], "recall", tr["recall"], "spurious", tr["spurious"], "prompt", tr["prompt_tokens"],
                  "finish", tr["finish_reasons"], "errors", tr["errors"][:1], tr["latency_s"], "s", flush=True)
    out["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    Path(sys.argv[1]).write_text(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

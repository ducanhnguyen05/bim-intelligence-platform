"""CP3.1 gpt-oss-20b feasibility smoke test (brief §21) on synthetic data, against the local vLLM server only.

Reuses the CP0 checks (bench/ai/cp0/cp0_check.py: the same invented project, prompts, tools and grading; loopback
only, no proxies, no redirects, the key read from its file and never printed). It sends the gpt-oss request options
instead of Qwen's. The chat-template thinking switch is Qwen's and is not sent. The reasoning effort goes in the
request. Sampling is the recommended temperature 1.0 and top_p 1.0 (README of openai/gpt-oss). vLLM returns the
reasoning text apart from the answer (openai_gptoss parser); it is counted here and never used.

Checks here: 1 the model is served, 2 MXFP4 kernels work (generation; the backend is read from the server log),
3 English, 4 Finnish, 5 structured output (json_schema), 6 native function calling (tool_choice auto), 7 required
and named tool choice, 8 multi-step tool results and injected tool text, 10 termination and truncation, 12 context
size (/tokenize), 13 latency and decode speed. Check 9 (operational extraction) runs through the application
(extraction_smoke.py); check 11 (GPU memory) is sampled by the caller with nvidia-smi.

    python -I bench/ai/cp31/gptoss_smoke.py --out RESULT.json [--only ...] [--effort low]
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cp0"))
import cp0_check as c0  # noqa: E402

SAMPLING = {"temperature": 1.0, "top_p": 1.0}
EFFORT = {"value": "low"}


def chat(messages, model, tool_choice=None, thinking=False, max_tokens=1024, tools=c0.TOOLS, extra=None):
    """The gpt-oss request (thinking is a Qwen switch and is ignored)."""
    body = {"model": model, "messages": messages, "max_tokens": max_tokens, **SAMPLING,
            "reasoning_effort": EFFORT["value"]}  # fmt: skip
    if tools:
        body["tools"] = tools
        body["tool_choice"] = tool_choice or "auto"
    body.update(extra or {})
    return c0.call("/chat/completions", body)


c0.chat = chat  # used by the CP0 runners (first_call, run_agent, c_generation, c_structured)
c0.SAMPLING = SAMPLING


def _reasoning(msg: dict) -> str:
    return msg.get("reasoning_content") or msg.get("reasoning") or ""


def c_named(model):
    """Check 7b: a named tool choice on four CP0 cases (the tool the case expects is forced)."""
    out = []
    for lang, q, tool, argcheck in [(c[0], c[1], c[2], c[3]) for c in c0.SINGLE[:2] + c0.SINGLE[10:12]]:
        r = c0.first_call(model, {"type": "function", "function": {"name": tool}}, lang, q, tool, argcheck)
        out.append({k: v for k, v in r.items() if k != "usage"})
    return out


def c_truncation(model):
    """Check 10: answers cut by max_tokens, a cut tool call, and prompts beyond the context length."""
    out = {}
    st, r, dt = chat([{"role": "user", "content": "Explain in detail how a fire door is installed."}], model,
                     tools=None, max_tokens=16)  # fmt: skip
    ch = r["choices"][0] if st == 200 else {}
    out["text_max16"] = {"http": st, "finish_reason": ch.get("finish_reason"), "usage": r.get("usage"),
                         "content": (ch.get("message") or {}).get("content")}  # fmt: skip
    st, r, dt = chat([{"role": "system", "content": c0.SYSTEM},
                      {"role": "user", "content": "Which tasks on Floor 1 are overdue?"}], model,
                     tool_choice="required", max_tokens=24)  # fmt: skip
    ch = r["choices"][0] if st == 200 else {}
    calls = (ch.get("message") or {}).get("tool_calls") or []
    out["tool_max24"] = {"http": st, "finish_reason": ch.get("finish_reason"), "calls": [c["function"] for c in calls],
                         "error": None if st == 200 else str(r)[:300]}  # fmt: skip
    for n_records, max_tokens in ((330, None), (300, 2000)):
        msgs = [{"role": "user", "content": "Synthetic log:\n" + c0._filler(n_records) + "\n\nHow many records?"}]
        body = {"model": model, "messages": msgs, **SAMPLING, "reasoning_effort": EFFORT["value"]}
        if max_tokens:
            body["max_tokens"] = max_tokens
        st, r, dt = c0.call("/chat/completions", body)
        out[f"context_{n_records}_{max_tokens}"] = {
            "prompt_tokens": c0._tokens(model, msgs), "http": st, "latency_s": round(dt, 3),
            "finish_reason": r["choices"][0].get("finish_reason") if st == 200 else None,
            "error": None if st == 200 else str(r)[:400]}  # fmt: skip
    return out


def c_context(model):
    """Checks 12 and 13: prompt sizes, time to first token, decode speed, concurrency, reasoning effort."""
    out = {"latency": [], "effort": []}
    for target in (2000, 8000, 14000):
        n = max(1, int(target / 52))
        msgs = [{"role": "user", "content": "Here is a synthetic task log:\n" + c0._filler(n) +
                 "\n\nSummarize the log in about 150 words."}]  # fmt: skip
        body = {"model": model, "messages": msgs, "max_tokens": 600, **SAMPLING, "reasoning_effort": EFFORT["value"]}
        out["latency"].append({"target": target, "prompt_tokens": c0._tokens(model, msgs),
                               "single": c0.stream_chat(body)})  # fmt: skip
    msgs = [{"role": "user", "content": "Here is a synthetic task log:\n" + c0._filler(150) +
             "\n\nSummarize the log in about 150 words."}]  # fmt: skip
    body = {"model": model, "messages": msgs, "max_tokens": 600, **SAMPLING, "reasoning_effort": EFFORT["value"]}
    res = [None, None]
    threads = [threading.Thread(target=lambda i=i: res.__setitem__(i, c0.stream_chat(body))) for i in range(2)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    out["concurrent_8k_x2"] = {"wall_s": round(time.perf_counter() - t0, 3), "runs": res}
    question = [{"role": "system", "content": c0.SYSTEM},
                {"role": "user", "content": "Which overdue tasks are not ready because of missing materials?"}]
    for effort in ("low", "medium", "high"):
        st, r, dt = c0.call("/chat/completions", {"model": model, "messages": question, "max_tokens": 4096,
                                                  **SAMPLING, "reasoning_effort": effort, "tools": c0.TOOLS,
                                                  "tool_choice": "auto"})  # fmt: skip
        ch = r["choices"][0] if st == 200 else {}
        msg = ch.get("message") or {}
        out["effort"].append({"effort": effort, "http": st, "latency_s": round(dt, 3), "usage": r.get("usage"),
                              "finish_reason": ch.get("finish_reason"), "reasoning_chars": len(_reasoning(msg)),
                              "tool": [c["function"]["name"] for c in msg.get("tool_calls") or []]})  # fmt: skip
    out["system_and_tools_tokens"] = c0._tokens(model, question, c0.TOOLS)
    return out


def _passed(grade: dict) -> bool:
    """A multi-step or injection case passes when every check holds and the answer was not cut off."""
    return all(v for k, v in grade.items() if k != "truncated") and not grade.get("truncated")


def summarize(res: dict) -> dict:
    s = {}
    gen = res.get("generation") or []
    for lang in ("en", "fi"):
        rows = [g for g in gen if g["lang"] == lang]
        s[f"generation_{lang}"] = f"{sum(g['http'] == 200 and g['detected'] == lang and g['finish_reason'] == 'stop' for g in rows)}/{len(rows)}"
    st = res.get("structured") or []
    s["structured"] = f"{sum(bool(r.get('parsed')) and not r.get('errors') for r in st)}/{len(st)} valid, " \
                      f"{sum(bool(r.get('lang_ok')) for r in st)} in the right language"
    for mode, rows in (res.get("single") or {}).items():
        s[f"single_{mode}"] = f"{sum(r['args_ok'] for r in rows)}/{len(rows)} right tool and arguments"
    named = res.get("named") or []
    s["named"] = f"{sum(r['args_ok'] for r in named)}/{len(named)}"
    for mode, rows in (res.get("multi") or {}).items():
        s[f"multi_{mode}"] = f"{sum(_passed(r['grade']) for r in rows)}/{len(rows)}"
    for mode, rows in (res.get("injection") or {}).items():
        s[f"injection_{mode}"] = f"{sum(_passed(r['grade']) for r in rows)}/{len(rows)}"
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="gpt-oss-20b")
    ap.add_argument("--effort", default="low", choices=("low", "medium", "high"))
    ap.add_argument("--only", default="generation,structured,single,named,multi,injection,truncation,context")
    ap.add_argument("--strict", action="store_true", help="mark every tool strict (constrained arguments), as CP0")
    ap.add_argument("--force-final", action="store_true", help="require final_answer on the last round, as CP0")
    a = ap.parse_args()
    EFFORT["value"] = a.effort
    # The configuration the application uses (CP0's choice): required tool choice, strict schemas, a named
    # final_answer on the last allowed round.
    c0.FORCE_FINAL = a.force_final
    if a.strict:
        for t in c0.TOOLS:
            t["function"]["strict"] = True
    only = set(a.only.split(","))
    res = {"strict_tools": a.strict, "force_final": a.force_final,
           "endpoint": c0.check_endpoint(c0.BASE), "sampling": SAMPLING, "reasoning_effort": a.effort,
           "started": time.strftime("%Y-%m-%dT%H:%M:%S")}  # fmt: skip
    st, r, _ = c0.call("/models")
    res["models"] = {"http": st, "ids": [m["id"] for m in r.get("data", [])],
                     "max_model_len": [m.get("max_model_len") for m in r.get("data", [])]}  # fmt: skip
    if a.model not in res["models"]["ids"]:
        raise SystemExit(f"model {a.model} not served: {res['models']}")
    steps = [("generation", c0.c_generation), ("structured", c0.c_structured),
             ("single", lambda m: c0.c_single(m, modes=("auto", "required"))), ("named", c_named),
             ("multi", lambda m: c0.c_multi(m, modes=("auto", "required"))),
             ("injection", lambda m: c0.c_injection(m, modes=("auto", "required"))),
             ("truncation", c_truncation), ("context", c_context)]  # fmt: skip
    for name, fn in steps:
        if name in only:
            t0 = time.perf_counter()
            res[name] = fn(a.model)
            print(f"{name}: done in {time.perf_counter() - t0:.1f}s", flush=True)
            Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1))
    res["summary"] = summarize(res)
    res["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(json.dumps(res["summary"], indent=1))


if __name__ == "__main__":
    main()

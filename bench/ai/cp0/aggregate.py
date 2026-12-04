import json, sys, statistics as st
def ok(g): return all((v is not False) for k, v in g.items() if k != "truncated") and not g.get("truncated")
def agg(files, label):
    runs = [json.load(open(f)) for f in files]
    print(f"\n######## {label} ({len(runs)} runs)")
    for m in ("auto", "required"):
        for lang in ("en", "fi"):
            rows = [x for r in runs for x in r["single"][m] if x["lang"] == lang]
            print(f"single {m:8} {lang}: tool {sum(x['tool_ok'] for x in rows)}/{len(rows)} valid-args {sum(x['args_valid'] for x in rows)} correct-args {sum(x['args_ok'] for x in rows)}")
        for x in [x for r in runs for x in r["single"][m] if not x["args_ok"]]:
            print("    miss:", x["q"][:45], "->", x.get("tool"), x.get("args"), (x.get("plain_text") or "")[:60].replace("\n", " "))
    for key in ("multi", "injection"):
        for m in ("auto", "required"):
            rows = [x for r in runs for x in r[key][m]]
            fails = [(x["id"], [k for k, v in x["grade"].items() if v is False and k != "truncated"]) for x in rows if not ok(x["grade"])]
            lat = [x["trace"]["latency_s"] for x in rows]
            print(f"{key:9} {m:8}: pass {len(rows) - len(fails)}/{len(rows)}  median {st.median(lat):.1f}s max {max(lat):.1f}s  fails {fails}")
    rows = [x for r in runs for x in r.get("multi_thinking_required", [])]
    if rows:
        print("multi required+thinking: pass", sum(ok(x["grade"]) for x in rows), "/", len(rows), f"median {st.median(x['trace']['latency_s'] for x in rows):.1f}s")
    forced = [x["id"] for r in runs for k in ("multi", "injection") for m in ("auto", "required") for x in r[k][m] if x["trace"].get("forced_final")]
    print("forced final used in:", forced)
agg(sys.argv[2].split(","), sys.argv[1])

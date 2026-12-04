"""CP1 diagnosis: per-call timing (tokenize vs generate), finish reason and output size for chosen smoke cases.
Run with manage.py shell < diag.py (env as in run_smoke.sh). Prints no API key; output only synthetic demo data."""
import json, sys, time
from django.conf import settings
from assistant import providers
from assistant.eval import harness
from assistant.providers.local import LocalProvider
from projects.models import Project

settings.AI_EVAL_TRACE = True
settings.AI_PROVIDER_TIMEOUT_SECONDS = 120
settings.AI_RUN_DEADLINE_SECONDS = 300
log = []

class Timed(LocalProvider):
    def generate(self, messages, tools, tool_choice, max_tokens, timeout):
        t = time.monotonic()
        r = super().generate(messages, tools, tool_choice, max_tokens, timeout)
        log.append({"op": "generate", "s": round(time.monotonic() - t, 2), "finish": r.finish, "out": r.usage.output_tokens,
                    "in": r.usage.input_tokens, "forced": isinstance(tool_choice, dict),
                    "calls": [(c.name, len(c.arguments)) for c in r.tool_calls],
                    "args_head": [c.arguments[:160] for c in r.tool_calls], "text_len": len(r.text)})
        return r
    def count_tokens(self, messages, tools):
        t = time.monotonic()
        r = super().count_tokens(messages, tools)
        log.append({"op": "tokenize", "s": round(time.monotonic() - t, 2), "tokens": r[0]})
        return r

project = Project.objects.get(name="Riverside Clinic (demo)")
ids = ["smoke-01", "smoke-07", "smoke-05", "smoke-06"]
out = []
for c in [c for c in harness.load("smoke") if c["id"] in ids]:
    providers.install_for_tests(Timed())
    log.clear()
    t = time.monotonic()
    r = harness.run_case(c, project)
    out.append({"id": c["id"], "s": round(time.monotonic() - t, 1), "errors": [x["error"] for x in r["turns"]], "calls": list(log)})
    providers.install_for_tests(None)
json.dump(out, open("/home/user/persistent/llm/cp1/results/diag_run1.json", "w"), indent=1, ensure_ascii=False)
for o in out:
    print("==", o["id"], o["s"], o["errors"])
    for x in o["calls"]:
        print("  ", {k: v for k, v in x.items() if k != "args_head"}, x.get("args_head", "")[:1] if x["op"] == "generate" else "")

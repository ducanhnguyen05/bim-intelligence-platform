"""CP1: final_answer decoding speed with the full schema vs a light schema (no maxLength/pattern/maxItems/
uniqueItems; the server still validates the full schema), with and without parallel_tool_calls=false."""
import copy, json, time
from django.conf import settings
from assistant import answer, providers, tools
from assistant.eval import harness
from assistant.providers.local import LocalProvider
from projects.models import Project

settings.AI_PROVIDER_TIMEOUT_SECONDS = 120
settings.AI_RUN_DEADLINE_SECONDS = 300
FULL = answer.SCHEMA

def light(s):
    s = copy.deepcopy(s)
    def walk(x):
        if isinstance(x, dict):
            for k in ("maxLength", "minLength", "pattern", "maxItems", "uniqueItems"):
                x.pop(k, None)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(s)
    return s

log = []
class P(LocalProvider):
    parallel = None
    def _request(self, method, path, body, timeout, root=False):
        if path == "/chat/completions" and self.parallel is not None:
            body = {**body, "parallel_tool_calls": self.parallel}
        return super()._request(method, path, body, timeout, root)
    def generate(self, messages, tls, tool_choice, max_tokens, timeout):
        t = time.monotonic(); r = super().generate(messages, tls, tool_choice, max_tokens, timeout)
        log.append({"s": round(time.monotonic() - t, 2), "out": r.usage.output_tokens, "calls": [c.name for c in r.tool_calls]})
        return r

orig_specs = tools.specs
project = Project.objects.get(name="Riverside Clinic (demo)")
cases = [c for c in harness.load("smoke") if c["id"] in ("smoke-01", "smoke-03", "smoke-05")]
res = {}
for variant in ("full", "light", "light+single"):
    schema = FULL if variant == "full" else light(FULL)
    tools.specs = lambda ctx, _s, schema=schema: orig_specs(ctx, schema)
    p = P(); p.parallel = False if variant.endswith("single") else None
    rows = []
    for c in cases:
        providers.install_for_tests(p); log.clear(); t = time.monotonic()
        r = harness.run_case(c, project)
        rows.append({"id": c["id"], "s": round(time.monotonic() - t, 1), "passed": r["passed"],
                     "errors": [x["error"] for x in r["turns"]], "calls": list(log)})
        providers.install_for_tests(None)
    res[variant] = rows
tools.specs = orig_specs
json.dump(res, open("/home/user/persistent/llm/cp1/results/bench_schema.json", "w"), indent=1)
for v, rows in res.items():
    for r in rows:
        finals = [c for c in r["calls"] if "final_answer" in c["calls"]]
        print(v, r["id"], r["s"], "s passed", r["passed"], r["errors"], "| final:", [(c["s"], c["out"], round(c["out"] / max(c["s"], 0.01), 1), len(c["calls"])) for c in finals])

# CP1 local smoke: scripts and results

The real local-model runs behind `docs/ai/cp1-local-smoke.md`. Everything here was produced against the synthetic
Riverside Clinic demo in a dedicated database. It contains no keys, no credentials and no customer data.

| File | What it is |
|---|---|
| `run_smoke.sh` | Runs `manage.py ai_eval --set smoke --prepare` against the local server, sampling the GPU every second. |
| `diag.py` | Per-call timing (tokenize vs generate), finish reasons and output sizes for chosen cases (`manage.py shell < diag.py`). |
| `bench_schema.py` | The A/B of final-answer decoding speed: full schema, relaxed schema, relaxed with one call per turn. |
| `results/db_facts.json` | Ground truth read from the database before the runs. |
| `results/smoke_run1.json` | First run, before the CP1 fixes. |
| `results/smoke_run{5,6,8,9}.json` | Runs on the final code (run 9 after the loopback fix). Each holds questions, answers, tool calls with arguments, references, checks, latency and tokens. |
| `results/aggregate_final.txt` | The summary of runs 5, 6, 8 and 9. |
| `results/diag_run1.json` | Per-call diagnosis behind findings 1 and 2. |
| `results/bench_schema.json` | Per-call A/B results behind finding 1. |
| `results/netcheck_cp1.txt` | Sockets of the whole server process tree before the fix (finding 8). |
| `results/netcheck_cp1_fixed.txt` | The same check after the fix. |

Runs 2–4 and 7 are summarised in the document. Their full files, the GPU samples and the server logs stay on the
VM under `/home/user/persistent/llm/cp1/`. These are smoke results, not an evaluation (see the document).

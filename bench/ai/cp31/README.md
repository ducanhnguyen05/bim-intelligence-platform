# CP3.1 evidence: development runs, model smoke tests, browser verification

Report: `docs/ai/cp31-report.md`. Model configuration: `docs/ai/local-models.md`. Design: ADR-005 §10.

Everything here ran on the VM's GPU against the local vLLM server on loopback (one model at a time), on synthetic
data (Riverside Clinic). No hosted model, paid API or cloud credential was used. The frozen sets were not run with a
real model (the oracle reachability checks in CI only).

## Scripts

| File | What it does |
|---|---|
| `baseline.md` | The CP3 figures CP3.1 is compared against (from the committed CP3 evidence) |
| `run_dev.sh` | One development-set run through `manage.py ai_eval` on the evaluation database `bim_platform_ai`, for a model profile (`PROFILE=qwen3.5` or `gpt-oss`, `TEMP`, `EFFORT`), or for the CP3 code (`CODE`, experiment A); samples the GPU every second; never overwrites a result; refuses the frozen sets |
| `analyze.py` | The brief's views of one or more runs: parts (comparable read-only, CP3 operational, CP3.1), languages, check groups (all and the CP3-comparable part), fabricated values, latency, model calls, tokens and the largest prompt by workflow and by role, failures, cross-run stability |
| `extraction_smoke.py` | Smoke check 9: the operational extraction alone (the application's own code, prompt and schema) on the first message of every CP3.1 case, as a named tool call or as a JSON-schema response |
| `gptoss_smoke.py` | Smoke checks 1–8, 10, 12, 13 for gpt-oss-20b on the CP0 synthetic project (`bench/ai/cp0/cp0_check.py` with the gpt-oss request options) |
| `demo-db.sh`, `demo-server.sh` | A fresh demonstration database per model (`bim_platform_*_e2e`) and its backend on 127.0.0.1:8000, for the browser verification (`apps/viewer/tests/ai-demo/cp31-workflows.demo.ts`) |

## Results (`results/`)

Development runs (`ai_eval` JSON; scoring v4 with v3 recorded as well, so the CP3-comparable part is scored as in
CP3), their logs, GPU samples and analyses; the smoke-test results. Reference date: every run on the evaluation
database ran on the day after it was seeded (seed 2026-12-04, runs 2026-12-05 UTC), as CP3's final run did.

*Corrected in CP4:* the `.log` files named below were never committed (`*.log` is ignored by git); the JSON
files hold the runs' full results.

| Files | What |
|---|---|
| `dev_cp31-qwen-run1…8.json` / `.log` | Qwen3.5-9B, T 0.7, thinking off. Runs 7 and 8 are on the final code `a949c1e`. The JSON records the prompts' versions and hashes and the settings, not the commit: the commit of every run is listed in report §17 (and, for the gpt-oss and final Qwen runs, in the notes written at the time) |
| `dev_cp31-gptoss-run1…9[-medium].json` / `.log` | gpt-oss-20b, T 1.0; effort low, or medium where the name says so. Runs 6–9 are on the final code |
| `dev_cp3code-qwen-run5.json` / `.log` | The CP3 code (`ba7304b`) run again on the same day with Qwen (experiment A) |
| `gpu_<run>.csv` | `nvidia-smi` sampled every second during each run |
| `analysis_final_qwen.json`, `analysis_final_gptoss_low.json`, `analysis_final_gptoss_medium.json` | `analyze.py --json` of the two final-code runs of each configuration (experiment B) |
| `analysis_all_qwen.json`, `analysis_all_gptoss.json` | The same over every run of each model (cross-run stability per case) |
| `analysis_cp3code.json`, `analysis_cp31_qwen.json` | Experiment A: CP3 run 4 and the CP3-code rerun; the first two CP3.1 Qwen runs |
| `gptoss_runs.txt`, `qwen_final_runs.txt`, `run_dev_qwen7.stdout`, `run_dev_qwen8.stdout` | Notes written at the time of the runs (code, configuration, start times) and the final Qwen runs' summaries |
| `rss_gptoss_dev.txt` | The model server's resident memory during the gpt-oss runs |
| `gptoss_smoke_*.json` / `.log`, `gpu_gptoss_smoke*.csv` | The gpt-oss smoke test (brief §21) |
| `extraction_<model>_<mode>.json` / `.log` | Smoke check 9: the extraction alone, as a named tool call and as a JSON-schema response, for each model |
| `serving/` | The gpt-oss download and server start (steps, the failed FlashInfer attempt, highlights), the loopback checks after each server start, Qwen's memory during the runs, and `verify_inventory` after each browser run |
| `regression/` | The final regression outputs (backend tests, ruff, migrations, viewer typecheck, unit and e2e tests; report §33) |

## Browser verification (`demo/<run>/`)

Three runs, each on a fresh demonstration database: `qwen` (Qwen3.5-9B, code `ed1c292`), `gpt-oss` (gpt-oss-20b at
effort medium, final code) and `qwen-final` (Qwen3.5-9B, final code). `observed.json`: every attempt of every
workflow, failures included, each classified as a model, backend or UI failure (the corrected classification of
two `qwen` failures is in report §32). `workflow-<n>.json`: each request and the full response (with the run's tool
trace). Screenshots 52–69 in `docs/screenshots/`.

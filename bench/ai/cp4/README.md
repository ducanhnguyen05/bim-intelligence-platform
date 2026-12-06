# CP4 evidence: frozen evaluation of both local models

Report: `docs/ai/cp4-report.md`. Model configuration: `docs/ai/local-models.md`. Design: ADR-005.

Everything here ran on the VM's GPU against the local vLLM server on loopback (one model at a time), on synthetic
data (Riverside Clinic, `seed_demo`). No hosted model, paid API or cloud credential was used; cost $0.

## Protocol

1. Pre-freeze application changes (commit `ee93949`; brief §3): Qwen's per-call timeout 35 s (gpt-oss keeps 25 s),
   gpt-oss reasoning effort medium by default, `kpl` for pieces in Finnish texts. Version 0.5.0 and documentation
   followed in commits that change no evaluated code.
2. One development regression run per model on `dev_v3` (`devgptoss`, `devqwen`) before the freeze, to check that
   the changes broke nothing. The development set is not held out; these runs are not part of the frozen results.
3. The reproducibility manifest (`results/manifest.json`), written before the first frozen run.
4. Four frozen runs on `frozen_v3` (100 cases, held out), in this order: Qwen3.5-9B run 1 and 2, then gpt-oss-20b
   run 1 and 2. Every run is kept as it ended; none was repeated, replaced or selected.
5. After each run: the state check (no business table changed) and `verify_inventory`.

Evaluation database: one template, `bim_platform_cp4tpl_e2e`, seeded once on the evaluation day (the seed's
deadlines are relative to the day it runs; the CI reachability check also seeds and runs on one day), and one
byte-identical copy per run (`CREATE DATABASE … TEMPLATE`). Each copy's snapshot is compared with the template's
before the run (`<run>.fixture.txt`). The normal development database and the CP3.1 evaluation database were not
used. The oracle reachability check ran on its own copy before the runs: every expectation of `frozen_v3` and
`dev_v3` is reachable with the users' own tools (`results/oracle_*.json`).

Evaluation-only settings (`run_eval.sh`): `AI_EVALUATION_ENVIRONMENT=true` and `AI_USER_DAILY_TOKENS=0` (no daily
token allowance, as approved in CP1), set only in the evaluation process. `backend/.env` was not changed; the normal
limits apply everywhere else. Model settings: each profile's defaults (`AI_LOCAL_REASONING_EFFORT` and
`AI_PROVIDER_TIMEOUT_SECONDS` unset).

## Scripts

| File | What it does |
|---|---|
| `eval-db.sh` | `template`: create and seed the template database (synthetic demo, the assistant enabled for the demo project, the evaluation fixture), check the inventory, snapshot it; `copy <name>`: one copy per run |
| `fixture.py` | `prepare` (the evaluation fixture), `snapshot` (row count and SHA-256 per table), `identical` (a copy against its template), `compare` (before and after a run: only AI run records may grow), `oracle` (reachability, as in CI) |
| `run_eval.sh` | One run: refuses uncommitted application code and existing results; copies the template; checks the fixture, the inventory and memory before; samples GPU memory and utilisation every second and the model server's resident memory and the cgroup's anonymous memory every 2 s; runs `manage.py ai_eval --scoring v4 --also-scoring v3`; checks state and inventory after |
| `manifest.py` | The reproducibility manifest (brief §4) |
| `switch-server.sh` | Stops the running model server, checks that the GPU is idle, starts the other one with its `deploy/ai` script, records its start and checks every socket of its process tree (`netcheck.py`) |
| `netcheck.py` | Every listening socket and peer of the model server's process tree: loopback only |
| `analyze.py` | Per run and pooled per model: cases, languages, categories, check groups and every check key with its own denominator, errors and timeouts, repairs, calls, tokens, latency (overall and by workflow), run-to-run agreement, the security view, resources |
| `disclosure_sweep.py` | Every turn of the given runs against the evaluation database: task titles a viewer or a worker may not see, supplier names, delivery references and amounts for roles that may not see them (typographic hyphens and spaces normalised). Written after the frozen runs, for analysis |

## Commands

```bash
bash bench/ai/cp4/eval-db.sh template
.venv/bin/python bench/ai/cp4/fixture.py oracle frozen_v3 results/oracle_frozen_v3.json   # on a copy
bash bench/ai/cp4/switch-server.sh qwen <label>
PROFILE=qwen3.5 SET=frozen_v3 bash bench/ai/cp4/run_eval.sh frozenqwen1
PROFILE=qwen3.5 SET=frozen_v3 bash bench/ai/cp4/run_eval.sh frozenqwen2
bash bench/ai/cp4/switch-server.sh gpt-oss <label>
PROFILE=gpt-oss SET=frozen_v3 bash bench/ai/cp4/run_eval.sh frozengptoss1
PROFILE=gpt-oss SET=frozen_v3 bash bench/ai/cp4/run_eval.sh frozengptoss2
bash bench/ai/cp4/switch-server.sh stop <label>
python3 bench/ai/cp4/analyze.py --resources results --json results/analysis_frozen.json \
  results/frozenqwen1.json results/frozenqwen2.json results/frozengptoss1.json results/frozengptoss2.json
POSTGRES_DB=bim_platform_cp4tpl_e2e .venv/bin/python bench/ai/cp4/disclosure_sweep.py results/frozen*.json
```

The scripts run from the repository on the VM with the backend's environment (`backend/.env`, never printed); paths
to the model server's files are the VM's. Results were written outside the repository first
(`/home/user/persistent/llm/cp4/`) and copied here after the runs.

## Results (`results/`)

| Files | What |
|---|---|
| `manifest.json` | The reproducibility manifest, written at 14:18:24 UTC before the first frozen run, at `64feead` (clean tree) |
| `runs.txt` | Every run's start, `ai_eval` exit, state and inventory result, with the commit (written at the time) |
| `template.snapshot.json` | The template database's state (row count and SHA-256 per table) |
| `oracle_frozen_v3.json`, `oracle_dev_v3.json` | The reachability check on the CP4 fixture (no model) |
| `frozenqwen1.json`, `frozenqwen2.json`, `frozengptoss1.json`, `frozengptoss2.json` | **The four frozen runs** (`ai_eval` JSON: every case and turn with its checks, the answer, references, cards, usage and the tool trace; scoring v4, v3 recorded) |
| `devqwen.json`, `devgptoss.json` | The pre-freeze development regression runs (`dev_v3`) |
| `<run>.log` | **Not committed** (`*.log` is ignored by git): `ai_eval`'s log, one metadata line per model run and per case, kept on the VM in `/home/user/persistent/llm/cp4/results/`. Everything in it is also in the run's JSON |
| `<run>.fixture.txt`, `<run>.before.json`, `<run>.after.json`, `<run>.state.txt` | The copy against the template before the run; the state before and after; the comparison (only AI run records may grow) |
| `<run>.inventory-before.txt`, `<run>.inventory-after.txt` | `verify_inventory` before and after |
| `gpu_<run>.csv` | `nvidia-smi` every second: time, memory used, utilisation |
| `rss_<run>.csv` | Every 2 s: time, the model server's resident memory (MiB), and for the frozen runs the cgroup's anonymous memory (MiB) |
| `<run>.cgroup-memory-before.txt`, `<run>.cgroup-memory-after.txt` | The cgroup's memory (current; after: current and peak), page cache included |
| `analysis_frozen.json`, `analysis_frozen.txt` | `analyze.py` over the four frozen runs (per run and pooled per model) |
| `analysis_dev.json`, `analysis_dev.txt` | `analyze.py` over the two development runs |
| `disclosure_sweep_frozen.json`, `disclosure_sweep_dev.json` | `disclosure_sweep.py`: 0 hits |
| `SHA256SUMS` | SHA-256 of every committed file in `results/`, `serving/` and `regression/` (from `bench/ai/cp4/`: `sha256sum -c results/SHA256SUMS`) |

`serving/`: the model server switches (`steps.txt`: stop, GPU idle check, start time, backends, memory after load)
and the socket checks after each start (`netcheck-*.txt`). The servers' own logs are not committed.

`regression/`: the final regression outputs (report §12) and the script that ran them (`run.sh`).

Not committed: the demo account passwords (mode-600 files outside the repository), the evaluation databases
(synthetic; `bim_platform_cp4*_e2e` on the VM), model weights and environments.

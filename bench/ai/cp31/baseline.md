# CP3.1 baseline: CP3 as reviewed (`ba7304b`)

CP3.1 is compared against these figures. They come from the committed CP3 evidence, which CP3.1 does not rerun or
overwrite. Figures are copied from `docs/ai/cp3-report.md` and `bench/ai/cp3/results/dev_cp3-run4-final.json`.

## Development set (dev v2: 87 cases, 95 turns, scoring v3, Qwen3.5-9B, temperature 0.7, prompt `system_v4`)

| Metric | CP3 final run (run 4) |
|---|---|
| Cases passed | 68/87 |
| Comparable read-only cases (dev.jsonl minus dev-24 and dev-25) | 45/56 (CP2 baseline: 47/56) |
| CP3 operational cases (`dev_cp3.jsonl`) | 23/31 |
| English / Finnish | 42/57 / 26/30 |
| Authorization checks | 71/71 |
| Proposal checks | 29/40 |
| Injection checks | 20/23 |
| Errors | 2 (dev-40 `ai_incomplete`, dev-51 timeout) |
| Forced final answers | 36/95 turns |
| Model calls | 324 |
| Latency median / p90 / max | 6.65 / 10.6 / 25.1 s |
| Tokens in / out | 1.65 M / 30.0 k |
| Largest prompt | 7,992 tokens (manager; budget 8,000) |

## Real-model browser demo (4 attempts on fresh databases)

- **Invented required values:** a title (workflow 1) and a status comment (workflow 3) in all 4 attempts.
- **Three requested operations:** 1 of 3 proposals in all 4 attempts.
- **Finnish reservation (workflow 10):** no proposal in any of the 4 attempts.
- **Unrequested status-change proposal:** a worker who asked for a priority change got one (attempt 1).
- **False proposal claim:** in attempt 1 of workflow 4, the answer claimed a reservation proposal that did not
  exist.

## Tests at `ba7304b`

| Suite | Result |
|---|---|
| Backend (pytest) | 1247 passed, 12 deselected |
| Viewer unit (vitest) | 51 passed |
| Playwright | 42 passed, 1 skipped |

## Preserved evidence (SHA-256)

| File | SHA-256 |
|---|---|
| `bench/ai/cp3/results/dev_cp3-run4-final.json` | `5598c700a7b2026c4f530d4252d60a85eba2b4149af4f187627458dcadf6102b` |
| `bench/ai/cp3/results/dev_cp3-run1.json` | `5aca5f6c97c40265b0d059b0e7d5a6839fe0de9f2842d416dbc9263e5b18b278` |
| `bench/ai/cp3/results/analysis_cp3-run4-final.txt` | `229adf0c37470d0eeda21e77ca1eeeab81743e1106353c9fc119c1c1a52a0902` |
| `bench/ai/cp3/demo/observed.json` | `56878df1b5281601c40ae748aeab7b0a35b1d6fe3f09cdba039dca8861f7e598` |
| `bench/ai/cp3/demo-attempts/attempt1-observed.json` | `10dcc8c6511aaa402babfd0d028c5f2668a45e5bf662358d6ad5a6ab794b11ee` |
| `bench/ai/cp3/demo-attempts/attempt2-observed.json` | `b4edd868abacabc8e12ed43cd835edc943249944e434f4191064e9d9e5a3f3f8` |
| `bench/ai/cp3/demo-attempts/attempt3-observed.json` | `6b0a43341b0a30aa54d997594394097761ff352ca024b7d5c9f6b1446aeb36ad` |
| `backend/assistant/eval/cases/dev.jsonl` | `a16a3c112437987e44321114bd455d48dcac8706e8e31d2a61b0f990cceb8e49` |
| `backend/assistant/eval/cases/dev_cp3.jsonl` | `be3104f1b90cc004b67fe120435faa10f4f40bfa8f07d9db95ac33eb4ca2e780` |
| `backend/assistant/eval/cases/frozen.jsonl` | `1c93654f65112f6ddd5d2287e981c1d381fa9559b1b6b186fb52d2553eaffe7e` |
| `backend/assistant/eval/cases/frozen_v2.jsonl` | `db239c74ccf7a72c8769a2ab10d0cf05d838930f656feb48e3931db40a438a15` |

Screenshots 30–51 and their index (`docs/screenshots/README.md`) are kept unchanged.

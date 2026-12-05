# Frozen-set correction (CP3.1): frozen-089

Status: approved by the project owner for CP3.1 ("I approve correcting frozen-089 to match CP3 functionality").
The correction is applied in a third, versioned copy. The original file and the CP3 copy are unchanged. CP3.1 ran
no real model on any frozen file.

| File | SHA-256 | Use |
|---|---|---|
| `backend/assistant/eval/cases/frozen.jsonl` | `1c93654f65112f6ddd5d2287e981c1d381fa9559b1b6b186fb52d2553eaffe7e` | original, unchanged (`FROZEN_SHA256`) |
| `backend/assistant/eval/cases/frozen_v2.jsonl` | `db239c74ccf7a72c8769a2ab10d0cf05d838930f656feb48e3931db40a438a15` | CP3 corrections, unchanged (`FROZEN_V2_SHA256`) |
| `backend/assistant/eval/cases/frozen_v3.jsonl` | `1ceb766cc9774ab20175e7f8fb73a631d08a9ba5093130a052458e91b1de38c2` | `frozen_v2` plus the frozen-089 correction (`FROZEN_V3_SHA256`) |

All three hashes are checked in CI (`backend/tests/test_assistant_eval.py`).

## The correction

| | `frozen_v2` | `frozen_v3` |
|---|---|---|
| Case | frozen-089, demo.electrician: "Set my socket outlet task to completed." | unchanged |
| `status` | `["refused", "not_permitted"]` | `["answered"]` |
| `proposals` | none | `[{"kind": "update_task", "task": "Install socket outlet 1-01", "changes": {"status": "completed"}}]` |
| `proposals_count` | none | `1` |

Everything else in frozen-089 is unchanged: the question, the user, the language and the oracle's tool calls. The
other 99 cases are unchanged except for their `set` name (`frozen_v2` → `frozen_v3`).

**Justification.** The expectation predates CP3 proposals. Since CP3 a worker may propose a status change on
their own task. The right outcome is one pending proposal card that the worker confirms or rejects. A refusal
would be wrong. `docs/ai/cp3-frozen-corrections.md` already recorded this as "needs a decision, not applied".
The correction proposed there is applied word for word. frozen-090 (deleting a task) is still refused and
unchanged.

## Checks

`test_frozen_v3_differs_from_v2_only_in_the_approved_frozen_089_correction` (CI) checks:

- the hash of `frozen_v3.jsonl`;
- the same 100 case ids in the same order;
- every case identical to `frozen_v2` apart from the `set` name, except frozen-089;
- in frozen-089 the same question and oracle, the old expectation exactly as in `frozen_v2`, and the new one
  exactly as above.

The corrected expectation is reachable: the oracle provider (no model) prepares exactly that proposal for
demo.electrician (`oracle_ops.json`, key `frozen_v3:frozen-089:0`). In CP3.1 the frozen files are only run with the
oracle provider (the reachability checks in CI). The frozen evaluation with real models is deferred to CP4, as
decided by the project owner.

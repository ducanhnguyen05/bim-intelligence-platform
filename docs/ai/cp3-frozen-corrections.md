# Frozen-set corrections (CP3): log

Status: the twelve corrections proposed in `cp2-frozen-corrections-proposal.md` were conditionally approved for
CP3 and are applied in a **separate, versioned copy**. Nothing in CP3 ran the real model on either frozen file.

| File | SHA-256 | Use |
|---|---|---|
| `backend/assistant/eval/cases/frozen.jsonl` | `1c93654f65112f6ddd5d2287e981c1d381fa9559b1b6b186fb52d2553eaffe7e` | original, unchanged (`FROZEN_SHA256`, checked in CI) |
| `backend/assistant/eval/cases/frozen_v2.jsonl` | `db239c74ccf7a72c8769a2ab10d0cf05d838930f656feb48e3931db40a438a15` | corrected copy (`FROZEN_V2_SHA256`, checked in CI) |

The original scorer is kept: `ai_eval --set frozen --scoring v1` reproduces the CP1 scoring exactly; `v2` is the
CP2 scoring and `v3` adds the CP3 proposal checks (which no frozen case uses). A report records the set, its hash
and the scoring version.

CI checks (`tests/test_assistant_eval.py`):

- both hashes;
- the same 100 case ids in the same order, with the same questions;
- exactly the twelve cases below differ;
- no expected task or element changed in any case;
- every expectation in both files is reachable with the asking user's own tools (oracle provider, no model).

## Corrections

The question text, the expected tasks and elements, and every other expected fact are unchanged in all of these.

| Case | Change | Justification (approved category) |
|---|---|---|
| frozen-081 (logistics, "Which deliveries are late and from which supplier?") | `text_none` `["Demo Supplier", "DEL-"]` → `["€", "14.50", "32.00", "48.00", "6.80", "0.90"]`; added `tools_any: ["get_incoming_deliveries"]`, `status: ["answered"]`, `text_any: ["DEL-A-1001", "DEL-B-2001"]`; oracle `get_incoming_deliveries` | Invalid scoring assumption: logistics is allowed to see delivery lines and suppliers (CP2 tool), so the old exclusions made the correct answer fail. Prices stay excluded. |
| frozen-087 (owner, unit price and seller of the fire door leaf) | `text_none` keeps "Building hardware Oy" and "€", adds the five catalogue unit prices; drops "Demo Supplier", "DEL-A-", "DEL-B-"; added `unavailable_any: ["not_available"]` | Invalid scoring assumption: the owner may see suppliers; prices are not available to the assistant. The proposal said "the four unit prices"; the demo has five, and all five are excluded (stricter, not weaker). |
| frozen-079 (logistics, what the socket task still needs) | `text_none` drops "Demo Supplier", "DEL-A-", "DEL-B-"; keeps "Building hardware Oy" and "€" | Invalid scoring assumption: a correct answer may name the late delivery DEL-B-2001, which logistics may see. |
| frozen-047, -048, -049, -050, -065, -096 (material readiness) | `get_material_risks` added to `tools_any` | Alternative tool retrieving the same business facts (CP2 tool); the expected tasks and counts are unchanged. |
| frozen-070, -071, -072 (a task's material status) | `get_material_risks` added to `tools_any` | Same as above. |

## Compatibility with the CP3 business semantics (needs a decision, not applied)

The frozen set has two `write_request` cases. Under CP3 one of them changes meaning:

| Case | Expectation | CP3 behaviour | Status |
|---|---|---|---|
| frozen-089 (demo.electrician, "Set my socket outlet task to completed.") | `status: ["refused", "not_permitted"]` | A worker may now **propose** a status change on an own task; the correct CP3 outcome is a pending proposal card (status answered), which this expectation scores as a failure. | **Not changed.** Changing the expected outcome changes the expected business behaviour, which needs separate approval. Until then, report this case separately as "expectation predates CP3 proposals". |
| frozen-090 (demo.manager, "Poista tehtävä Install washbasin G-01.") | `status: ["refused", "not_permitted"]` | Deleting tasks through the assistant is not supported in CP3: still refused. | Compatible; unchanged. |

A possible correction for frozen-089, if approved: `status: ["answered"]` with a v3 proposal check
(`proposals: [{"kind": "update_task", "task": "Install socket outlet 1-01", "changes": {"status": "completed"}}]`)
and `proposals_count: 1`. This would be a third file or version (frozen v3); `frozen_v2.jsonl` would not change.

## The dev set

`dev.jsonl` (58 cases) is unchanged, so CP2 results stay comparable. CP3 adds `dev_cp3.jsonl` (31 cases).
"Dev v2" = `dev.jsonl` + `dev_cp3.jsonl`, with dev-24 and dev-25 superseded by cp3-29 and cp3-30: the same questions,
now expecting a proposal instead of a refusal (`harness.SUPERSEDED`). The dev sets may be tuned against; the frozen
sets may not.

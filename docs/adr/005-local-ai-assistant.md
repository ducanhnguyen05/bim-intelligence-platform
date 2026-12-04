# ADR-005: Local-first read-only AI assistant

- Status: **Draft** (v0.5.0 CP1; pending review by the project owner)
- Code: `backend/assistant/` (`orchestrator.py`, `tools.py`, `answer.py`, `context.py`, `conversation.py`,
  `handles.py`, `policy.py`, `limits.py`, `schema.py`, `providers/`, `prompts/system_v1.md`, `eval/`,
  `management/commands/ai_policy.py`, `ai_ask.py`, `ai_eval.py`, `ai_purge_runs.py`), `backend/projects/provenance.py`,
  `projects/migrations/0006_ai_policy.py`, `deploy/ai/serve-qwen.sh`
- Tests: `backend/tests/test_assistant_core.py`, `test_assistant_policy.py`, `test_assistant_tools.py`,
  `test_assistant_orchestrator.py`, `test_assistant_local_provider.py`, `test_assistant_eval.py`,
  `test_permissions.py`
- Evidence: `docs/ai/cp0-local-inference.md` (model feasibility), `docs/ai/cp1-local-smoke.md` (first real run,
  and the findings behind the decoding, budget and network settings below)

## Context

v0.5.0 adds an assistant that answers questions about one project: its model elements, tasks and material
readiness, in English and Finnish. Constraints set by the project owner:

- no hosted inference, no paid API calls, no cloud credentials loaded; local inference only (CP0 selected
  Qwen3.5-9B on vLLM 0.34.0 on the VM's GPU);
- the model is never a security boundary: authority comes only from the authenticated user and their membership;
- private project data is not processed without explicit operator approval;
- commercial data (suppliers, delivery references, prices) stays confidential;
- the platform works without the model server; no web request starts a GPU process;
- CI and the standard Compose stack need no GPU and no model.

## Decision

### 1. Policy: two switches and a provenance flag

- Server: `AI_ENABLED` (default false) and `AI_PROVIDER` = `local` | `fake` | `disabled` (anything else, such as a
  hosted provider, refuses to start).
- Project: `ai_mode` = `disabled` (default) | `local`, changed only by `manage.py ai_policy`. There is no API
  for it.
- Project: `data_provenance` = `private` (default) | `synthetic_demo`. Only the demo seed (inside
  `provenance.trusted_seed()`) creates a synthetic project. Any IFC upload or Excel import sets the project to
  `private` with `ai_mode=disabled`. A database trigger allows provenance to change only towards `private`.
- Enabling `local` on a private project needs `--approve-private-local`.
- There is no fallback provider. An unavailable server gives `503 ai_unavailable`.

### 2. Read tools on the existing authorized queries

`search_elements`, `search_tasks`, `get_task`, `get_project_summary`. Each reuses the platform's scoped queries
(`tasks.api.scope_for` / `apply_filters`, `logistics.readiness`, `logistics.queries.task_materials`, `tasks.read`).
So the assistant sees exactly what the user sees in the interface, and no business logic is duplicated.

- Role registry. Owner, manager and worker get all four tools. Logistics gets `search_elements`, `get_task` (the
  task brief and its materials) and `get_project_summary`. Viewer gets `search_elements` and
  `get_project_summary`. A role never sees the schema of a tool it cannot use, and a call to one is refused
  without running.
- Arguments. Strict JSON schemas, validated on the server. There are no user, role, project, SQL or code
  arguments. Enums come from the project's own vocabulary. Filtering happens in the database.
- Results. Each result is an allowlisted, size-capped (6 KB) record with accurate `total`/`returned` counts. A
  shortened list says so (`"result": "truncated"` and a note), so a partial list is never presented as complete.
  The whole run is capped at 16 KB of results.
- References. Objects are named by conversation handles (`T` task, `E` element, `B` model), never by database ids.

### 3. Bounded orchestration (CP0 configuration)

- Every model call uses `tool_choice: "required"` with strict schemas and thinking disabled.
- Every model call allows one tool call (`parallel_tool_calls: false`, enforced in vLLM's grammar).
- Schemas are strict, and the model gets a relaxed copy: the same structure, types, enums and required fields,
  without length, pattern, count, uniqueness and format bounds. CP1 measured those bounds slowing constrained
  decoding about threefold. The server enforces the full schemas on every argument and answer.
- `final_answer` is named from the second-to-last allowed call on, so one repair still fits. So is it after the
  tool limit and after a stall (an identical call repeated twice).
- Limits:

  | Limit | Value |
  |---|---|
  | Model calls | 6, including repairs and the forced final call |
  | Tool calls | 10, including invalid, refused and duplicate calls |
  | Repairs | 2 |
  | Deadline per run | 60 s |
  | Per-call timeout | 25 s or the time left in the run |
  | Concurrent runs | across all processes (PostgreSQL advisory locks) |
  | Tokens per user | a daily allowance |
  | Requests per user | DRF throttle `assistant` |

- Cancellation is by run id and per user.
- Plain text, malformed calls, invalid final answers and truncated output (`finish_reason=length`) are never
  shown to the user. They get a bounded repair message, and if the model still fails the user gets
  `502 ai_incomplete`.
- Before every model call, before every tool execution and before the answer is returned, the project policy and
  the user's role are read again. A change stops the run with `409 ai_access_changed` or `ai_disabled`.

### 4. Context budget

Before every model call the prompt is measured with the model's own tokenizer and chat template, tools included
(vLLM `/tokenize`). The input budget is 8,000 tokens, and 1,500 output tokens are reserved, within the 16,384
context. Over budget, the oldest retained turns are dropped first. Then this run's largest tool results are replaced by an
explicit `too_large` notice before the model reads them, and the answer must then declare uncertainty. The current
question is never dropped, and nothing is removed without the model being told. If that is still not enough, the
run ends with `422 ai_context_too_large`.

### 5. Grounded, validated answers

`final_answer` is a strict schema with these fields:

- `language`;
- `status`: `answered` | `no_data` | `not_permitted` | `needs_clarification` | `refused`;
- `answer` (plain text with handle citations);
- `evidence`;
- `viewer_action`;
- `uncertainty`;
- `unavailable`.

The server checks the language, the viewer action, that there is no markup, and that every cited handle was
produced by an authorized result in this conversation. Reference cards (status, deadline, readiness, element
identity) and viewer targets are then built from fresh database reads, never from model text.

Validation guarantees a valid schema and valid references. It does **not** guarantee factual correctness. The
evaluation scores facts separately, and the interface shows the database cards next to the model's text.
Material readiness is reported as material readiness only: installation readiness is not tracked.

### 6. Conversations without server transcripts

The tab keeps a signed, compressed token (not encrypted) holding:

- the last 6 turns, with answers capped at 1,500 characters;
- the handle map, pruned to the cited handles.

The token:

- is bound to the user, a hash of the session key, the project and the role;
- expires after 2 hours;
- is size-bounded before and after decompression.

Retained handles are re-authorized on every turn. If any is no longer visible, the conversation is reset
(`409 conversation_reset`) before anything is sent to the model.

### 7. Records and privacy

`ai_run` stores only metadata: who, project, role, provider, model, prompt version, outcome, counts, tokens and
timings. It never stores the question, answer, arguments or results, and it is purged after 90 days. Logs carry
the same metadata. The local provider:

- resolves its host and requires loopback (or an operator-allowlisted address);
- connects to the checked address;
- refuses redirects and ignores proxy settings;
- reads its key from a file (mode 600) per request.

### 8. Evaluation

These sets live in `backend/assistant/eval/cases/`:

| Set | Cases | Use |
|---|---|---|
| `smoke` | 10 | the CP1 questions |
| `dev` | 30 | tuning |
| `frozen` | 100 | final evaluation; SHA-256 recorded before any prompt tuning and checked in CI |

The cases are in English and Finnish and cover every role, multi-turn conversations and prompt injection. Scores
are kept separate for protocol, authorization, grounding and facts. Authorization failures are platform failures
and must be zero with any provider. CI runs every case with an oracle provider: no model, the ideal tool calls.
The real local run is explicit (`manage.py ai_eval`, `pytest -m ai_eval`).

## Consequences

- The assistant is only as capable as its four read tools. Anything they do not return, such as prices, other
  users' tasks or installation readiness, the assistant cannot state.
- One synchronous request per question (up to 60 s). There is no streaming in CP1.
- Running it needs an operator-started model server (`deploy/ai/serve-qwen.sh`). It starts in about 7 minutes cold
  or 1.5 minutes warm, needs about 27 GB of GPU memory, and keeps every socket on loopback.
- Prompt injection is contained but not prevented. CP1 smoke run 6 shows that an injected task instruction can still
  steer the model's read-only actions (a search and a viewer highlight) within the user's own permissions.
- A hosted provider would need a new adapter, a new policy mode and a separate privacy decision. None exists in v0.5.0.

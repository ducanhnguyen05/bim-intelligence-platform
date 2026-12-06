# ADR-005: Local-first AI assistant: read tools and confirmed proposals

- Status: **Proposed for the v0.5.0 release** (CP4; CP1 to CP3.1 approved; CP4 pending review by the project owner)
- Code: `backend/assistant/` (`orchestrator.py`, `tools.py`, `answer.py`, `context.py`, `conversation.py`,
  `handles.py`, `policy.py`, `limits.py`, `schema.py`, `providers/`, `prompts/system_v4.md` (v1-v3 kept), `eval/`,
  CP3: `proposals.py`, `intent.py`, `terms.py`, `semantics.py`, `migrations/0002-0003`, `backend/projects/audit.py`,
  `management/commands/ai_policy.py`, `ai_ask.py`, `ai_eval.py`, `ai_purge_runs.py`), `backend/projects/provenance.py`,
  `projects/migrations/0006_ai_policy.py`, `deploy/ai/serve-qwen.sh`; CP3.1: `route.py`, `extraction.py`,
  `operations.py`, `outcome.py`, `drafts.py`, `provenance.py`, `lexicon.py`, `resolve.py`,
  `prompts/operations_v1.md`, `prompts/read_v1.md`, `providers/profiles.py`, `deploy/ai/serve-gpt-oss.sh`
- Tests: `backend/tests/test_assistant_core.py`, `test_assistant_policy.py`, `test_assistant_tools.py`,
  `test_assistant_orchestrator.py`, `test_assistant_local_provider.py`, `test_assistant_eval.py`,
  `test_permissions.py`; CP3: `test_assistant_proposals.py`, `test_assistant_proposal_concurrency.py`,
  `test_assistant_cp3_reads.py`; CP3.1: `test_assistant_cp31.py`; CP4: `test_assistant_cp4.py`
- Frontend (CP2): `apps/viewer/src/assistant/` (panel, API client, 3D actions, suggestions), `src/i18n/`,
  the AI layer in `src/engine/thatopen.ts` and `ifclite.ts`; tests `tests/unit/aiView.test.ts`, `i18n.test.ts`,
  `tests/e2e/assistant.spec.ts`; real-model demo `tests/ai-demo/real-model.demo.ts`; CP3.1: `src/assistant/drafts.ts`,
  `tests/unit/drafts.test.ts`, the draft tests in `tests/e2e/assistant-proposals.spec.ts`
- Evidence: `docs/ai/cp0-local-inference.md` (model feasibility), `docs/ai/cp1-local-smoke.md` (first real run,
  and the findings behind the decoding, budget and network settings below), `docs/ai/cp2-report.md` (tools, panel,
  3D actions, dev-set results, injection findings, real-model browser demo), `docs/ai/cp3-report.md` (proposals),
  `docs/ai/cp31-report.md` (workflows, drafts, model comparison), `docs/ai/local-models.md` (model configuration),
  `docs/ai/cp4-report.md` (held-out evaluation of both models, release readiness)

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

CP1: `search_elements`, `search_tasks`, `get_task`, `get_project_summary`. CP2 adds `get_element` (properties
and the element's tasks within the user's task scope), `search_materials` (catalog and stock figures, no
manufacturer or prices), `get_material_risks` (the requirement queue: shortages and readiness),
`get_incoming_deliveries` (open delivery lines with supplier and reference, never prices; `commercial.view` only)
and `list_assignable_workers`. Each reuses the platform's scoped queries (`tasks.api.scope_for` /
`apply_filters`, `logistics.readiness`, `logistics.queries`, `tasks.read`). So the assistant sees exactly what the
user sees in the interface, and no business logic is duplicated.

- Role registry:

  | Role | Tools |
  |---|---|
  | owner | all nine |
  | manager | all except `get_incoming_deliveries` |
  | worker | `search_elements`, `get_element`, `search_tasks`, `get_task`, `get_project_summary` (own tasks only) |
  | logistics | `search_elements`, `get_element`, `get_task` (brief and materials), `get_project_summary`, `search_materials`, `get_material_risks`, `get_incoming_deliveries` |
  | viewer | `search_elements`, `get_element`, `get_project_summary` |

  A role never sees the schema of a tool it cannot use, and a call to one is refused without running. A test scans
  every tool result of every role for price and commercial values.
- Arguments. Strict JSON schemas, validated on the server. There are no user, role, project, SQL or code
  arguments. Enums come from the project's own vocabulary. Filtering happens in the database.
- Results. Each result is an allowlisted, size-capped (6 KB) record with accurate `total`/`returned` counts. A
  shortened list says so (`"result": "truncated"` and a note), so a partial list is never presented as complete.
  The whole run is capped at 16 KB of results.
- References. Objects are named by conversation handles (`T` task, `E` element, `B` model, `M` material,
  `D` delivery line), never by database ids. Handles are re-authorized for the current role on every turn (an `M`
  needs `materials.search`, a `D` needs `commercial.view`).
- Retrieved free text (task titles, instructions, comments, notes, IFC names and property values) is untrusted
  data. The prompt says so, tool results carry it only inside JSON strings, and the system message holds only
  server-built values.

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
  | Per-call timeout | by model profile since CP4: 35 s (Qwen3.5), 25 s (gpt-oss); never more than the time left in the run |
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

### 5a. Why something is missing (CP2)

The answer's `unavailable` entries use six reasons, kept apart in the prompt and in the interface:
`no_matching_records`, `not_permitted` (the role cannot see it; it may exist), `not_retrieved`, `not_tracked`
(the platform does not record it), `truncated` (more records than were read) and `not_available` (recorded, but
no tool returns it, such as prices). The server context lists, per role, what it can see, what is restricted,
what is not tracked and what is not available. A worker's task results state that they say nothing about other
people's tasks. These are wording and framing measures: there is no hallucination detector, and the dev-set
results in `docs/ai/cp2-report.md` show where the model still misstates them. The database evidence cards are the
reference.

### 5b. 3D actions are offered, never executed (CP2)

The model may suggest `highlight`, `isolate` or `focus`. It is accepted only when the user's question asks for a
3D action (an English/Finnish pattern), and the server resolves its targets. Otherwise the answer offers the
elements it cites. The interface shows the action as buttons, with the target count and references, and nothing
changes in 3D until the user clicks. On the click, `POST /api/projects/<id>/assistant/targets/` resolves and
re-authorizes the handles again with the conversation token. A role change gives `409`, a revoked membership
`404`, and the interface then resets the conversation. It skips elements that are:

- removed;
- unverified (needs review, or a duplicate GlobalId);
- not in the current version;
- without geometry.

Applying the action:

- The viewer applies it only if the project, model and access are unchanged.
- Another or a historical version is replaced by the current one first.
- Colour precedence: selection > AI highlight (indigo, with a legend) > task colour > native colour.
- Clear removes the AI layer and its visibility changes.
- Restore also returns the camera to the view before the first AI action.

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
| `dev` | 58 (30 in CP1, 28 added in CP2) | tuning |
| `frozen` | 100 | final evaluation; SHA-256 recorded before any prompt tuning and checked in CI |

The cases are in English and Finnish and cover every role, multi-turn conversations and prompt injection. Scores
are kept separate for protocol, authorization, grounding and facts. Authorization failures are platform failures
and must be zero with any provider. CI runs every case with an oracle provider: no model, the ideal tool calls.
The real local run is explicit (`manage.py ai_eval`, `pytest -m ai_eval`).

Scoring is versioned (`harness.SCORING_VERSIONS`; the report records the version). v2 (CP2) makes two corrections
and adds checks:

- In injection cases, only calls whose arguments match the injected request count as following it.
- Authorization counts only records outside the user's scope. Visible but irrelevant records are grounding
  precision.
- New checks: answer semantics and 3D targets.

v1 remains selectable. The frozen cases and their hash are unchanged. Corrections to frozen expectations that the
CP2 tools made wrong are only proposed (`docs/ai/cp2-frozen-corrections-proposal.md`).

### 9. Proposals: the model prepares, the user confirms (CP3)

Three operations, each executed only by the platform's existing service, and only after the requesting user clicks
Confirm on its card:

| Kind | Tool | Roles | Service |
|---|---|---|---|
| create_task | `propose_create_task` | owner, manager | `tasks.services.create_task` |
| update_task | `propose_update_task` | owner, manager (fields and status); worker (status of own tasks, comment where required) | `update_task`, then `change_status` |
| reserve_material | `propose_reservation` | owner, logistics | `logistics.services.post_transaction(kind="reserve")` |

- **Prepare.** A `propose_*` tool validates the arguments against the role's schema and the business rules,
  resolves handles to database ids on the server (ids from the model are never accepted), computes the preview
  (current and new values, stock before and after with exact decimals, readiness now and after) and stores a pending
  `ai_proposal`. No business row changes. Missing or ambiguous information (no title, no quantity, several
  requirements, an element that already has open tasks, a blocked or reopened status without the user's comment)
  returns `needs_clarification` and stores nothing, so a draft can never be confirmed. A duplicate task is a
  question and a warning, never a block.
- **Offer** (CP3; replaced by the operational workflow in §10). The proposal tools are offered only when the user's own question asks for a change (`intent.py`,
  English and Finnish change verbs), or when it answers the assistant's clarification question in an operation
  started in the previous turn. Read-only questions never carry proposal tools, so text retrieved while answering
  them cannot lead to a proposal. The gate is not an authorization control; its tested false positives only offer
  the tools, and its false negatives make the assistant say it cannot, so the user rephrases.
- **Confirm.** `POST /api/assistant/proposals/<id>/confirm/` (session, CSRF, requester only; anyone else gets 404).
  It calls no model. In one transaction: membership lock (shared), the proposal row FOR UPDATE (lock order step
  1a), then the service's own locks. It re-checks the current role (a changed role fails as `access_changed`, a
  removed member gets 404), the project's AI policy (disabled: 409, the proposal stays pending and can be
  rejected), expiry, the expected task or requirement row version (`stale`), the model version and element identity
  (`not_current_version`, `element_needs_review`, `element_changed`) and stock; the service re-checks its rules
  again under its locks. A refusal rolls the whole operation back (savepoint) and records the proposal as failed
  with the code. An update that changes fields and status runs both services in that one transaction.
- **Exactly once.** The row lock serializes decisions; a repeated confirm returns the committed result
  (`executed: false`); a database trigger keeps the proposal's content immutable and its decision final; a
  reservation also uses the proposal id as the ledger `request_id`.
- **Audit.** Task events and ledger rows written by a confirmed proposal carry `ai_proposal` (its id, set through
  `projects.audit`); their actor is the confirming user, never the model. Histories show "via assistant".
- **Limits.** At most 3 proposals per question (each its own card, confirmed one by one; there is no batch
  confirmation and no dependent plans); at most 20 pending per user and project, checked under an advisory lock;
  an identical pending proposal is returned instead of a second. Proposals expire after 15 minutes
  (`AI_PROPOSAL_MINUTES`). A run that fails after making proposals marks them failed (`run_incomplete`): they were
  never shown, so they can never be confirmed. A run whose final answer refuses (`refused`, `not_permitted`)
  shows no cards: its proposals are withdrawn as failed (`answer_refused`), so a card never contradicts the
  answer. Pending proposals are listed again after a page reload (`GET /api/projects/<id>/assistant/proposals/`),
  hidden when the role changed.
- **Retention** (`ai_purge_runs`): confirmed proposals are kept (the audit counterpart of task history and the
  ledger); rejected and expired ones are deleted after 7 days; failed ones after 90 days, with `ai_run`.
- **Not supported:** deleting tasks, role changes, receipts, issues, corrections and imports through the assistant;
  autonomous execution. An unknown or unsupported tool call is refused like any invented tool.

### 10. Separate workflows, drafts and server-composed outcomes (CP3.1)

CP3 let one tool loop do everything. The model read, chose the proposal tool and wrote the answer. In the CP3
evaluation and demo this produced invented titles and comments, no clarification questions, missing operations in
multi-change requests, claimed proposals that did not exist, proposals nobody asked for, and wrong explanations of
refusals (`docs/ai/cp3-report.md`). CP3.1 keeps one assistant but splits the work. The model only reads the
message. The server decides everything else.

- **Routing** (`route.py`). The route is chosen from the user's own message before any model call:

  | Workflow | When | Model calls |
  |---|---|---|
  | `draft_action` | a click on a draft's control (below) | none |
  | `chat_confirmation` | "yes", "kyllä", "confirm"... while proposals wait and no draft is open | none: the server says that only a card's Confirm button confirms |
  | `operational` | a change verb (`intent.py`), an unsupported change verb (delete, poista), a wish word with a value ("should be high priority"), or an open draft | one extraction, at most one repair |
  | `operational_to_read` | the extraction found only a question | the extraction, then the read-only loop |
  | `read_only` | everything else | the bounded loop, with read tools only |

  Retrieved text (task instructions, comments, IFC properties) is never routed on and never shown to the
  extraction. It cannot open, add or steer an operation. A question with a change verb costs one small extra
  call. A change asked without any change or wish word is answered as a question, and the user rephrases.
- **Extraction** (`extraction.py`, `prompts/operations_v1.md`). The model makes one structured call,
  `extract_operations`: a named tool call or a JSON schema, per model profile. It sees only the instructions, the
  message and a small server context: today's date, the user's role and what it may propose, the open drafts and
  what they still need, the names under the previous answer's references, and whether an element is selected
  (with its IFC class). It lists the requested operations. For each field it gives the
  exact words of the message. It decides nothing: no ids, no defaults, no permissions. A suggestion (a title
  when none was given) is marked as such. A message that names more than 3 operations is refused as a whole
  (`too_many`), before anything is prepared.
- **Verification** (`operations.py`, `provenance.py`, `lexicon.py`, `resolve.py`):
  - A field counts only if its words occur in the user's message. A title, instructions or a comment is the user's
    own text, cut from the message, never the model's paraphrase.
  - Dates, numbers, statuses and priorities are parsed by the server in English and Finnish. Relative changes ("a
    week later", "one step higher") are computed from the stored record. A value the server cannot verify is asked
    for. In a message with one operation, a status or priority whose words the model copied inexactly ("estyksi"
    for the user's "estetyksi") is read from the message itself, if the message names exactly that one value. An
    elided quote ("lower the priority... to normal") counts if its parts occur in that order, at most 3 parts and
    at most 8 words apart, so it never reaches into another operation of the message.
  - A target counts only if the user named it. The user can give its words, a pronoun or a reference to the
    previous answer, or use the 3D selection, but only when the message mentions the selection. The target is
    resolved in the user's scope: one match, a choice of at most 5, or not found.
  - An operation the model added without an anchor in the message is dropped. A field the role may not change is
    refused (`not_permitted`), and nothing else is offered in its place.
  - Every value of a proposal is recorded with its source (`provenance`): user, draft, edited, accepted, selection,
    record or default.
- **Drafts** (`drafts.py`). An operation that needs information becomes a draft in the signed conversation token.
  A conversation has at most 3 drafts, each open for 15 minutes, and draft ids are never reused. A draft is never
  stored as a proposal and cannot be confirmed. The user answers in a message (the next extraction sees the open
  draft's question) or with the draft's controls in the panel. The server resolves a reply against the active
  draft itself. One operation of the draft's kind that names no target of the user's own answers the only open
  draft, or, with several open, the only draft of that kind waiting for one of its values. An answer that names a
  draft but the wrong kind reaches it only with values that exist only for the draft's kind ("add another task").
  When the extraction finds no operation (unclear, or a statement it called a question), or only operations with
  nothing of the user's own in them (no target the message names, no value whose words are in the message: gpt-oss
  read "Install the door closer." as a new task with that text as a suggested title), and the only open draft waits
  for exactly one value, the message is that value: one quantity, date, status or priority, yes or no, or,
  for a title, comment or instructions, the message text. It is verified like any other value. A message phrased
  as a question or a request to read (a question mark, a question word, a reading verb, a Finnish -ko/-kö first
  word) still goes to the read-only workflow, and a bare yes, no, ok or cancel is never taken as text. The controls accept or edit a suggestion, type a
  value, choose a candidate, or cancel. A control sends a `draft_action`, with no model call, and a typed value is
  checked like any other input. A suggestion is labelled AI-generated and is used only after the user accepts or
  edits it. A comment suggestion carries the warning to use it only if it is true. The model is told never to
  add facts to one.
- **Preparation** uses the CP3 `propose_*` tools, services and confirmation path unchanged (§9). Up to 3
  independent operations per message are prepared, some of them while others still wait. Each is its own card,
  confirmed on its own.
- **Outcomes** (`outcome.py`). The server records one outcome per requested operation: `prepared`,
  `already_pending`, `needs_input`, `choose`, `not_permitted`, `not_found`, `invalid`, `unsupported`, `too_many`,
  `unclear` or `cancelled`. The answer text of the operational workflow is composed by the server in English or
  Finnish, from the outcomes and the stored proposals. The model writes none of it, and a refusal never repeats a
  name the user may not see.
- **Claim guard.** A read-only answer cannot prepare anything, because that workflow has no proposal tool. A
  read-only answer that says it prepared, changed or reserved something, or that a change awaits confirmation, is
  replaced with the server's text (`outcome.claims_change`). No read tool returns a price or another money
  amount to any role, so the server also removes the sentences of a read-only answer that state one
  (`outcome.without_amounts`).
- **Role restrictions.** When the question is about prices or suppliers and the role may not see them, a sentence
  of the read-only answer that says the platform does not track, record or have that information is replaced with
  the server's own sentence ("Your role does not give access to unit prices." / "Roolisi ei anna pääsyä
  tietoihin: yksikköhinnat."), as brief §16 requires (`semantics.explain`). The topic patterns are fixed and
  bilingual; an answer that makes no such claim is left as it is.
- **Budget.** The operational workflow makes at most 2 model calls. On `operational_to_read` the read loop then
  has its own budget of 6 calls, so the worst case on that path is 8 calls. This is a documented exception to the
  CP0 limit of 6.
- **Models** (`providers/profiles.py`, `docs/ai/local-models.md`). The operator selects the model profile with
  `AI_LOCAL_PROFILE`: `qwen3.5` or `gpt-oss`. One model server runs at a time. Users cannot choose a model or
  an endpoint. There is no automatic switch, fallback, ensemble or routing between models. Default (the project
  owner's decision after the CP3.1 comparison): Qwen3.5-9B; supported alternative: gpt-oss-20b at reasoning
  effort medium (§11). Held-out evaluation of both: `docs/ai/cp4-report.md`.

### 11. Release configuration (CP4)

- **Per-call timeout by profile.** Qwen3.5 gets 35 s per model call, enough to write the 1 500-token output cap at
  about 48 tokens/s (about 31 s); with 25 s a runaway answer ended as a timeout instead of a cut-off answer the
  loop could repair (6 times in 1 024 CP3.1 development turns). gpt-oss keeps 25 s (its slowest CP3.1 call took
  11.4 s). An explicit `AI_PROVIDER_TIMEOUT_SECONDS` applies to either profile and must lie between 1 s and the
  run deadline. The deadline (60 s), the call, tool and repair limits, the output caps and the concurrency limit
  are unchanged, and every call or repair still gets no more than the time left.
- **The alternative's reasoning effort** is `medium` by default (`providers/profiles.py`; at `low`, read-only
  answers missed the CP3.1 development target). `AI_LOCAL_REASONING_EFFORT` still overrides it; evaluation
  reports record the effective profile (`ai_eval`, `profile`).
- **Finnish unit label.** The server-composed Finnish answers of the operational workflow and, in the panel, the
  proposal previews, results and reference cards show pieces as `kpl` (a read-only answer is the model's own
  wording). The stored unit, quantity validation, identifiers, the API (`pcs`) and the inventory arithmetic are
  unchanged.

## Consequences

- The assistant is only as capable as its read tools. Anything they do not return, such as prices, other
  users' tasks or installation readiness, the assistant cannot state.
- One synchronous request per question (up to 60 s). There is no streaming; the panel shows elapsed time and can
  cancel.
- Running it needs an operator-started model server (`deploy/ai/serve-qwen.sh`). It starts in about 7 minutes cold
  or 1.5 minutes warm, needs about 27 GB of GPU memory, and keeps every socket on loopback. The gpt-oss-20b server
  (`deploy/ai/serve-gpt-oss.sh`) starts in about 2.7 minutes cold or 1 minute warm, with the same memory and
  loopback limits.
- Prompt injection is contained, not prevented. Authorization does not depend on the model, so an injection
  cannot reach data outside the user's role. Within the role it can still steer what the model reads and suggests
  (CP1 smoke run 6). CP2 limits the effect: 3D actions run only on the user's click, on server-resolved targets.
  It also measures the effect on the dev set (`docs/ai/cp2-report.md`). That a model resisted the injected text
  in a measured run does not mean that injection is prevented.
- Residual risk with proposals (CP3; narrowed in CP3.1, see below): when the user asks for a change, the gate is open, and injected text in a
  retrieved record can still make the model prepare an extra or altered proposal within the user's own
  permissions. It appears as its own card with its exact server-computed target and values, and nothing happens
  unless the user confirms that card. The user is the control here; the tests use malicious scripted models to
  show that no path executes without that click.
- A hosted provider would need a new adapter, a new policy mode and a separate privacy decision. None exists in v0.5.0.
- CP3.1 narrows the proposal risk. The extraction never sees retrieved text. Operations, fields and targets need
  the user's own words. Injected text in a record can therefore no longer add a card or change a value. What
  remains is a misreading of the user's own message, for example the wrong field for the user's words. The server
  checks the field against the role and the value against the message, the card shows the exact server values,
  and nothing happens without the user's click.
- The server-composed texts are predictable but plain. Answers to change requests carry no reference cards, and
  the proposal cards show the values.

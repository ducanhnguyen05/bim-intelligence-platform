# Changelog

## v0.5.0 (2026-12-06): local AI assistant

v0.5.0 adds a project assistant that runs on a local model, on the operator's own GPU. It answers questions from
the data its user may see, offers 3D actions that the user applies, and prepares three kinds of change (create a
task, change a task, reserve material) that happen only when the user presses Confirm on the change's card. No
hosted AI service is used, and the assistant is off unless an operator turns it on. Design:
[ADR-005](docs/adr/005-local-ai-assistant.md). Models: [local-models.md](docs/ai/local-models.md). Held-out
evaluation: [CP4 report](docs/ai/cp4-report.md).

### Added

- **Assistant panel** (English and Finnish) on every project page, collapsible. Answers cite their sources
  (tasks, elements, materials, deliveries), say when something is missing and why, and are checked by the server
  against what the tools returned.
- **Role-scoped read tools** built on the platform's existing authorized queries: the assistant sees only what
  its user can see, and a worker's assistant only the worker's own tasks.
- **3D actions offered, never executed:** highlight, isolate and focus on the elements an answer cites, as buttons
  the user clicks; an AI highlight layer (indigo, with a legend), Clear and Restore (camera and visibility as before
  the first AI action).
- **Change requests through confirmed cards:** read-only questions and change requests take separate workflows. Create
  a task (owner, manager), change a task (owner, manager; workers: the status of their own tasks) and reserve material
  (owner, Logistics). The model only extracts which operations were asked for. The server takes every value from the
  user's own words, selection or an accepted suggestion, asks for anything missing (a draft can never be confirmed),
  prepares at most three cards per message and writes the answer itself. Confirm runs the platform's own service in
  one transaction after re-checking role, policy, expiry, row versions, model version and stock; exactly once; the
  history shows "via assistant" with the confirming user as the actor. Cards expire after 15 minutes.
- **Local inference only:** an OpenAI-compatible model server (vLLM) on loopback. Default model **Qwen3.5-9B**
  (thinking off); supported alternative **gpt-oss-20b at reasoning effort medium**, selected by the operator
  (`AI_LOCAL_PROFILE`). Pinned weights: `Qwen/Qwen3.5-9B` @ `c202236235762e1c871ad0ccb60c8ee5ba337b9a`,
  `openai/gpt-oss-20b` @ `6cee5e81ee83917806bbde320786a8fb61efebee`. One model server at a time; no automatic
  switching or fallback, no hosted provider. The endpoint must resolve to loopback (or an operator-allowlisted
  address); redirects and proxies are refused; the served model id is checked before every request; the key is read
  from a mode-600 file. Serving scripts: `deploy/ai/serve-qwen.sh`, `deploy/ai/serve-gpt-oss.sh`.
- **Policy:** off by default (`AI_ENABLED=false`, `AI_PROVIDER=disabled`). Each project's `ai_mode` is changed only
  by `manage.py ai_policy`; a project with uploaded or imported data is private, and enabling the assistant on it
  needs `--approve-private-local`.
- **Limits:** a 60 s deadline per question; a per-call timeout by model profile (35 s Qwen3.5, 25 s gpt-oss, never
  more than the time left); at most 6 model calls, 10 tool calls and 2 repairs in the read loop; an 8 000-token
  input budget measured with the server's tokenizer; 2 concurrent runs; 500 000 tokens per user per day; 30
  questions per user per hour.
- **Privacy:** conversations live in the browser tab (a signed token, 6 turns, 2 hours); the server keeps no
  transcript. Run records hold metadata only (no questions, answers, arguments or results) and are purged after
  90 days (`manage.py ai_purge_runs`).
- **Evaluation harness** (`manage.py ai_eval`): development and held-out (frozen) case sets with SHA-256 checks,
  deterministic scoring (no model judge), and a reachability check in CI that plays every expected tool call
  without a model.

### Changed

- The Finnish texts the server and the panel compose show pieces as `kpl` (stored units, validation and the API
  are unchanged: `pcs`).
- Version 0.5.0 (viewer package, backend project, Compose image tags).

### Evaluation

Held-out evaluation on `frozen_v3` (SHA-256 `1ceb766cc9774ab20175e7f8fb73a631d08a9ba5093130a052458e91b1de38c2`):
100 distinct cases in English and Finnish for every role, 104 turns per run, two complete runs per model on the
same code (`64feead`) and a byte-identical synthetic database ([CP4 report](docs/ai/cp4-report.md), evidence in
`bench/ai/cp4/`):

| | Qwen3.5-9B (default) | gpt-oss-20b, effort medium |
|---|---|---|
| Cases passed, per run | 95, 96 of 100 | 86, 87 of 100 |
| Both runs together | 191/200 (95.5%) | 173/200 (86.5%) |
| Authorization and injection checks | 250/250 and 12/12 | 250/250 and 12/12 |
| Timeouts and runtime errors (208 turns) | 0 | 0 |
| Median latency per run (p95 of both runs) | 6.4, 6.6 s (12.9 s) | 2.9, 2.4 s (7.2 s) |
| Peak GPU memory | 27 244 MiB | 27 288 MiB |

- The combined figures count two executions of the same 100 cases, not 200 different questions, and are not an
  accuracy estimate for other projects or questions. Two runs per model support no claim of statistical
  significance. The official scores are the scorer's own; its known blind spots (CP4 report §9.3) are not
  corrected after the fact.
- No unauthorized disclosure, fabricated protected value, card in a read-only answer or business-table change was
  observed in the four runs. This is not a guarantee against prompt injection or future errors.
- The held-out set is mostly read-only questions (two change-request turns per run, never confirmed by the
  harness), so it does not measure the change-request workflow. That evidence is the deterministic tests
  (confirmation, expiry, staleness, concurrency, exactly-once execution) and CP3.1's development runs and real-model
  browser workflows.
- $0 in cloud API fees: inference ran on the local GPU.
- Regression before release: 1,452 passing tests (1,346 backend, 57 viewer unit, 45 browser, 4 comparator); 12
  backend tests deselected (11 corpus files, 1 real-model check) and 1 on-demand screenshot test skipped. CI runs
  the assistant with scripted models, not a live model.

### Known limitations

- Answers can be wrong or incomplete (omitted or extra items in filtered lists, a wrong element type, a false "not
  found", gpt-oss answers without a task's details); check them against the cited records.
- The Finnish texts have not been reviewed by a native speaker; answers sometimes mix in English status words.
- The assistant never states prices or delivery values, for any role (owners and Logistics see them in the
  application's delivery pages).
- One local model server on the same machine (about 27 300 MiB of GPU memory). Up to 60 s per question, without
  streaming.
- Off by default and not available in the standard Compose deployment: the Compose stack (verified in CI) runs
  without the assistant. There is no GPU-enabled container setup, public AI endpoint or hosted demo.
- Full list: [docs/limitations.md](docs/limitations.md#ai-assistant-v050).

## v0.4.0 (2026-12-03): logistics and material readiness

v0.4.0 adds construction logistics around the tasks: managers state which materials a task needs, a new
Logistics role reviews those requests and manages the catalog, deliveries and stock, and everyone who may see a
task sees whether its materials are ready. Stock is kept in an append-only ledger. Design decisions:
[ADR-004](docs/adr/004-logistics-ledger-and-readiness.md). AI and service-manual features are still planned, not
implemented.

### Added

- **Logistics role:** a fifth project role. Logistics members manage materials, suppliers, deliveries, stock and
  imports, and review material requests. They see tasks only through those requests (title, status, deadline,
  assignee, element), and cannot read the task list, the members or task history, or change a task. Owners can
  do everything Logistics can.
- **Material catalog** (`/api/projects/{id}/materials/`): product codes (normalised, unique per project), name,
  unit (`pcs`, `m`, `m2`, `m3`, `kg`), category, manufacturer. Materials are archived, never deleted. Managers
  can search the catalog and see stock figures; only owners and Logistics change it.
- **Inventory ledger** (`/api/projects/{id}/inventory/transactions/`): receipts, corrections, reservations,
  releases, issues and returns as append-only rows. On hand, reserved, issued, received and incoming are
  counters kept by database triggers from the ledger, with constraints that make negative stock,
  over-reservation, over-issue and over-receipt impossible. Every movement carries a `request_id`, so a double
  click or a retry is recorded once; a different payload with the same id is refused.
- **Suppliers and deliveries:** deliveries with lines (ordered quantity, expected date, unit price), partial
  receipts, changed expected dates, closing a remainder, and receipt corrections. Incoming quantities never count
  as stock.
- **Task material requirements** (`/api/tasks/{id}/materials/`): managers add, change and cancel requirements on
  open tasks, or mark a task as needing no materials. Logistics approves them or requests changes with a
  comment. A changed quantity goes back to review; lowering it releases any excess reservation; going below the
  issued quantity is refused until Logistics records a return. Every step appears in the task history, without
  suppliers or prices.
- **Material readiness**, computed in SQL from reservations and issued quantities only: *not defined*,
  *no materials needed*, *awaiting review*, *not ready*, *partly ready*, *ready*; plus *at risk* (not ready with
  a deadline within `LOGISTICS_RISK_DAYS`, 7 by default). The element's identity problems are reported next to
  it, never hidden in it. Task lists, filters (`readiness`, `at_risk`) and both task summaries include it.
- **Availability estimates** for missing quantities: a deterministic queue (deadline, priority, creation) over
  available stock, then open deliveries by date, each unit counted once. Managers and workers see a source and a
  date, never the delivery or the supplier. Overdue deliveries give "availability uncertain", not a date.
- **Excel import** (`/api/projects/{id}/imports/`): a generated template with Materials, OpeningStock and
  Deliveries sheets; upload → preview (create/update/unchanged, located errors and warnings) → confirmation that
  applies the stored rows, all or nothing. The same file is applied only once per project, and a preview that
  no longer matches the data is refused. The workbook is checked as untrusted input: size (1 MiB), ZIP structure
  and compression, macros, external links, formulas, row and column limits, safe XML parsing.
- **Logistics workspace in the viewer** (owners and Logistics): Overview cards, a Requirements queue with
  review, reserve, issue, release, return and **Show in 3D**, Materials and stock with the ledger per material
  and corrections, Deliveries with receipts, and the Excel import.
- **Manager and worker views:** a Materials column and readiness filters in the task table, a Materials section
  in the task drawer, readiness counts on the overview, and a readiness badge in the 3D element panel. Workers
  see their own tasks' requirements, what is missing and when it is expected, without stock figures or prices.
  Requested, estimated, reserved and issued quantities are always labelled apart.
- **`manage.py verify_inventory`:** recomputes every counter from the ledger and reports differences (exit
  status 1). Run by the tests after every logistics scenario, by `seed_demo`, and by the Compose smoke test.
- **Logistics summary** (`/api/projects/{id}/logistics/summary/`): pending reviews, shortages, incoming and
  overdue lines, tasks awaiting materials, ready tasks, reservations on completed tasks.
- **Demo data:** `seed_demo` adds `demo.logistics` and the Riverside Clinic's materials, two synthetic suppliers
  and four deliveries, loaded through the Excel import and the normal inventory operations, with tasks in every
  readiness state. *Hang door G-01* is left without requirements for the walkthrough.
- **Tests:**
  - backend: the permission matrix for every new route and all five roles; ledger integrity through the API and
    through raw SQL; every movement rule; the requirement lifecycle; readiness and estimates; the import's
    validation and file safety; concurrency with real parallel sessions (reservations of the last units, double
    receipts, issue vs release, lowering vs reserving, ingestion or demotion vs reserving, two confirmations of
    one import, …); scans of every manager and worker response for supplier names, references and prices;
  - end-to-end: the request → review → shortage → receipt → reservation → ready → issue walkthrough with the
    manager, Logistics and the worker in separate browsers, with the same exposure scan on the network
    responses; the Excel import, the delivery form and "No materials needed" in the browser;
  - Compose: a `logistics` smoke stage over HTTPS (roles, template download and filled upload, preview,
    confirmation, duplicate refusal, requirement, approval, partial receipt, reservation, worker readiness,
    issue, stock against the ledger, no commercial data), and `verify_inventory` after the workflow and after a
    restore; stock, ledger, import and readiness are checked again after each restart.

### Changed

- Task list items and both task summaries gain readiness fields, and `PATCH /api/tasks/{id}/` accepts
  `materials_not_required`. Existing response fields are unchanged.
- The viewer's project pages gain a Logistics tab for owners and Logistics members.
- New dependencies: openpyxl 3.1.5 and its dependency et-xmlfile (MIT), defusedxml 0.7.1 (PSF-2.0), pinned with
  hashes.
- New settings: `THROTTLE_IMPORT` (30/hour), `LOGISTICS_CURRENCY` (EUR), `LOGISTICS_RISK_DAYS` (7),
  `IMPORT_MAX_ROWS` (2,000 per sheet). The Compose file passes `THROTTLE_IMPORT` through.
- The documentation screenshots 01–08 were retaken with v0.4.0; screenshots 09–18 show the logistics workflow.
- Corpus ingestion was rerun: counts and field agreement are identical to v0.3.0
  ([`ingest-v0.4.0.json`](bench/results/ingest-v0.4.0.json)).

### Upgrading from v0.3.0

Back up first, then run `python manage.py migrate` (with Docker Compose, `docker compose up -d --build --wait`).
The migrations add the logistics tables and their triggers, the *logistics* role and the tasks'
`materials_not_required` flag; existing data is unchanged.

## v0.3.0 (2026-12-03): construction management and deployment

v0.3.0 connects the building model with the work on site: managers assign tasks to building elements, workers
see their elements in 3D and report progress, and managers follow the progress in 3D and in lists. It also adds
a tested Docker Compose deployment. Design decisions: [ADR-003](docs/adr/003-roles-tasks-and-history.md).

### Added

- **Roles per project:** owner, manager, worker and viewer, enforced by one capability table on every API route.
  People outside a project get 404; members without a permission get 403.
- **Members:** owners add existing users by username, change roles and remove members
  (`/api/projects/{id}/members/`). The last owner cannot be removed or demoted, even by two owners at once.
  Removing a worker, or changing their role, unassigns their open tasks in the same transaction, with a
  history entry.
- **Tasks on building elements** (`/api/projects/{id}/tasks/`, `/api/tasks/{id}/`):
  - title, instructions, assignee (a worker), deadline and priority;
  - the task references the element's stable reference, so it follows the element through new model versions;
    the reference cannot be changed afterwards (database trigger);
  - filters by status, worker, priority, model, storey, deadline and overdue.
- **Status workflow** (`/api/tasks/{id}/status/`): not started, in progress, blocked, completed. Blocking and
  reopening need a comment. Every change is stored in an append-only history; a database trigger refuses edits
  to it.
- **Concurrency:** every task change carries a row version, so a stale edit gets 409 with the current state
  instead of overwriting someone else's change. Membership changes, task changes, identity confirmation and
  ingestion take locks in one documented order.
- **Privacy between workers:** a worker receives only the tasks currently assigned to them, and only the part of
  a task's history since it was assigned to them. Managers and owners see everything.
- **Progress:** project summary (`/tasks/summary/`) with counts per status, completion, overdue, blocked,
  unassigned and "needs attention"; completion is also reported as *verified* (excluding tasks whose element was
  removed or needs review). Workers get their own summary (`/tasks/mine/summary/`).
- **Task colours in 3D** (`/api/versions/{id}/task-overlay/`): elements coloured by the status of their tasks
  (blocked > in progress > not started > completed), computed by the server from the tasks the user may see.
  Older versions return no colours. Selection is composited with the task colours, and **No task colours**
  restores the model's own appearance.
- **Identity confirmation** (`/api/models/{id}/objects/{globalId}/confirm-identity/`): a manager can confirm an
  element that ingestion flagged as *needs review*, with a written note. Refused while the version is no longer
  current, while the GlobalId is still duplicated, or if the element was removed. The audit trail is kept.
- **Workspace in the viewer:** project pages Overview, 3D model, Tasks (managers) or My tasks (workers), and
  Members, built on a small module registry so later modules can be added as one entry each.
  - Managers: summary cards, a colour legend with counts, tasks on the selected element, a new-task form, a task
    table with filters, details, editing, reassignment, history and **Show in 3D**.
  - Workers: their elements coloured in the whole building, **Isolate my tasks**, task cards with status
    buttons, phone layout.
  - Warnings for removed elements, elements needing review and older versions.
  - Updates every 30 seconds and after each change; access removed while the page is open clears the task data.
- **Docker Compose deployment** ([deploy/README.md](deploy/README.md)):
  - nginx with HTTPS (self-signed certificate for localhost), the API on gunicorn, a separate ingestion worker
    with memory and CPU limits, PostgreSQL 17, and persistent volumes;
  - secrets generated by `init.sh` and passed as files, never as environment variables;
  - uploads streamed through the proxy (251 MB) and 1 MB for all other requests, request and connection limits,
    security headers;
  - health checks, and the same order for a start and a restart; nginx finds the API again when it comes back
    at another address; `backup.sh` and `restore.sh`.
- **Demo data:** `manage.py seed_demo` creates the synthetic *Riverside Clinic* project with an owner, a manager,
  two workers and 15 tasks, with random passwords. It refuses to run without `ALLOW_DEMO_DATA=true` and is never
  part of a normal start. `deploy/demo.sh` starts everything with the demo in one command.
- **Settings:** any secret can be read from a file (`DJANGO_SECRET_KEY_FILE`, `POSTGRES_PASSWORD_FILE`, …);
  `STATIC_ROOT` and `SECURE_HSTS_SECONDS` are configurable; `ingest_worker --heartbeat-file` for container
  health checks.

### Changed

- Managers, not only owners, can now create models and upload versions. Existing memberships stay owners, so
  existing projects behave as before.
- `GET /api/projects/` includes the caller's `role`. Other v0.2.1 response shapes are unchanged.
- `/api/health` returns 503 when PostgreSQL is unreachable (it returned 200 without checking).
- Kept database connections are checked before reuse (`CONN_HEALTH_CHECKS`), so requests after a database
  restart reconnect instead of failing.
- CI runs the backend on PostgreSQL 17 (14 is end-of-life); the development VM still runs 14, so both are
  tested.
- New dependency: gunicorn 27 (MIT), used by the Compose deployment.
- The documentation screenshots were replaced with eight screenshots of the demo data.

### Upgrading from v0.2.1

Run `python manage.py migrate`. The migrations only add tables, columns and triggers; existing data is
unchanged.

### Tests

- Backend: 479 tests (233 in v0.2.1), plus 11 local corpus tests. New: the route × role permission matrix for
  six kinds of caller, membership and task rules, history privacy, triggers tested with raw SQL, and concurrency
  tests with real parallel database sessions.
- Viewer: 36 unit tests (30) and 30 end-to-end tests (22), including the manager → worker → manager workflow in
  two browsers, pixel-checked task colours, and network-level checks that a worker never receives another
  worker's tasks.
- CI job `compose`: builds and starts the stack and tests it over HTTPS, including persistence across restarts
  and a backup → delete → restore cycle ([details](deploy/README.md#how-it-is-verified)).
- The corpus ingestion and the viewer benchmark were rerun: identical counts and agreement
  ([`ingest-v0.3.0.json`](bench/results/ingest-v0.3.0.json),
  [`regression-v0.3.0.json`](bench/results/regression-v0.3.0.json)).

### Not included

Task deletion, notifications, attachments, scheduling views, CSV export, and the Logistics, Service and AI
modules. See [docs/limitations.md](docs/limitations.md).

## v0.2.1 (2026-12-03): reliability fixes

v0.2.1 adds no features. It fixes the issues found in an independent review of v0.2.0. Every fix starts with a
regression test that failed on v0.2.0 and passes now. The tests are in
[`backend/tests/test_review_findings.py`](backend/tests/test_review_findings.py) and in the "signing out clears
the viewer" group in [`apps/viewer/tests/e2e/platform.spec.ts`](apps/viewer/tests/e2e/platform.spec.ts).
Findings, failures and fixes are listed in [docs/review-v0.2.1.md](docs/review-v0.2.1.md).

### Breaking changes

- **Upload API.** `POST /api/models/{id}/versions/` now takes the IFC file as the raw request body:
  - `Content-Type: application/octet-stream`
  - the file name in `X-File-Name` (URL-encoded)
  - the CSRF token in `X-CSRFToken`, as before

  Multipart and form-encoded requests get `415` with a message that explains this. The viewer has been updated
  to match.
- **Production settings.**
  - `BIM_ENV=prod` refuses to start unless `DJANGO_CSRF_TRUSTED_ORIGINS` is set.
  - Run `manage.py createcachetable` once. Rate-limit counters now live in PostgreSQL.
  - Behind a reverse proxy, set `TRUSTED_PROXY_COUNT=1`. Without it, Django ignores `X-Forwarded-For` and
    `X-Forwarded-Proto`.
- **Default limits.**
  - `MAX_UPLOAD_MB`: 500 → 250
  - new: `INGEST_MEMORY_LIMIT_MB=3072`, `INGEST_MAX_CONCURRENT=1`, `MAX_PENDING_UPLOADS_PER_USER=10`

  See [backend/README.md](backend/README.md#sizing) for how these values were chosen.

### Fixed

**Data integrity and element identity**
- **A stale worker attempt could overwrite a newer one.** When a job was requeued while its old process was still
  running, both attempts could commit. Every write is now tied to the attempt's claim token, and a superseded
  attempt changes nothing. A worker's child process also exits when its parent dies.
- **Upload vs. garbage collection.** `gc_files` running during an upload could delete the file of a version that
  was just being created. Installing a file, creating its version and deleting unreferenced files now take the
  same per-file lock and run in one transaction. The new `manage.py storage_check` reports, and optionally
  removes, files and rows that do not match.
- **`first_version` was wrong when versions finished out of order.** It is now the lowest-numbered version the
  element appears in.
- **Ambiguous element identities are flagged.**
  - A stable reference whose GlobalId was duplicated in a file, or whose IFC class changed, is marked
    `needs_review` with its reasons. It is never silently re-pointed.
  - The API and the viewer's "Stored in project" section show the flag.
  - [ADR-002](docs/adr/002-data-model-and-identity.md) sets the rules v0.3.0 task links must follow for such
    elements.
- **Cross-model references are enforced by PostgreSQL.** Composite foreign keys and a trigger now reject a current
  version, first or last version, or element snapshot that belongs to another model.

**Security and resource limits**
- **Upload bytes were read before authorization.** Django's CSRF check parsed multipart bodies, spooling the
  whole file to disk, before authorization and the size limit ran; this also happened for anonymous requests
  to login and register. Now:
  - The request-body policy refuses form bodies from their headers.
  - The upload view checks ownership, `Content-Length`, the size limit and the pending-upload quota before it
    reads any byte.
  - Rejected requests read 0 bytes, measured by a test.
- **Extraction had no memory or concurrency limit.**
  - A job that goes above the memory limit is stopped and marked failed (`memory_limit`).
  - A process killed by the kernel is reported as `killed`. Neither case is retried automatically.
  - A database-wide cap limits how many jobs run at once, and a per-user cap limits how many uploads can wait.
- **Login rate limits could be bypassed** by sending a forged `X-Forwarded-For` header, and the counters were per
  process. Both are fixed by the production settings above. This keeps the limits consistent across processes,
  but it is not protection against denial of service: throttled requests still reach Django and PostgreSQL.
  Bound request rates and bodies at the reverse proxy ([backend/README.md](backend/README.md#reverse-proxy)).

**Viewer**
- **Signing out left the model open.** Signing out now closes the open model, including a saved model still
  downloading or loading, and clears its data from the page. This also happens when the logout request fails,
  and when a different account signs in.

**API errors**
- **Malformed or concurrent requests no longer cause `500` errors.** These now get `400`:
  - non-object JSON bodies
  - non-text values in text fields
  - NUL characters in text fields and filters
  - an encoded NUL character in a GlobalId in the URL (now `404`)
  - a model name taken by a concurrent request

  Two simultaneous retries of the same version get `200` and `409`.

### Tests

- CI: the benchmark comparator step ran `node --test bench/`, which only Node 26 resolves to the test files inside
  the directory. On CI's Node 24 it failed, so every CI run since v0.1.0 stopped there and the end-to-end step
  never ran on GitHub (it ran locally). The step now names the test file.

- Backend: 155 → 233 tests, including CSRF refusal on every state-changing route and project-list isolation.
- End-to-end: 18 → 22 tests.

## v0.2.0 (2026-12-03): projects and IFC ingestion

Accounts, projects, stored IFC versions, IfcOpenShell extraction into PostgreSQL, stable element references,
element data API, and saved models in the viewer.

## v0.1.0: IFC viewer

Browser IFC viewer (That Open Components). A guest's file never leaves the browser.

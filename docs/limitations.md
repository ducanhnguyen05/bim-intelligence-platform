# Known limitations (v0.5.0, and the v0.6.0 service module in development)

Everything here was observed and measured on the test corpus (`corpus/manifest.json`) or the synthetic demo
models. Viewer numbers are in [viewer-comparison.md](viewer-comparison.md) and
`bench/results/regression-v0.3.0.json`; backend ingestion numbers are in `bench/results/ingest-v0.4.0.json`
(earlier: `ingest-v0.3.0.json`, `ingest-v0.2.1.json`, `ingest-v0.2.0.json`). What v0.2.1 fixed, and what it left
open, is in [review-v0.2.1.md](review-v0.2.1.md). The design of roles and tasks is in
[ADR-003](adr/003-roles-tasks-and-history.md), that of logistics in
[ADR-004](adr/004-logistics-ledger-and-readiness.md), and that of the AI assistant in
[ADR-005](adr/005-local-ai-assistant.md); its held-out evaluation is in [cp4-report.md](ai/cp4-report.md).

## Scope (deliberately not in this version)

- No service manuals; they are a later milestone. The logistics module, service management and the AI assistant are
  limited as described below: [logistics](#logistics), [service](#service-management-v060-in-development),
  [assistant](#ai-assistant-v050).
- Construction management covers tasks on elements, their status and history, and progress. There is no task
  deletion or archiving, no scheduling (dependencies, Gantt), no notifications (email or push), no photos or
  attachments, no time tracking, no bulk assignment and no export (CSV, BCF).
- One model at a time in the viewer; opening a new file or saved version replaces the current one.
- Input is IFC STEP (`.ifc`) only. `.ifczip` is detected and rejected with an "unzip it first" message;
  ifcXML and IFC5 (IFCX) are not supported.
- No measurement, section planes, BCF, clash detection or 2D drawings.

## IFC schemas

| Schema | Status | Evidence |
|---|---|---|
| IFC2X3 | Supported | 5 corpus files (0.4–73 MB): all load, 100 % property agreement with IfcOpenShell |
| IFC4 | Supported | 3 corpus files + the demo model: all load, 100 % property agreement |
| IFC4X3_ADD2 | Loads and renders; **spatial-container gap** (below) | 1 bridge file (33 MB) |
| IFC4X3_RC2 (pre-release) | Viewer: loads and renders; not verified against a reference. Backend: **rejected at upload** (`415`, "Schema IFC4X3_RC2 is not supported") | IfcOpenShell cannot open RC2, so only loading and element coverage are checked |

The backend accepts IFC2X3, IFC4 and IFC4X3 (ADD1/ADD2). Other declared schemas are rejected at upload with a
readable message, so no version is created for a file the worker could not read.

### IFC4X3 spatial container issue

Elements contained in IFC4X3 infrastructure spatial classes such as `IfcRoadPart` show their container as class
`UNKNOWN` with no name. web-ifc 0.0.81, which That Open uses, does not map these classes. This affected 4 % of the sampled
elements in the IFC4X3 bridge file (`viadotto_ifc4x3`). Building classes (`IfcBuildingStorey`, `IfcSpace`, …) are not
affected.

## Data fidelity

- **Values are shown as stored in the file.** Units are not converted or labelled yet: a length of `1850` in a
  millimetre model is shown as `1850`.
- **Missing values are shown as "not present in file"** and are never filled in or guessed.
- **Same-named property sets.** Some exporters (e.g. Revit) attach several sets with the same name to one element.
  The panel shows each set separately under the same title; nothing is merged or dropped.
- **Elements without a 3D body are listed in the tree but not drawn.** Examples measured:
  - Archicad composite walls whose body is in `IfcBuildingElementPart` children (the wall itself has only an
    axis line): 13 walls in `private_a_ifc2x3`.
  - Elements whose openings remove their entire volume: 65 in `schependomlaan_ifc2x3`. IfcOpenShell's geometry
    kernel also produces 0 triangles for them.
- **Openings and type templates are not drawn**, by design: they are not physical objects.
- **Tree lists are capped** at 300 elements per class group; larger groups show "… N more" (they remain selectable in
  the 3D view).

## Engine (That Open Components + Fragments)

- **web-ifc runs single-threaded.** Its multithreaded build fails when bundled by Vite (its pthread worker fails with
  "Cannot use import statement outside a module"), so the page is not cross-origin isolated. Large files load slower
  than they could: 9.3 s for 73 MB in the test environment.
- **Highlighting takes about 95 ms** per click, a round trip to the Fragments worker. Panel data takes ≤ 2 ms.
- The `addAllAttributes/addAllRelations` import mode is **not used**. It shifted data between entities after a read error
  in one test file. The default mode plus explicit class additions is used instead.
- Workarounds we maintain in `apps/viewer/src/engine/thatopen.ts`, each covered by the benchmark:
  - WASM and worker are self-hosted (the library would otherwise download them from unpkg.com).
  - All `IfcElement` subclasses are added to the import allowlist (otherwise e.g. `IfcKerb` is silently dropped).
  - IFC2X3 `IfcDoorStyle` and `IfcWindowStyle` are imported, so their type property sets appear.
  - Element data is fetched level by level (nested relation fetches return thousands of objects).
- Re-run the benchmark after every That Open or web-ifc upgrade.

## Backend: projects, storage and ingestion

- **Roles.** Owner, manager, worker and viewer per project; see [Construction management](#construction-management).
  There are no organisation-wide roles: every project is shared member by member. Any signed-in user can create
  projects.
- **Accounts.** Username and password only. No password reset, e-mail verification or single sign-on.
  Self-registration is on by default only in development (`ALLOW_SIGNUP`).
- **What is extracted.** Every `IfcElement` (openings flagged) and every spatial element. Annotations, grids,
  ports, proxies outside `IfcElement` and relationships other than containment, type, material and property sets
  are not stored. Element relations (connections, voids, assemblies) have no table yet.
- **Containers.** The stored container follows aggregation up to the nearest spatial element (e.g. a wall part's
  parent wall's storey), the same rule as the IfcOpenShell reference. The viewer shows the direct container, so the
  in-app comparison checks the container only where the viewer reports one.
- **Units are stored as in the file**, like the viewer shows them. The model's length unit scale is recorded per
  version (`length_unit_scale`), but values are not converted.
- **Uploads** are sent as the raw request body and streamed to disk once, hashed while uploading. The limit is
  `MAX_UPLOAD_MB` (250 MB by default), and each user may have `MAX_PENDING_UPLOADS_PER_USER` (10) versions
  waiting or processing. Rejected uploads are refused before Django reads any of the body. A reverse proxy in
  front still receives the bytes; bounding them there is the deployment's job ([backend/README.md](../backend/README.md#reverse-proxy)).
  `.ifczip` and ifcXML are rejected. A truncated file (no `END-ISO-10303-21;`) fails in the worker with a
  readable message.
- **Rate limits are not denial-of-service protection.** Login, registration and upload limits are counted in
  PostgreSQL in production, so they hold across server processes, but throttled requests still reach Django and
  the database.
- **Ambiguous element identities are flagged, not resolved automatically.** An element whose GlobalId was
  duplicated in a file or whose IFC class changed carries `needs_review` until a manager confirms it in the
  element panel (with a note, kept in the audit trail). Nothing is merged or transferred automatically.
- **No geometry is cached.** Reopening a saved model downloads the original IFC and converts it in the browser
  again (about 9 s for the 73 MB file).
- **Extraction memory grows with file size**: about 11 × the file + 150 MB (measured: 11.3 s and 0.8 GB peak for
  the 73 MB file, 11,298 elements). A job above `INGEST_MEMORY_LIMIT_MB` (3 GB) is stopped and fails with
  `memory_limit`; it is not retried automatically. Rows are built in memory before the transaction; streaming
  inserts are future work.
- While a job saves its results to the database (the last stage, about 2 s for the 73 MB file), the worker's
  memory and timeout checks can pause: its heartbeat update waits for the row lock the job holds until it
  commits. During that window only the address-space limit (`INGEST_ADDRESS_SPACE_LIMIT_MB`) and the
  operating-system limit (`MemoryMax`) still apply.
- **One job at a time by default** (`INGEST_MAX_CONCURRENT=1`, across all workers). There is no fairness between
  users: one user's large files can keep the slot busy while others wait.
- **Re-extraction.** Changing the extractor does not update stored versions; there is no command to re-extract a
  version yet. Retry applies only to failed versions; to re-extract a ready one, upload the file to a new model.
- **Deleting** a project deletes its rows; the stored files stay until `manage.py gc_files` is run.
- **Deployment.** The tested deployment is Docker Compose ([deploy/README.md](../deploy/README.md)). The nginx
  and systemd examples in [backend/README.md](../backend/README.md#production-notes) for a setup without Docker
  are not tested configuration.
- **Development database on the build VM** lives on the container's local disk and is lost if the container is
  reset; uploaded files are on persistent storage. Use `pg_dump` for anything worth keeping.

## Construction management

- **Other users' changes appear after up to 30 seconds.** Open project pages poll every 30 s while the tab is
  visible, and after every change the user makes; **Refresh** updates at once. There are no WebSockets.
- **Tasks cannot be deleted.** A wrong task can be reassigned, edited or completed; it stays in the lists and
  counts, with its history. Deleting a project deletes its tasks.
- **One assignee per task, and only workers.** Owners and managers cannot be assignees. Several people working
  on one element need one task each.
- **Members are added by exact username.** There are no invitations by email and no user search. Answering
  "user not found" tells an owner whether a username exists; the endpoint is throttled. Members can leave a
  project through the API (`DELETE /api/projects/{id}/members/{own id}/`), but the interface has no button for
  it.
- **Task colours are shown on the model's current version only.** An older version shows its elements without
  colours and says so; the 3D model tab always opens the current version. Removed elements cannot be drawn
  (they are not in the current geometry); their tasks are listed with a warning.
- **Elements needing review** (duplicated GlobalId or changed IFC class) get no colour and no new tasks until a
  manager confirms the identity with a written note. Confirmation is refused while the current file still
  duplicates the GlobalId: the file must be fixed and uploaded again.
- **Completion counts tasks, not work.** Every task counts the same, whatever its size or priority. The
  *verified* completion leaves out tasks whose element was removed or needs review.
- **The storey filter** matches the storey name exactly (the field suggests the names in the project).
- **Deadlines are dates** without a time or time zone; a task is overdue from the day after its deadline, by the
  server's date (UTC).
- **Workers see their own tasks only**, including only the history since a task was assigned to them; they
  cannot list the project's members. Managers see all members and all history.
- **Colours are not the only signal.** Status is always written next to the colour (badges, legend counts), but
  the colours themselves were not tested for colour-vision deficiencies.
- Task colours are pixel-tested with That Open only. The benchmark-only ifc-lite engine implements them, but
  without pixel tests.

## Logistics

v0.4.0 tracks the materials a task needs, not a company's whole supply chain. It is not an ERP or a warehouse
management system.

- **Not included:** purchasing (purchase orders, approvals, invoices), several warehouses or locations, several
  currencies or VAT, unit conversion (a material has one unit: `pcs`, `m`, `m2`, `m3` or `kg`), batch or serial
  numbers, barcode scanning, delivery quantity changes (close the line and add another delivery), supplier
  contact details, CSV export, and batch operations such as "reserve all".
- **Materials are not linked to IFC elements or quantities.** Requirements belong to tasks, and tasks to elements;
  the manager states the quantities. Nothing is taken from the model's quantity sets.
- **Readiness is shown as text, not in 3D.** The 3D view keeps its task-status colours; readiness appears as a
  badge in lists, the task drawer, worker cards and the element panel.
- **Availability estimates are estimates.** They come from a fixed queue (deadline, then priority, then creation
  order) over today's available stock and the open deliveries' expected dates. Only a reservation commits stock.
  A delivery past its expected date gives "availability uncertain", not a date. A worker's estimate depends on
  other tasks' places in the queue, but reveals only a date and a source.
- **Imports are all or nothing.** One invalid row blocks the whole workbook; the preview lists every error by
  sheet, row and column. Receipts are never imported, opening stock only for materials without stock history,
  and the same file is applied only once per project. Workbooks are limited to 1 MiB, 2,000 rows per sheet and
  5,000 in all; formulas, macros and external links are refused. The workbook itself is not stored, only its
  normalised rows.
- **The workbook parser (openpyxl) is a large library.** The ZIP checks, size limits and defusedxml bound the
  risk of a parser bug, but cannot remove it.
- **Over-receipt is refused.** Extra goods are recorded as a stock correction with a reason.
- **Nothing is deleted.** Materials are archived, requirements cancelled, and mistakes in the ledger corrected by
  a new row (correction, release, return). Deleting a project deletes its logistics data.
- **Completing a task consumes nothing.** Reservations left on completed tasks are listed for Logistics to
  release or issue.
- **Prices are informational.** Unit prices are stored per delivery line in one currency (`LOGISTICS_CURRENCY`)
  and shown to owners and Logistics only, with each delivery's ordered value; there are no budgets, cost reports
  or stock valuation.
- **Logistics members see tasks only through requirements:** title, status, deadline, priority, assignee and
  element, without instructions or history. They cannot create, assign or change tasks.

## Service management (v0.6.0, in development)

Rules and reasons are in [ADR-006](adr/006-service-management.md).

- **Recurring plans run inside the ingestion worker.** No reminders, e-mail or notifications. If the worker is stopped,
  no orders are created until it runs again (then only the latest missed date gets an order; the others are recorded as
  skipped). Managers see when the scheduler last ran.
- **No business-day calendars,** holidays or time zones: dates are calendar days in UTC, so near midnight "today" can
  differ from the local date.
- **A plan does not follow its asset to a replacement.** Retiring or replacing an asset retires its plans; new plans are
  made by hand.
- **Location is confirmed by hand.** An element that came back is not matched automatically; an owner or facility
  manager confirms it. An identity review is resolved by an owner or manager in the model first.
- **Reviewed work needs two people.** Nobody approves their own work, owners included. A project with one owner, no
  facility manager and the owner doing the work cannot finish it.
- **Parts used are text.** They do not change the inventory, and plans do not reserve stock.
- **No photos or measurements,** and no export. Documents (CP3.1) are listed below.
- **An IFC download is complete.** Facility managers and technicians can download the original file with everything
  embedded in it.
- **Free text is not checked** for names or other personal data. Order and plan numbers are sequential, so a technician
  can guess roughly how many orders a project has.
- **The assistant has no service tools.** Facility managers and technicians can ask it about the model only.
- **Languages.** The service pages are in English and Finnish; the Finnish has not been reviewed by a native speaker.
  Server error messages, the Members page, the Materials tab, the construction legend and parts of the project header
  ("Your role", "Signed in as", "Close", "← Projects") are in English only.

### Service documents (CP3.1)

Rules and reasons are in [ADR-007](adr/007-service-documents.md).

- **PDF only, no OCR.** Scanned pages are stored and can be opened, but have no searchable text; they are found by the
  document's title only. Images and drawings inside PDFs are not indexed.
- **Encrypted PDFs are refused,** including those that open without a password (owner password only). Upload an
  unprotected copy.
- **Search is word-based.** Finnish and English stems and word prefixes as written. A word inside a Finnish compound
  ("suodatin" inside "tuloilmasuodatin") is not found unless it is the start of the compound or its stem; misspellings
  are not corrected; there is no ranking by meaning. Codes typed without punctuation ("AHU01") are found but cannot be
  marked in the snippet.
- **Nothing is deleted** (CP3-D10): no purge of old revisions, rejected drafts or their files, and a project that has
  documents cannot be deleted. Storage only grows; the per-project quota (5 GB by default) is the limit.
- **Quota counts revisions,** not stored bytes: re-uploading the same PDF uses quota again even though it is stored once.
- **Withdrawal cannot recall copies.** A downloaded or cached PDF stays with whoever downloaded it.
- **Links are set by people.** Nothing is linked automatically from IFC classes, names or geometry, and an equipment
  type is assigned to an asset by hand after checking the nameplate.
- **One building per project and one primary warranty per asset** (CP3-D8, D9). Warranty dates are not read from the
  certificate; a person enters them.
- **The extraction process has no network isolation** in the development container (`unshare` is not permitted). It
  runs with resource limits, a minimal environment and no credentials, but could open a network connection. A
  production host should run the worker without outbound network access.
- **The database disk is checked only when `DOCUMENT_DB_DISK_PATH` is set.** In Docker Compose the backend cannot see
  the database volume; watch that disk separately.
- **Technician report submission (S8) is not built.** Technicians read documents; they do not upload them.
- **The browser's PDF viewer is used** (CP3-D7). How it looks and whether *Open at page N* jumps to the page depends on
  the browser.
- **Uploads are sent in one piece.** No resumable upload; a dropped connection means starting again.
- **An upload into a synthetic demo project makes it private,** like an IFC upload (ADR-005). The demonstration
  documents of Harbour Workshop are added by `seed_harbour_documents` instead.

### Polish noted for v0.7.0 (CP2 screenshots)

- The see-through view draws the building faint everywhere; a section box or storey filter would show equipment more
  clearly. Selecting an element through the spatial tree can need several clicks to open its class group.
- "Show in 3D" frames a single small element closely; a little more context around it would help orientation.
- The due list's state column can show two or three badges per row; a narrower layout for small screens is not done.
- In narrow form grids, long option texts are cut ("No default (assign later)").
- Due and plan tables have no sorting by column and no export.
- The legend's "Due within 30 days" wraps in the side panel.
- In Finnish, parts of the shared page header stay English (projects link, role and signed-in line, *Close*, the
  empty-model note, the *Selection* heading).

## Deployment (Docker Compose)

See [deploy/README.md](../deploy/README.md#limitations). In short:
- **One host.** No high availability, no scaling across machines, no scheduled or off-host backups (run
  `backup.sh` from cron and copy the result elsewhere). Backups are not encrypted.
- **Self-signed certificate** for `localhost` by default; a real host name needs a real certificate.
- **Per-client limits behind Docker's port publishing.** nginx's request and connection limits use the address
  it sees. Connections through Docker's userland proxy can all appear as the Docker gateway address, so local
  clients may share one limit.
- **Base images are pinned by tag, not by digest:** rebuilds pick up security updates but are not
  byte-identical. Python packages are pinned with hashes, npm packages by the lockfile.
- **PostgreSQL major upgrades** need a dump and restore; not automated.
- **Tested on GitHub Actions' Ubuntu runners only**, not on Docker Desktop (macOS, Windows) or rootless Docker.
- **The worker's health check notices a stuck worker only after about 30 minutes**, the per-file time limit.
- The memory limits add up to about 7 GB (worker 4 GB, API 2 GB, database 1 GB); hosts with less memory need
  lower limits, and therefore a lower maximum IFC file size.
- **The AI assistant is off** in the Compose deployment (no `AI_*` setting is passed; a model server on the host's
  loopback is not reachable from the containers).

## AI assistant (v0.5.0)

Measured on the synthetic demo project: 100 held-out cases, two runs per model ([CP4 report](ai/cp4-report.md)).

- **Answers can be wrong or incomplete.** Qwen3.5-9B (the default) passed 95 and 96 of 100 held-out cases (191 of
  200 executions of the same 100 cases); gpt-oss-20b at reasoning effort medium (the alternative) 86 and 87 (173
  of 200). Observed errors: filtered lists that omit an item or add items outside the question (mostly labelled),
  a wrong element type, a false "not found", an incomplete list, a missing 3D action, and (mostly gpt-oss) answers
  from a task's summary without its details. Check answers against the records they cite.
- **Finnish** has not been reviewed by a native speaker. Answers sometimes contain English status words
  ("estetty (blocked)"), misspellings, or (gpt-oss, once) a garbled rendering of an English instruction.
- **No prices through the assistant.** Unit prices and delivery values are recorded and shown to owners and
  Logistics in the application (see Logistics above), but no assistant tool returns them, for any role: the
  assistant answers that they are not available (owners, Logistics) or not permitted (other roles). Supplier names
  and delivery references of open deliveries are available to owners' and Logistics users' assistants only.
- **Three kinds of change only:** create a task, change a task, reserve material. No deletion, role change,
  receipt, issue, correction or import through the assistant; nothing runs without the requesting user's Confirm.
  A misread request ("Määrää …", assign) can end in a question instead of the intended card.
- **Local model only:** one model server (vLLM) on the same machine's loopback, about 27 300 MiB of GPU memory, one
  model at a time, chosen by the operator; no hosted provider and no fallback.
- **Not in the standard Compose deployment.** The assistant is off by default, and the Compose stack (verified in
  CI) runs without it; CI does not verify an assistant in containers or on a GPU. There is no GPU-enabled container
  setup, public AI endpoint, hosted demo or production-readiness assessment of the assistant.
- **Up to 60 s per question**, no streaming. Median per held-out run: 6.4 and 6.6 s with Qwen (p95 of both runs
  12.9 s), 2.9 and 2.4 s with gpt-oss (p95 7.2 s).
- **Evaluation limits:** the held-out set is mostly read-only questions (2 change requests per run, never
  confirmed), so its pass rate is not an operational success rate; confirmation and concurrency are covered by
  deterministic tests and earlier browser workflows. The scorer checks references and selected values, not the
  truth of every sentence or Finnish quality. It matches text without Unicode normalisation (correct gpt-oss
  answers to two cases, in three executions, failed on typographic hyphens or spaces), and its grounding checks are
  strict. The official scores are not adjusted for either. Two runs per model support no claim of statistical
  significance, and no observed result guarantees immunity to prompt injection.

## Benchmark-only engine (ifc-lite)

`?engine=ifclite` exists only for the comparison benchmark. It has no batching or LOD (one draw call per element),
so it is not suitable for large models, and it is not optimised further.

## Test environment

- Headless Chromium on the development VM renders WebGL in software (SwiftShader). Load times are pessimistic, and
  frame rate is not measured. Check orbit smoothness on large models in a desktop browser.
- Interaction tests use the synthetic demo models, so CI needs no private data. The Compose deployment is
  tested only in CI, because the development VM cannot run Docker. The corpus benchmark and the corpus
  ingestion tests (`pytest -m corpus`) run only where the corpus files are present.

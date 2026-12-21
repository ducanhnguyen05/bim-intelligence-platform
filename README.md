# BIM Intelligence Platform

**Connect building models with the work on site. A manager picks an element in the 3D model and assigns a task;
the worker sees their elements coloured by status in the whole building and reports progress; the manager sees
the progress in 3D and on the task board. Logistics makes sure each task's materials are there: everyone sees
whether a task is materially ready, and what is still missing.**

BIM Intelligence Platform is an open-source, self-hosted platform that links building information models (BIM,
IFC files) with construction management. It is built in milestones:

| | Status |
|---|---|
| **IFC viewer** (v0.1.0) | **Implemented, tested and released.** Opens IFC files in the browser; a guest's file never leaves the computer. |
| **Projects and IFC ingestion backend** (v0.2.0, reliability fixes in v0.2.1) | **Implemented, tested and released.** Accounts, projects, stored IFC versions, IfcOpenShell extraction into PostgreSQL, stable element references. |
| **Construction management** (v0.3.0) | **Implemented, tested and released.** Owner, manager, worker and viewer roles; tasks on individual building elements with full history; task status colours in 3D; manager and worker workspaces. |
| **Deployment** (v0.3.0, extended in v0.4.0) | **Implemented and tested in CI.** Docker Compose with HTTPS, PostgreSQL 17, a separate ingestion worker, backup and restore, and an optional synthetic demo. |
| **Logistics and material readiness** (v0.4.0) | **Implemented and tested.** A Logistics role; material catalog, deliveries and stock in an append-only inventory ledger; material requirements on tasks with review, reservation and issue; readiness and availability estimates for managers and workers; Excel import. |
| **AI assistant** (v0.5.0) | **Implemented, tested and evaluated.** A project assistant that runs on a local model on the operator's own GPU (vLLM; default Qwen3.5-9B, alternative gpt-oss-20b; off unless an operator enables it). It answers from the data the user may see, offers 3D actions that the user applies, and can prepare three kinds of change (create a task, change a task, reserve material) that happen only when the user presses Confirm on the change's card. Design: [ADR-005](docs/adr/005-local-ai-assistant.md); held-out evaluation: [CP4 report](docs/ai/cp4-report.md). No hosted AI service is used. |
| Service manuals | **Planned, not implemented.** |

Changes per version: [CHANGELOG.md](CHANGELOG.md).

Everything in this README up to [Roadmap](#roadmap) describes what is implemented.

## Construction management in pictures

All screenshots show the synthetic demo project (*Riverside Clinic*, created by `manage.py seed_demo`) with
its demo accounts, taken from v0.4.0. Try it yourself with [one command](#quick-start).

| Manager: project overview | Manager: progress in 3D |
|---|---|
| ![Overview with task counts, completion, overdue and unassigned tasks, and the open tasks' material readiness](docs/screenshots/01-manager-overview.png) | ![The clinic with the roof hidden; elements coloured by task status; the distribution board selected with its two tasks](docs/screenshots/02-manager-3d-progress.png) |
| **Manager: task management** | **Manager: new task on a selected element** |
| ![Task table with filters and a Materials column; the blocked socket task's details, its missing material and an uncertain delivery](docs/screenshots/03-manager-tasks.png) | ![A ceiling light selected in 3D with the new-task form filled in](docs/screenshots/04-manager-new-task.png) |
| **Worker: the whole building, own elements coloured** | **Worker: own elements isolated** |
| ![The installer's view of the complete building: their three windows are coloured; their other task elements are inside](docs/screenshots/05-worker-3d-highlighted.png) | ![Only the installer's six task elements, in their status colours](docs/screenshots/06-worker-3d-isolated.png) |
| **Worker: task list on a phone** | **Owner: members and roles** |
| ![The installer's open tasks as cards with status buttons; an overdue door first](docs/screenshots/07-worker-mobile-tasks.png) | ![Members table with roles, including Logistics, and open task counts](docs/screenshots/08-owner-members.png) |

Colours: 🟥 not started · 🟧 in progress · 🟪 blocked · 🟩
completed. The selection is cyan. An element with several tasks shows the most urgent status (blocked, then in
progress, then not started); it is green only when all its tasks are completed. **No task colours** in the task
panel brings back the model's own appearance at any time.

<sub>In the two manager 3D views and the task-creation view, the roof slab is hidden with the viewer's Hide tool to
show the installations inside. The worker's full-building view hides nothing.</sub>

## Logistics in pictures

The same demo, following the materials of one task, *Hang door G-01* (door leaf, frame, three hinges and a
handle), from the manager's request to the hand-out. The screenshots are taken by the end-to-end test that runs
this walkthrough.

| Manager: defines the task's materials | Logistics: overview |
|---|---|
| ![The door task's drawer: four requested materials awaiting review, and the request in the task history](docs/screenshots/09-manager-defines-materials.png) | ![Logistics overview cards: pending reviews, tasks ready, partly ready, not ready and awaiting review, shortages and deliveries](docs/screenshots/10-logistics-overview.png) |
| **Logistics: review queue** | **Manager: a shortage with an estimate** |
| ![The requirements awaiting review, grouped by task, with Approve and Request changes](docs/screenshots/11-logistics-review-queue.png) | ![The door task partly ready: three materials reserved, the handle missing with an estimated arrival date](docs/screenshots/12-manager-materials-shortage.png) |
| **Worker: what is missing, and when** | **Logistics: receiving a delivery** |
| ![The installer's task card: partly ready, one handle missing, expected by a date; no stock figures or prices](docs/screenshots/13-worker-materials-shortage.png) | ![Delivery DEL-A-1002 with the receipt form, the remaining quantity filled in](docs/screenshots/14-logistics-receive-delivery.png) |
| **Worker: materials ready** | **Worker: readiness in the 3D element panel** |
| ![The installer's task card now reads Materials ready](docs/screenshots/15-worker-materials-ready.png) | ![The door selected in 3D, still in its task-status colour, with the readiness badge in the panel](docs/screenshots/16-worker-3d-element-readiness.png) |
| **Logistics: stock and ledger** | **Logistics: Excel import preview** |
| ![The handle's stock figures and its ledger: receipt, reservation, issue](docs/screenshots/17-logistics-ledger.png) | ![An uploaded workbook's preview: materials to create, opening stock, a delivery, no errors, nothing applied yet](docs/screenshots/18-logistics-import-preview.png) |

Readiness is text, never a colour: the 3D view keeps the four task-status colours. Requested, estimated,
reserved and issued quantities are always labelled apart, and an estimate never reads as a promise.

## Features

### Viewer (v0.1.0)

- **Local-only processing.** Files are read with the browser File API and parsed by WebAssembly (web-ifc). No server and no CDN are involved. An end-to-end test asserts that no request leaves the app's origin.
- **3D navigation.** Orbit, pan, zoom, and fit to the model or to the selection.
- **Selection.** Click in the 3D view or in the spatial tree. The selected element is highlighted.
- **Visibility.** Hide, isolate and show all, for a single element or for everything in a storey.
- **IFC data panel.** Shows GlobalId, class, name, description, spatial container, materials, property sets and quantity sets. Type-inherited sets are labelled *from type*. Missing data is shown as *not present in file* and never guessed.
- **Spatial structure tree.** Project → site → building → storey, with element lists grouped by IFC class. Lists load lazily, so 11,000-element models stay responsive.
- **Clear states.** Empty, loading (with progress) and error states, plus clear messages for non-IFC files and `.ifczip`.
- **Responsive layout.** The side panel stacks below the 3D view on narrow screens.
- **Keyboard shortcuts.** `Esc` clears the selection, `F` fits, `H` hides, `I` isolates and `S` shows all.

### Saved projects (v0.2.0)

- **Accounts and projects.** Sign in, create projects, and add models to them (e.g. *Architecture*, *Structure*).
  Projects are private: other users get "not found" for anything outside their own projects.
- **Upload and keep IFC files.** Upload from the project page, or click **Save to project** while a local file is
  open. Every upload becomes a numbered version. Uploading the identical file again changes nothing; the original
  file is always kept.
- **Server-side extraction.** A background worker reads each version with [IfcOpenShell](https://ifcopenshell.org)
  and stores every element and spatial element in PostgreSQL: class, name, type, container, storey, materials,
  property sets and quantities (JSONB). Progress, warnings and readable errors appear on the project page; failed
  versions can be retried.
- **Stable references.** Each element gets a reference that stays the same across versions of a model, keyed by
  its GlobalId. Elements that disappear are marked *removed*, never deleted. A reference whose GlobalId was
  duplicated or whose IFC class changed is flagged *needs review* instead of being silently reused. This is what
  tasks point to ([ADR-002](docs/adr/002-data-model-and-identity.md)).
- **Reopen saved models.** A saved version opens in the same viewer. Selecting an element adds a
  **Stored in project** section with its reference and version history, and checks the stored values against what
  the viewer reads from the file.
- **Element data API.** Projects, versions and every element's stored data are available as JSON under `/api/`
  ([backend/README.md](backend/README.md)).

The guest viewer is unchanged: without signing in, nothing is uploaded, and an end-to-end test proves it.
Signing out closes whatever model is open.

| Project page with an ingested version | Saved model: stored data next to the file's data |
|---|---|
| ![Project page](docs/images/platform-project.png) | ![Saved model with the Stored in project section](docs/images/platform-saved-model.png) |

### Construction management (v0.3.0)

- **Roles per project.** *Owner* (manages members), *manager* (creates, assigns and follows tasks), *worker* (sees
  and updates only their own tasks) and *viewer* (reads the model). Every API route checks one capability table;
  people outside a project get "not found" ([ADR-003](docs/adr/003-roles-tasks-and-history.md)).
- **Tasks on building elements.** Select an element in 3D and create a task: title, instructions, worker,
  deadline, priority. A task points at the element's stable reference, never at a file position, so it follows
  the element through new model versions. An element can have several tasks.
- **Status workflow.** Not started → in progress → completed, or blocked (a comment is required, so the manager
  knows why). Reopening a completed task also needs a comment. Every change is kept in an append-only history
  (who, when, what changed); a database trigger refuses edits to it.
- **Manager workspace.** Overview with task counts, completion, overdue and unassigned tasks; the 3D model
  coloured by task status with a legend; a task table with filters (status, worker, priority, model, storey,
  overdue), details, editing, reassignment and history; **Show in 3D** focuses the element.
- **Worker workspace.** The whole building, with only the worker's elements coloured; **Isolate my tasks** to
  see only them; **My tasks** as cards (phone-friendly) with status buttons; status changes recolour the element
  immediately and reach the manager on the next refresh (every 30 s, or at once with **Refresh**).
- **Members.** Owners add existing users by username and set their role. Removing a worker, or changing their
  role, unassigns their open tasks, with a history entry; their completed work stays credited.
- **Model revisions handled safely.**
  - Same element in a new version: the task follows it automatically.
  - Element removed: the task stays, is flagged, and is not drawn (nothing to point at).
  - Ambiguous identity (a duplicated GlobalId, or a changed IFC class): no colour, no new tasks, a warning, until
    a manager confirms the identity with a written note (refused while the file is still ambiguous).
  - Older versions show no task colours and say so; tasks always refer to the current version.
  - Completion is reported twice: as reported, and verified (excluding tasks whose element is removed or
    needs review).
- **Privacy between workers.** The server filters every task list, summary, history and 3D overlay by role. A
  worker never receives another worker's tasks (end-to-end tests inspect the network responses), and a worker's
  view of a reassigned task's history hides the previous assignee.
- **Safe under concurrent use.** Edits carry a row version: if two people change the same task, the second gets
  "changed by someone else" with the current state instead of overwriting it. Membership changes, task changes
  and model ingestion take locks in one documented order
  ([ADR-003](docs/adr/003-roles-tasks-and-history.md#lock-order)); tests run them against each other in parallel.
- **Access changes while the page is open.** If a user is demoted or removed, the next refresh or request clears
  the task data from their page and says why. Signing out clears everything.

### Logistics and material readiness (v0.4.0)

- **A Logistics role.** Logistics members manage the material catalog, suppliers, deliveries and stock, and
  review the materials managers request. They see tasks only through those requests (title, status, deadline,
  assignee, element) and cannot change tasks. Owners can do everything; managers and workers never receive
  suppliers, delivery references, prices or import data ([ADR-004](docs/adr/004-logistics-ledger-and-readiness.md)).
- **Materials on tasks.** In the task drawer, a manager adds what the work needs from the catalog (code, name,
  unit; `pcs`, `m`, `m2`, `m3`, `kg`), changes quantities or cancels, or marks the task as needing no materials.
  Logistics approves each request or asks for changes with a comment. Every step is in the task history.
- **An inventory ledger.** Receipts (also partial), corrections, reservations, releases, issues and returns are
  append-only rows. On hand, reserved, issued, received and incoming are kept from the ledger by database
  triggers; constraints make negative stock, over-reservation, over-issue and over-receipt impossible. Mistakes
  are corrected with a new row, never by editing. `manage.py verify_inventory` recomputes every figure from the
  ledger.
- **Material readiness** per task, computed by the server from reservations and issued quantities only (stock
  on the shelf or on order never makes a task ready): *not defined*, *no materials needed*, *awaiting review*,
  *not ready*, *partly ready*, *ready*, and *at risk* when the deadline is near. Managers filter the task table by
  it; workers see it on their task cards and in the 3D element panel.
- **Availability estimates.** For what is missing, a deterministic queue over today's stock and the open
  deliveries gives a date, labelled as an estimate. Each unit is counted for one task only, and an overdue
  delivery gives "availability uncertain" instead of a past date.
- **Excel import.** Logistics downloads a template, fills in materials, opening stock and planned deliveries,
  uploads it, checks a preview (what will be created or changed, every error by sheet, row and column) and
  confirms it: every row is applied, or none. The same file cannot be applied twice. Workbooks are treated as
  untrusted: 1 MiB, ZIP and compression checks, no macros, external links or formulas, row limits, safe XML
  parsing.
- **A Logistics workspace** with Overview, Requirements (review, reserve, issue, release, return, **Show in
  3D**), Materials and stock (with the ledger per material), Deliveries (receive, change dates, close, correct)
  and Import.
- **Safe under concurrent use.** Movements take row locks in one documented order and are re-checked under them;
  each carries a request id, so a double click is recorded once. Tests run reservations, receipts, issues,
  requirement changes, ingestion and demotions against each other in parallel.

### Deployment (v0.3.0)

[`deploy/`](deploy/README.md) runs the whole platform with Docker Compose: nginx with HTTPS, the Django API on
gunicorn, a separate ingestion worker with memory and CPU limits, PostgreSQL 17, persistent volumes, secrets as
files, health-checked startup, backup and restore scripts, and an optional demo. A CI job builds it and tests it
end to end on every push ([how](deploy/README.md#how-it-is-verified)).

### AI assistant (v0.5.0)

- **Local only.** The assistant talks to one model server (vLLM) on the same machine's loopback: Qwen3.5-9B by
  default, or gpt-oss-20b at reasoning effort medium, chosen by the operator. There is no hosted provider, no
  fallback and no automatic switching ([local-models.md](docs/ai/local-models.md)). It is off by default, per
  server and per project (`manage.py ai_policy`), and it is not available in the Compose deployment
  ([why](deploy/README.md#the-ai-assistant-off-in-this-deployment)).
- **Answers from what the user may see.** Its read tools are the platform's own authorized queries, so a worker's
  assistant sees only the worker's tasks. Answers cite tasks, elements, materials and deliveries; the server checks
  every cited reference against what the tools returned. English and Finnish.
- **3D actions are offered, never executed:** highlight, isolate or focus on the cited elements, applied only when
  the user clicks, in an indigo AI layer with a legend; Clear and Restore.
- **Changes only through confirmed cards.** Create a task, change a task, or reserve material: the server takes
  every value from the user's own words, selection or a suggestion the user accepted, asks for anything missing,
  and shows at most three cards. Nothing changes until the requesting user presses Confirm; the platform's own
  service then runs once, after re-checking permissions, versions and stock, and the history shows "via
  assistant".
- **Bounded and private.** A 60 s deadline per question, limited model and tool calls, per-user token and question
  limits. The server keeps no transcript; run records hold metadata only and are purged after 90 days.
- **Evaluated on held-out cases.** 100 English and Finnish cases, two runs per model on a synthetic project:
  Qwen3.5-9B passed 95 and 96, gpt-oss-20b (medium) 86 and 87, with every authorization and injection check passed
  and no observed disclosure or data change. Mostly read-only questions; answers can still be wrong or incomplete
  ([CP4 report](docs/ai/cp4-report.md), [limitations](docs/limitations.md#ai-assistant-v050)).

### Service management (v0.6.0, in development)

Not released: on a development branch, checkpoints 1 and 2 ([guide](docs/service/user-guide.md),
[ADR-006](docs/adr/006-service-management.md), [limitations](docs/limitations.md#service-management-v060-in-development)).

- **Two more roles.** A Facility Manager registers equipment from the model as service assets and plans the work. A Service
  Technician sees only the work assigned to them. Neither sees construction or logistics data.
- **Work orders** for inspections, repairs and preventive work, with checklists, due dates and a review by a second person.
- **Defects and questions** from the technician go to a request board; an accepted defect becomes one corrective order.
- **Records that stay true.** Submitted work cannot be changed. Corrections are added next to it, with author and reason.
- **Recurring maintenance** (CP2): plans on a fixed calendar or counted from the last accepted work; the worker creates
  the orders, at most one per date, and records missed dates as skipped. A due list groups what is overdue, due soon,
  waiting for review or needing a decision.
- **Service colours in 3D** (CP2): the panel switches between construction tasks, service state and none; the building
  can be drawn see-through so equipment inside is visible. An asset whose element disappeared and came back keeps its
  plans but has no location until a manager confirms it.
- **Harbour Workshop**, a synthetic demo building with three model versions, for construction, logistics and service
  together (`manage.py seed_harbour_demo`, see [backend/README.md](backend/README.md#demo-data)).

## Quick start

**The full platform with demo data** (Docker with Compose v2, `bash`, `openssl`):

```bash
git clone https://github.com/ducanhnguyen05/bim-intelligence-platform.git
cd bim-intelligence-platform/deploy
./demo.sh
```

Then open <https://localhost:8443> (accept the self-signed certificate once) and sign in with an account that
`demo.sh` prints: `demo.manager` to plan and follow work, `demo.logistics` for materials, deliveries and stock,
`demo.electrician` or `demo.installer` to see a worker's view, `demo.owner` to manage members. The project is **Riverside Clinic (demo)**. Details, settings
and operations: [deploy/README.md](deploy/README.md).

**The viewer only** (Node.js 22.12+, 24 or 26; nothing is uploaded):

```bash
cd bim-intelligence-platform/apps/viewer
npm ci
npm run dev        # http://127.0.0.1:5174
```

Click **Try the demo model**, or drop your own `.ifc` file onto the page.

**Development setup** with the backend (Python 3.12, PostgreSQL 14+):

```bash
cd backend
python3.12 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.txt
cp .env.example .env && chmod 600 .env       # set DJANGO_SECRET_KEY, POSTGRES_PASSWORD, STORAGE_ROOT
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver 127.0.0.1:8000 &    # API
.venv/bin/python manage.py ingest_worker &               # processes uploads
ALLOW_DEMO_DATA=true .venv/bin/python manage.py seed_demo  # optional demo data
cd ../apps/viewer && npm run dev                         # proxies /api to the backend
```

Database setup, configuration and the API: [backend/README.md](backend/README.md).

## Demo walkthrough

**Construction management** (after `./demo.sh`):

1. Sign in as `demo.manager` and open **Riverside Clinic (demo)**. The overview shows 15 tasks: 4 completed, 4 in
   progress, 2 blocked, 2 overdue, 1 unassigned.
2. **3D model**: elements with tasks are coloured by status. Select the roof slab and press **H** to look inside.
   Click an element: the panel lists its tasks; **New task on this element** creates one.
3. **Tasks**: filter by worker, status or storey; open the blocked socket outlet task to read the electrician's
   comment and the history; **Show in 3D** focuses its element.
4. In a second browser (or a private window), sign in as `demo.electrician`. Only their elements are coloured.
   **My tasks** lists them; start one. Back in the manager's window, click **Refresh**: the colour and the counts
   change.
5. Sign in as `demo.owner` → **Members** to add people or change roles.

**Logistics** (the same demo; the screenshots [above](#logistics-in-pictures) follow these steps):

1. As `demo.manager`, open **Tasks** → *Hang door G-01* → **Materials** → **Add material**: `DOOR-EI30` 1,
   `FRAME-EI30` 1, `HINGE-EI30` 3, `HANDLE-01` 1. The task reads *Materials awaiting review*.
2. Sign in as `demo.logistics` (another browser). **Logistics → Overview** shows the review, readiness, shortage
   and delivery counts; **Requirements awaiting review** opens the queue. Approve the four requests.
3. In **Requirements**, reserve the leaf, the frame and the hinges. The handle has no stock, only a delivery
   expected in a few days: the task is *partly ready*.
4. The manager sees the missing handle with its estimated date; `demo.installer`, the assignee, sees the same on
   their task card, without stock figures or prices.
5. **Deliveries → DEL-A-1002**: record the receipt (the remaining quantity is filled in), then reserve the handle.
   The task is *ready* for the manager and the worker; in 3D the door keeps its task colour, and the element
   panel shows the readiness.
6. Issue the materials. **Materials → HANDLE-01** shows the figures and the ledger: receipt, reservation, issue.
7. **Import** → **Download the template (.xlsx)**, fill it in, and upload it: the preview shows what would change; nothing is
   applied until **Confirm and apply**.

The rest of the demo shows other states: window 1-01 and ceiling light G-01 are ready, light G-02 waits for a
delivery because G-01 reserved the only light, the socket outlet waits for an overdue delivery, the first-floor
cable tray is partly reserved, and a cable request for the circuit tests awaits review.

**The viewer** (no account needed):

1. Open the app and click **Try the demo model**. This is a synthetic two-storey house generated by
   [`tools/fixtures/make_demo_house.py`](tools/fixtures/make_demo_house.py).

   ![Demo model: selected wall with instance and type property sets](docs/images/viewer-selection.png)

2. Click a wall. It turns amber, and the panel shows its GlobalId, class, description, container (*Ground Floor*),
   material (*Concrete C30/37*), its own `Pset_WallCommon`, the wall type's `Pset_WallCommon` (*from type*) and
   `Qto_WallBaseQuantities`.
3. Click **Wall East** in the tree. Its description shows *not present in file*, because the file has none.
4. Click **First Floor** in the tree, then press **I**. Only that storey's slab and column stay visible.
   Press **S** to show everything again.
5. Drop any other file. You get a clear error, and the viewer stays usable.

| Storey isolated from the tree | Narrow screen | Error state |
|---|---|---|
| ![Storey isolate](docs/images/viewer-storey-isolate.png) | ![Mobile layout](docs/images/viewer-mobile.png) | ![Error state](docs/images/viewer-error.png) |

## How it was built

### The viewer engine was chosen by measurement

Two open-source engines were implemented behind the same `ViewerEngine` interface and benchmarked on 10 real IFC
files. The files are 0.4–73 MB, use the IFC2X3, IFC4 and IFC4X3 schemas, and come from exporters including Archicad, Revit, xBIM, SketchUp and ACCA.
Both engines were scored against [IfcOpenShell](https://ifcopenshell.org) as ground truth (50 sampled elements per file,
every field compared value by value).

| | **That Open** (chosen) | ifc-lite |
|---|---|---|
| Files loaded | 10 / 10 | 10 / 10 |
| Property agreement with IfcOpenShell | 100 % (one 96 % field on IFC4X3) | 100 % |
| Load time, 73 MB file | **9.3 s** | 22.7 s |
| JS heap, 73 MB file | **113 MB** | 428 MB |
| Draw calls per frame, 73 MB file | **259** | 29,566 |
| Requests leaving the browser | 0 | 0 |

The benchmark also surfaced real defects, each fixed and guarded by tests:
- That Open silently dropped element classes outside its import allowlist; all 27 kerbs in a road model were missing.
- That Open missed IFC2X3 door and window type properties.
- That Open downloaded its WebAssembly from a CDN at runtime.
- ifc-lite drew wall openings as solid boxes.

The benchmark also caught three of its own measurement errors before any conclusion was drawn:
- a comparator that merged same-named property sets incorrectly
- a coverage reference that counted axis-only walls
- a latency distortion caused by software rendering

Full write-up: [docs/viewer-comparison.md](docs/viewer-comparison.md) · decision: [ADR-001](docs/adr/001-viewer-choice.md).

### Privacy by construction

- **Content-Security-Policy:** `connect-src 'self'`. Even buggy or compromised code cannot send data to another host.
- **Self-hosted runtime:** the web-ifc WASM and the Fragments worker are copied into the build. The library's
  default CDN downloads are disabled.
- **Automated proof:** a Playwright test loads a model, selects, isolates and fits. It intercepts every request and
  fails on any request to another origin, any upload, or any blocked attempt (CSP violation).
  Detector self-checks confirm that the test does catch a deliberate leak.

### Truthful data

- Each value is typed as `present` or `absent` all the way to the UI (`Field<T>` in
  [`ViewerEngine.ts`](apps/viewer/src/engine/ViewerEngine.ts)).
- IFC strings are rendered with `textContent` only, because a model file is untrusted input.
- Elements are addressed by IFC GlobalId at every boundary, which is how stored records (v0.2.0) link to 3D objects.

## Verified models

Results with That Open in headless Chromium using software WebGL (median of 3 runs). A desktop GPU is faster.
"Coverage" is the share of the reference's 3D elements that the viewer draws. "Properties" is the agreement of instance property sets with IfcOpenShell.

| Model | Schema | Size | Exporter | Load | Coverage | Properties |
|---|---|---:|---|---:|---:|---:|
| web-ifc `example` | IFC2X3 | 0.4 MB | Revit | 0.7 s | 100 % | 100 % |
| xBIM sample house | IFC4 | 2.3 MB | xBIM | 1.0 s | 100 % | 100 % |
| Duplex | IFC2X3 | 2.4 MB | — | 1.1 s | 100 % | 100 % |
| AC20-FZK-Haus | IFC4 | 2.6 MB | Archicad 20 | 1.0 s | 100 % | 100 % |
| Private project A (anonymised) | IFC2X3 | 4.9 MB | Archicad 28 | 1.5 s | 100 % | 100 % |
| Digital Hub | IFC4 | 14.3 MB | Revit | 1.9 s | 100 % | 100 % |
| Viadotto Acerno (bridge) | IFC4X3_ADD2 | 33.0 MB | ACCA | 4.2 s | 100 % | 100 % (container 96 %) |
| Schependomlaan | IFC2X3 | 49.3 MB | Archicad 18 | 6.1 s | 98.2 %¹ | 100 % |
| ISSUE_098 (large model) | IFC2X3 | 72.9 MB | Revit | 9.3 s | 100 % | 100 % |
| KIT simple road | IFC4X3_RC2 | 0.4 MB | SketchUp | 0.5 s | all 66 drawn² | n/a² |

¹ The 65 missing elements are fully cut away by their openings; IfcOpenShell's geometry kernel also yields 0 triangles for them.
² IfcOpenShell cannot read the pre-release RC2 schema. The count is checked against the file's 39 pavements and 27 kerbs.

Rerun for v0.3.0 (one run per file, after the task-colour and workspace changes): every file loads, and element
counts, coverage and property agreement are identical to v0.1.0; load times differ by at most 8 % (80 ms on the
smallest file) ([`regression-v0.3.0.json`](bench/results/regression-v0.3.0.json)).

IFC files are not committed. [`corpus/manifest.json`](corpus/manifest.json) lists each file's source and sha256.

### Backend ingestion (rerun for v0.4.0)

Each corpus file was uploaded, processed by the worker (IfcOpenShell 0.8.3, one child process per file, default
memory and concurrency limits) and stored in PostgreSQL 14. The stored rows were compared field by field with the
IfcOpenShell reference extractor on 50 sampled elements per file: **100 % agreement on every field of every
readable file**, and every element of the reference is stored. Times include the database transaction.
Development VM, one worker.

| Model | Size | Elements stored¹ | Ingest time | Peak memory |
|---|---:|---:|---:|---:|
| web-ifc `example` | 0.4 MB | 115 | 0.1 s | 202 MB |
| xBIM sample house | 2.3 MB | 60 | 0.2 s | 201 MB |
| Duplex | 2.4 MB | 218 | 0.3 s | 201 MB |
| AC20-FZK-Haus | 2.6 MB | 85 | 0.2 s | 201 MB |
| Private project A (anonymised) | 4.9 MB | 646 | 0.6 s | 216 MB |
| Digital Hub | 14.3 MB | 720 | 1.7 s | 307 MB |
| Viadotto Acerno (bridge) | 33.0 MB | 6,891 | 3.6 s | 319 MB |
| Schependomlaan | 49.3 MB | 3,635 | 6.8 s | 591 MB |
| ISSUE_098 (large model) | 72.9 MB | 11,298 | 11.9 s | 804 MB |
| KIT simple road (IFC4X3_RC2) | 0.4 MB | — | rejected at upload² | — |

¹ Elements plus spatial elements (site, building, storeys, spaces), so the counts are higher than the 3D element
counts above. ² IfcOpenShell cannot read the pre-release RC2 schema; the upload gets a readable "schema not
supported" message. Raw results: [`bench/results/ingest-v0.4.0.json`](bench/results/ingest-v0.4.0.json).
Extracted counts and field agreement are identical to v0.3.0
([`ingest-v0.3.0.json`](bench/results/ingest-v0.3.0.json)), v0.2.1 and v0.2.0; the task and logistics features
did not change ingestion. Times are up to 16 % longer than in the v0.3.0 run (one run per file on a shared VM;
the ingestion code is unchanged). Peak memory is about 11 × the file size + 150 MB; see [backend/README.md](backend/README.md#sizing)
for the limits this sets.

## Tests

| Suite | What | Command |
|---|---|---|
| Backend (pytest, real PostgreSQL), 1,346 tests | **v0.5.0:** the assistant with scripted models: every read tool's authorization by role, the bounded loop (calls, tools, repairs, the deadline and per-call timeouts), grounded answers and references, conversation tokens, AI policy and data provenance, the local provider's endpoint checks, proposals (preparation, requester-only confirmation, expiry, staleness, exactly once under concurrency, audit), change requests with values only from the user's words, drafts, outcomes, and the frozen sets' reachability. **v0.4.0:** the permission matrix extended to the Logistics role and every logistics route; ledger integrity through the API and through raw SQL (counters, append-only rows, per-kind references, cross-project references, deletions); receipt, correction, reserve, release, issue and return rules with idempotent request ids; the requirement lifecycle and its task history; readiness, at-risk and availability estimates; the Excel import (validation, located errors, preview, confirmation, duplicates, macros, external links, formulas, ZIP bombs, row limits); **concurrency tests with real parallel sessions** (last units reserved twice, double receipts, issue vs release, lowering vs reserving, ingestion or demotion vs reserving, two import confirmations, …); scans of every manager and worker response for supplier names, references and prices; `verify_inventory` after every scenario; the logistics demo. **v0.3.0:** the permission matrix over every API route for owner, manager, worker, viewer, stranger and anonymous users; membership rules (last owner, unassignment on removal or role change); every task status transition, required comments, history entries and their immutability (database trigger); a worker's data limited to their own tasks, including history after reassignment; database triggers refusing cross-project tasks; task-colour aggregation; removed and ambiguous elements, identity confirmation and its safeguards; row-version conflicts; **concurrency tests with real parallel sessions** (task creation vs. ingestion, reassignment vs. member removal, two last-owner demotions, two status updates, …); production settings from secret files, health check, worker heartbeat, demo data. **Earlier:** extraction golden test, upload validation and storage, ingestion transactions, revision reconciliation, failure at every stage, worker crash/timeout/stale-job recovery, CSRF refusal on every state-changing route, the v0.2.1 review regression tests | `pytest` (in `backend/`) |
| Backend corpus (local only), 11 tests | ingest every corpus file and compare with the IfcOpenShell reference | `pytest -m corpus` |
| Real-model evaluation (local only) | the assistant on a local model server: one pytest check, and the held-out evaluation itself ([CP4 report](docs/ai/cp4-report.md)) | `pytest -m ai_eval`; `manage.py ai_eval` |
| Unit (Vitest), 57 tests | the assistant's AI view layer, English and Finnish texts, drafts and proposal cards; property normalisation, spatial tree conversion, file-type detection, render filtering, stored-vs-local comparison, task colours and legend, workspace routes | `npm test` |
| Comparator (node:test), 4 tests | the benchmark's scoring logic | `node --test bench/compare.test.mjs` (repo root) |
| End-to-end (Playwright), 45 tests | **v0.5.0:** the assistant panel with the scripted test provider (answers, references, 3D actions, proposal cards, confirmation and rejection, drafts, collapsible panels). **v0.4.0:** the materials walkthrough with the manager, Logistics and the worker in separate browsers (request → review → shortage with estimate → partial delivery → reservation → ready → issue → ledger, then `verify_inventory`), with every manager and worker network response scanned for suppliers, references and prices; the Excel import, the delivery form and "No materials needed" in the browser. **v0.3.0:** the full manager → worker → manager workflow in two browsers; **task colours checked pixel by pixel** (each status, selection over a task colour, isolate, "No task colours" restoring the original pixels); a worker's network responses contain only their own tasks; access removed or changed while the page is open; historical versions show no colours; sign-out clears task data. **Earlier:** load, select, IFC data panel, hide/isolate/show all, error states, **no-egress proof** with detector self-checks, CSP enforcement, upload → ingest → reopen, stored data agrees with the viewer, signing out closes the open model | `npm run test:e2e` |
| Documentation screenshots (Playwright, on demand) | seeds the demo data and captures screenshots 01–08 (`screenshots.spec.ts`), 09–17 (`logistics-demo.spec.ts`) and 18 (`logistics-import.spec.ts`) | `SCREENSHOTS=1 npx playwright test <spec>` |
| Deployment (CI job `compose`) | builds and starts the Compose stack and tests it over HTTPS: health checks, authentication, proxy limits, upload and background ingestion, the manager → worker workflow (API and browser), the logistics workflow (roles, Excel template → upload → preview → confirmation, requirement, approval, partial receipt, reservation, worker readiness, issue, no commercial data for managers and workers, `verify_inventory`), persistence across restarts, backup → delete everything → restore with the stock and ledger checked again ([details](deploy/README.md#how-it-is-verified)) | GitHub Actions |
| Lint and checks | ruff, migrations up to date, Django deployment checks, TypeScript `strict` | see [backend/README.md](backend/README.md), `npm run typecheck` |

The end-to-end tests run against the **production build** and a real backend on a throwaway database, and use
synthetic models only. CI therefore needs no private data. GitHub Actions runs the backend, viewer and Compose
jobs on each push ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)); the backend runs on PostgreSQL 17
there, and on PostgreSQL 16 on the development VM (14 up to v0.5.0).

Node.js versions: CI runs Node 24; development and the local test runs used Node 26. `package.json` allows 22.12+,
24 and 26. The commands above work on all of them. Pass `node --test` a test file rather than a directory: Node 26
searches inside a directory argument, while Node 22 and 24 treat it as a file pattern that matches no test file.

## Architecture

```mermaid
flowchart LR
  subgraph Browser["apps/viewer (browser)"]
    F[".ifc file<br/>(guest: File API, stays in tab)"] --> M["main.ts + workspace shell<br/>hash routes, module registry"]
    M --> E["ViewerEngine interface<br/>(GlobalId at the boundary)"]
    E --> T["ThatOpenEngine<br/>Fragments; task colours<br/>composited with selection"]
    M --> W["Project pages<br/>Overview · 3D model · Tasks · Members"]
    M --> L["Logistics pages<br/>Overview · Requirements · Materials ·<br/>Deliveries · Import; readiness in<br/>task table, drawer, cards, 3D panel"]
  end
  subgraph Host["deploy/ (Docker Compose, one host)"]
    NG["web: nginx<br/>HTTPS, viewer build,<br/>upload streaming, limits"]
    subgraph Django["backend/ (Django + DRF)"]
      API["api: gunicorn<br/>session auth + CSRF,<br/>role checks per route"]
      LG["logistics app<br/>services (writes) · queries (role-shaped reads)<br/>readiness + estimates (SQL) · Excel importer"]
      WK["worker: ingest_worker<br/>IfcOpenShell, child process per file"]
    end
    DB[("db: PostgreSQL 17<br/>projects, members, versions,<br/>element snapshots, stable references,<br/>tasks + append-only history,<br/>materials, deliveries, requirements,<br/>append-only inventory ledger;<br/>triggers keep stock counters")]
    FS[("ifc_storage volume<br/>files by SHA-256")]
  end
  W -- "/api (same origin)" --> NG
  L -- "/api (same origin)" --> NG
  NG --> API
  API --> LG
  LG --> DB
  API --> DB
  API --> FS
  WK --> DB
  WK --> FS
```

A task points at a stable element reference (`BimObject`), never at a file position, so it survives new model
versions ([ADR-002](docs/adr/002-data-model-and-identity.md)). Roles, the task lifecycle, history privacy and the
lock order are in [ADR-003](docs/adr/003-roles-tasks-and-history.md). Materials hang on tasks, not on IFC
elements; stock is the sum of an append-only ledger whose counters are kept by database triggers, and readiness
is computed from reservations in SQL ([ADR-004](docs/adr/004-logistics-ledger-and-readiness.md)). The server
decides what each user may see; the browser never filters for authorization.

```
apps/viewer/            Vite + TypeScript app (no UI framework)
  src/engine/           ViewerEngine interface, That Open adapter (+ normaliser, task colours), ifc-lite adapter (benchmark)
  src/ui/               property panel, spatial tree, account pages, workspace pages (overview, tasks, members), task panel
  src/logistics/        Logistics workspace pages, the task Materials section, readiness and quantity wording
  src/api/              API client (+ logistics client), stored data → ElementInfo mapping and comparison
  tests/unit, tests/e2e, tests/fixtures/demo-house.ifc (+ expected values)
backend/                Django project
  config/               settings from environment variables or secret files, gunicorn settings, health check
  projects/             projects, members and roles, models, versions, file storage, upload, auth, demo data
  bim/                  IfcOpenShell extraction, element snapshots and stable references, ingestion, worker
  tasks/                tasks, status workflow, history, summary, 3D colour overlay
  logistics/            materials, suppliers, deliveries, requirements, inventory ledger and triggers, readiness,
                        estimates, role-shaped queries, Excel template and importer, verify_inventory, demo data
  demo/                 the synthetic Riverside Clinic model used by seed_demo
  tests/                pytest suite (PostgreSQL)
deploy/                 Compose file, Dockerfiles, nginx, init/demo/backup/restore scripts, smoke test
bench/                  benchmark harness, comparator, results (aggregates only)
tools/reference/        IfcOpenShell ground-truth extractor (uses backend/bim/ifc_extract.py)
tools/fixtures/         generators for the synthetic models
corpus/manifest.json    test corpus: sources + sha256 (files not committed)
docs/                   comparison report, ADR-001 to ADR-004, limitations, screenshots
```

## Limitations

The main limitations are listed below. The full list is in [docs/limitations.md](docs/limitations.md).
- **Construction management:**
  - Other users' changes appear after at most 30 seconds (polling), or at once with **Refresh**.
  - Tasks cannot be deleted or archived; they stay, with their history.
  - Only workers can be assignees, one per task.
  - No notifications (email or push), no attachments or photos, no scheduling or Gantt view.
  - Colours are shown on the current model version only.
- **Logistics:** not an ERP or warehouse system.
  - One unit per material, one currency, one stock location; no purchasing, batch numbers or barcode scanning.
  - Materials are linked to tasks, not to IFC quantities; readiness is text, not a 3D view mode.
  - Availability dates are estimates; only a reservation commits stock.
  - Excel imports are all or nothing (one bad row blocks the file), 1 MiB and 2,000 rows per sheet; receipts are
    always recorded in the app.
- **Accounts:** owners add existing users by username; there are no invitations, no password reset by email, and
  no "leave project" button.
- **Deployment:** a single host with a self-signed certificate by default; no high availability and no backup
  schedule. Compose is tested on GitHub's Ubuntu runners only.
- **Viewer:**
  - Only one model can be open at a time, and a saved model is converted in the browser on each open (no
    geometry cache).
  - `.ifczip` and ifcXML are not supported.
  - IFC4X3 containers such as `IfcRoadPart` show as `UNKNOWN`, a web-ifc mapping gap.
  - web-ifc runs single-threaded.
- **Ingestion:** memory grows with the file size (about 11 × the file); jobs above the configured limit fail
  rather than run. Rate limits keep counts consistent but are not denial-of-service protection.
- **AI assistant** ([CP4 report](docs/ai/cp4-report.md), [local-models.md](docs/ai/local-models.md)):
  - Its answers can be wrong or incomplete; check them against the cited data. It cannot delete tasks, change
    roles or post receipts, issues or corrections, and it never states prices or delivery values.
  - It needs a GPU with about 27 300 MiB of free memory (the measured peak of either model at the serving scripts'
    0.85 memory setting on a 32 GB GPU) and one model server on the same machine; it is not available in the
    Compose deployment (the Compose stack verified in CI runs without it).
  - The Finnish texts have not been reviewed by a native speaker.

## Roadmap

Nothing in this section is implemented yet.

v0.4.0 completed the platform's core flow: **IFC upload → verified element data → tasks on elements → materials
reviewed, reserved and issued for each task → each worker sees their elements in 3D and whether their materials
are ready → the manager sees the progress.** v0.5.0 added the AI assistant on top of its permission-checked read
functions and services ([above](#ai-assistant-v050)). The next milestones build on it:

- **Service, continued:** PDF manuals and answers from them ([approved scope](docs/service/cp0-approved-decisions.md)).
  Assets, work orders, recurring plans and the service overlay are [in development](#service-management-v060-in-development).
- **A unified interface update** once these modules exist, and a geometry cache so saved models open faster.

"BIM-1" was the project's working name during the v0.1.0 work. It still appears in the historical
[comparison report](docs/viewer-comparison.md) and [ADR-001](docs/adr/001-viewer-choice.md).

## License

MIT for this project's own code ([LICENSE](LICENSE)). Third-party packages keep their own licenses, listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) (viewer) and
[backend/THIRD_PARTY_NOTICES.md](backend/THIRD_PARTY_NOTICES.md) (backend). That Open Components and Fragments are
MIT. web-ifc and ifc-lite are MPL-2.0. Django and Django REST Framework are BSD-3-Clause. IfcOpenShell
(LGPL-3.0-or-later) and psycopg (LGPL-3.0) are used as separately installed libraries. All are used unmodified.
gunicorn is MIT. The Compose deployment uses the official PostgreSQL (PostgreSQL License), nginx (BSD-2-Clause),
Python and Node.js images, unmodified.

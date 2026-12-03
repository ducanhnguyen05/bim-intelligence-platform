# BIM Intelligence Platform

**Connect building models with the work on site. A manager picks an element in the 3D model and assigns a task;
the worker sees their elements coloured by status in the whole building and reports progress; the manager sees
the progress in 3D and on the task board.**

BIM Intelligence Platform is an open-source, self-hosted platform that links building information models (BIM,
IFC files) with construction management. It is built in milestones:

| | Status |
|---|---|
| **IFC viewer** (v0.1.0) | **Implemented, tested and released.** Opens IFC files in the browser; a guest's file never leaves the computer. |
| **Projects and IFC ingestion backend** (v0.2.0, reliability fixes in v0.2.1) | **Implemented, tested and released.** Accounts, projects, stored IFC versions, IfcOpenShell extraction into PostgreSQL, stable element references. |
| **Construction management** (v0.3.0) | **Implemented and tested.** Owner, manager, worker and viewer roles; tasks on individual building elements with full history; task status colours in 3D; manager and worker workspaces. |
| **Deployment** (v0.3.0) | **Implemented and tested in CI.** Docker Compose with HTTPS, PostgreSQL 17, a separate ingestion worker, backup and restore, and an optional synthetic demo. |
| Logistics, service manuals, AI features | Planned for later milestones, not implemented. |

Changes per version: [CHANGELOG.md](CHANGELOG.md).

Everything in this README up to [Roadmap](#roadmap) describes what is implemented.

## Construction management in pictures

All screenshots show the synthetic demo project (*Riverside Clinic*, created by `manage.py seed_demo`) with
its demo accounts. Try it yourself with [one command](#quick-start).

| Manager: project overview | Manager: progress in 3D |
|---|---|
| ![Overview with task counts, completion, overdue and unassigned tasks](docs/screenshots/01-manager-overview.png) | ![The clinic with the roof hidden; elements coloured by task status; the distribution board selected with its two tasks](docs/screenshots/02-manager-3d-progress.png) |
| **Manager: task management** | **Manager: new task on a selected element** |
| ![Task table with filters and a blocked task's details and history](docs/screenshots/03-manager-tasks.png) | ![A ceiling light selected in 3D with the new-task form filled in](docs/screenshots/04-manager-new-task.png) |
| **Worker: the whole building, own elements coloured** | **Worker: own elements isolated** |
| ![The installer's view of the complete building: their three windows are coloured; their other task elements are inside](docs/screenshots/05-worker-3d-highlighted.png) | ![Only the installer's six task elements, in their status colours](docs/screenshots/06-worker-3d-isolated.png) |
| **Worker: task list on a phone** | **Owner: members and roles** |
| ![The installer's open tasks as cards with status buttons; an overdue door first](docs/screenshots/07-worker-mobile-tasks.png) | ![Members table with roles and open task counts](docs/screenshots/08-owner-members.png) |

Colours: 🟥 not started · 🟧 in progress · 🟪 blocked · 🟩
completed. The selection is cyan. An element with several tasks shows the most urgent status (blocked, then in
progress, then not started); it is green only when all its tasks are completed. **No task colours** in the task
panel brings back the model's own appearance at any time.

<sub>In the two manager 3D views and the task-creation view, the roof slab is hidden with the viewer's Hide tool to
show the installations inside. The worker's full-building view hides nothing.</sub>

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

### Deployment (v0.3.0)

[`deploy/`](deploy/README.md) runs the whole platform with Docker Compose: nginx with HTTPS, the Django API on
gunicorn, a separate ingestion worker with memory and CPU limits, PostgreSQL 17, persistent volumes, secrets as
files, health-checked startup, backup and restore scripts, and an optional demo. A CI job builds it and tests it
end to end on every push ([how](deploy/README.md#how-it-is-verified)).

## Quick start

**The full platform with demo data** (Docker with Compose v2, `bash`, `openssl`):

```bash
git clone https://github.com/ducanhnguyen05/bim-intelligence-platform.git
cd bim-intelligence-platform/deploy
./demo.sh
```

Then open <https://localhost:8443> (accept the self-signed certificate once) and sign in with an account that
`demo.sh` prints: `demo.manager` to plan and follow work, `demo.electrician` or `demo.installer` to see a
worker's view, `demo.owner` to manage members. The project is **Riverside Clinic (demo)**. Details, settings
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

### Backend ingestion (rerun for v0.3.0)

Each corpus file was uploaded, processed by the worker (IfcOpenShell 0.8.3, one child process per file, default
memory and concurrency limits) and stored in PostgreSQL 14. The stored rows were compared field by field with the
IfcOpenShell reference extractor on 50 sampled elements per file: **100 % agreement on every field of every
readable file**, and every element of the reference is stored. Times include the database transaction.
Development VM, one worker.

| Model | Size | Elements stored¹ | Ingest time | Peak memory |
|---|---:|---:|---:|---:|
| web-ifc `example` | 0.4 MB | 115 | 0.1 s | 184 MB |
| xBIM sample house | 2.3 MB | 60 | 0.2 s | 192 MB |
| Duplex | 2.4 MB | 218 | 0.3 s | 191 MB |
| AC20-FZK-Haus | 2.6 MB | 85 | 0.2 s | 188 MB |
| Private project A (anonymised) | 4.9 MB | 646 | 0.5 s | 213 MB |
| Digital Hub | 14.3 MB | 720 | 1.6 s | 303 MB |
| Viadotto Acerno (bridge) | 33.0 MB | 6,891 | 3.3 s | 318 MB |
| Schependomlaan | 49.3 MB | 3,635 | 5.9 s | 595 MB |
| ISSUE_098 (large model) | 72.9 MB | 11,298 | 11.3 s | 808 MB |
| KIT simple road (IFC4X3_RC2) | 0.4 MB | — | rejected at upload² | — |

¹ Elements plus spatial elements (site, building, storeys, spaces), so the counts are higher than the 3D element
counts above. ² IfcOpenShell cannot read the pre-release RC2 schema; the upload gets a readable "schema not
supported" message. Raw results: [`bench/results/ingest-v0.3.0.json`](bench/results/ingest-v0.3.0.json).
Extracted counts and field agreement are identical to v0.2.1
([`ingest-v0.2.1.json`](bench/results/ingest-v0.2.1.json)) and v0.2.0; the task features did not change
ingestion. Peak memory is about 11 × the file size + 150 MB; see [backend/README.md](backend/README.md#sizing)
for the limits this sets.

## Tests

| Suite | What | Command |
|---|---|---|
| Backend (pytest, real PostgreSQL), 479 tests | **v0.3.0:** the permission matrix over every API route for owner, manager, worker, viewer, stranger and anonymous users; membership rules (last owner, unassignment on removal or role change); every task status transition, required comments, history entries and their immutability (database trigger); a worker's data limited to their own tasks, including history after reassignment; database triggers refusing cross-project tasks; task-colour aggregation; removed and ambiguous elements, identity confirmation and its safeguards; row-version conflicts; **concurrency tests with real parallel sessions** (task creation vs. ingestion, reassignment vs. member removal, two last-owner demotions, two status updates, …); production settings from secret files, health check, worker heartbeat, demo data. **Earlier:** extraction golden test, upload validation and storage, ingestion transactions, revision reconciliation, failure at every stage, worker crash/timeout/stale-job recovery, CSRF refusal on every state-changing route, the v0.2.1 review regression tests | `pytest` (in `backend/`) |
| Backend corpus (local only), 11 tests | ingest every corpus file and compare with the IfcOpenShell reference | `pytest -m corpus` |
| Unit (Vitest), 36 tests | property normalisation, spatial tree conversion, file-type detection, render filtering, stored-vs-local comparison, task colours and legend, workspace routes | `npm test` |
| Comparator (node:test), 4 tests | the benchmark's scoring logic | `node --test bench/compare.test.mjs` (repo root) |
| End-to-end (Playwright), 30 tests | **v0.3.0:** the full manager → worker → manager workflow in two browsers; **task colours checked pixel by pixel** (each status, selection over a task colour, isolate, "No task colours" restoring the original pixels); a worker's network responses contain only their own tasks; access removed or changed while the page is open; historical versions show no colours; sign-out clears task data. **Earlier:** load, select, IFC data panel, hide/isolate/show all, error states, **no-egress proof** with detector self-checks, CSP enforcement, upload → ingest → reopen, stored data agrees with the viewer, signing out closes the open model | `npm run test:e2e` |
| Documentation screenshots (Playwright, on demand) | seeds the demo data and captures the eight screenshots above | `SCREENSHOTS=1 npx playwright test screenshots` |
| Deployment (CI job `compose`) | builds and starts the Compose stack and tests it over HTTPS: health checks, authentication, proxy limits, upload and background ingestion, the manager → worker workflow (API and browser), persistence across restarts, backup → delete everything → restore ([details](deploy/README.md#how-it-is-verified)) | GitHub Actions |
| Lint and checks | ruff, migrations up to date, Django deployment checks, TypeScript `strict` | see [backend/README.md](backend/README.md), `npm run typecheck` |

The end-to-end tests run against the **production build** and a real backend on a throwaway database, and use
synthetic models only. CI therefore needs no private data. GitHub Actions runs the backend, viewer and Compose
jobs on each push ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)); the backend runs on PostgreSQL 17
there, and on PostgreSQL 14 on the development VM.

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
  end
  subgraph Host["deploy/ (Docker Compose, one host)"]
    NG["web: nginx<br/>HTTPS, viewer build,<br/>upload streaming, limits"]
    subgraph Django["backend/ (Django + DRF)"]
      API["api: gunicorn<br/>session auth + CSRF,<br/>role checks per route"]
      WK["worker: ingest_worker<br/>IfcOpenShell, child process per file"]
    end
    DB[("db: PostgreSQL 17<br/>projects, members, versions,<br/>element snapshots, stable references,<br/>tasks + append-only history")]
    FS[("ifc_storage volume<br/>files by SHA-256")]
  end
  W -- "/api (same origin)" --> NG
  NG --> API
  API --> DB
  API --> FS
  WK --> DB
  WK --> FS
```

A task points at a stable element reference (`BimObject`), never at a file position, so it survives new model
versions ([ADR-002](docs/adr/002-data-model-and-identity.md)). Roles, the task lifecycle, history privacy and the
lock order are in [ADR-003](docs/adr/003-roles-tasks-and-history.md). The server decides what each user may see;
the browser never filters for authorization.

```
apps/viewer/            Vite + TypeScript app (no UI framework)
  src/engine/           ViewerEngine interface, That Open adapter (+ normaliser, task colours), ifc-lite adapter (benchmark)
  src/ui/               property panel, spatial tree, account pages, workspace pages (overview, tasks, members), task panel
  src/api/              API client, stored data → ElementInfo mapping and comparison
  tests/unit, tests/e2e, tests/fixtures/demo-house.ifc (+ expected values)
backend/                Django project
  config/               settings from environment variables or secret files, gunicorn settings, health check
  projects/             projects, members and roles, models, versions, file storage, upload, auth, demo data
  bim/                  IfcOpenShell extraction, element snapshots and stable references, ingestion, worker
  tasks/                tasks, status workflow, history, summary, 3D colour overlay
  demo/                 the synthetic Riverside Clinic model used by seed_demo
  tests/                pytest suite (PostgreSQL)
deploy/                 Compose file, Dockerfiles, nginx, init/demo/backup/restore scripts, smoke test
bench/                  benchmark harness, comparator, results (aggregates only)
tools/reference/        IfcOpenShell ground-truth extractor (uses backend/bim/ifc_extract.py)
tools/fixtures/         generators for the synthetic models
corpus/manifest.json    test corpus: sources + sha256 (files not committed)
docs/                   comparison report, ADR-001 to ADR-003, limitations, screenshots
```

## Limitations

The main limitations are listed below. The full list is in [docs/limitations.md](docs/limitations.md).
- **Construction management:**
  - Other users' changes appear after at most 30 seconds (polling), or at once with **Refresh**.
  - Tasks cannot be deleted or archived; they stay, with their history.
  - Only workers can be assignees, one per task.
  - No notifications (email or push), no attachments or photos, no scheduling or Gantt view.
  - Colours are shown on the current model version only.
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

## Roadmap

Nothing in this section is implemented yet.

v0.3.0 completes the platform's core flow: **IFC upload → verified element data → tasks on elements → each
worker sees their elements in 3D → the manager sees the progress.** The next milestones build on it:

- **Logistics:** deliveries and materials linked to building elements and locations.
- **Service:** operation and maintenance information for installed elements.
- **AI features**, such as questions in natural language over the verified BIM and task data.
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

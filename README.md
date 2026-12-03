# BIM Intelligence Platform

**Open IFC building models in the browser and inspect every element's data. As a guest, the file never leaves
your computer. Signed in, you can keep models in projects on your own server, with every element extracted into
PostgreSQL.**

BIM Intelligence Platform is an open-source project to connect building information models (BIM) with construction
management. It is built in milestones.

| | Status |
|---|---|
| **IFC viewer** (v0.1.0) | **Implemented, tested and released.** |
| **Projects and IFC ingestion backend** (v0.2.0, reliability fixes in v0.2.1) | **Implemented and tested.** Accounts, projects, stored IFC versions, IfcOpenShell extraction into PostgreSQL, stable element references, element data API, saved models in the viewer. Changes per version: [CHANGELOG.md](CHANGELOG.md). |
| Construction management (tasks per building element, worker views) | Planned, not implemented |
| AI features (questions over the model data) | Planned for a later milestone, not implemented |

Everything in this README up to [Roadmap](#roadmap) describes what is implemented.

The viewer works on its own as a web app with no server. You open an `.ifc` file and navigate the 3D model.
Clicking any wall, slab or door shows its IFC data: GlobalId, class, property sets, quantities, materials and
spatial container. The file is parsed with WebAssembly inside the browser tab. A Content-Security-Policy and
automated tests guarantee that a guest's file is never uploaded. Uploading happens only when a signed-in user
explicitly saves a file to a project.

![A selected window in the AC20-FZK-Haus model with its IFC property sets and quantities](docs/images/viewer-fzk-haus.png)

<sub>AC20-FZK-Haus sample model (Karlsruhe Institute of Technology), from web-ifc's public test files.</sub>

## Features

- **Local-only processing.** Files are read with the browser File API and parsed by WebAssembly (web-ifc). No server and no CDN are involved. An end-to-end test asserts that no request leaves the app's origin.
- **3D navigation.** Orbit, pan, zoom, and fit to the model or to the selection.
- **Selection.** Click in the 3D view or in the spatial tree. The selected element is highlighted.
- **Visibility.** Hide, isolate and show all, for a single element or for everything in a storey.
- **IFC data panel.** Shows GlobalId, class, name, description, spatial container, materials, property sets and quantity sets. Type-inherited sets are labelled *from type*. Missing data is shown as *not present in file* and never guessed.
- **Spatial structure tree.** Project → site → building → storey, with element lists grouped by IFC class. Lists load lazily, so 11,000-element models stay responsive.
- **Clear states.** Empty, loading (with progress) and error states, plus clear messages for non-IFC files and `.ifczip`.
- **Responsive layout.** The side panel stacks below the 3D view on narrow screens.
- **Keyboard shortcuts.** `Esc` clears the selection, `F` fits, `H` hides, `I` isolates and `S` shows all.

### Saved projects (v0.2.0, optional backend)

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
  future tasks will point to ([ADR-002](docs/adr/002-data-model-and-identity.md)).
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

## Quick start

Requirements: Node.js 22.12+ (or 24 / 26) and a browser with WebGL.

```bash
git clone https://github.com/ducanhnguyen05/bim-intelligence-platform.git
cd bim-intelligence-platform/apps/viewer
npm ci
npm run dev        # http://127.0.0.1:5174
```

Then click **Try the demo model**, or drop your own `.ifc` file onto the page.
For a production build, run `npm run build && npm run preview` (served at http://127.0.0.1:4173).

**With saved projects:** the viewer above, plus Python 3.12 and PostgreSQL 14+ for the backend. In short:

```bash
cd backend
python3.12 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.txt
cp .env.example .env && chmod 600 .env       # set DJANGO_SECRET_KEY, POSTGRES_PASSWORD, STORAGE_ROOT
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver 127.0.0.1:8000 &    # API
.venv/bin/python manage.py ingest_worker &               # processes uploads
cd ../apps/viewer && npm run dev                         # proxies /api to the backend
```

Then click **Sign in** → **Create one**. Database setup, configuration and the API are described in
[backend/README.md](backend/README.md).

## Demo walkthrough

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

IFC files are not committed. [`corpus/manifest.json`](corpus/manifest.json) lists each file's source and sha256.

### Backend ingestion (v0.2.1)

Each corpus file was uploaded, processed by the worker (IfcOpenShell 0.8.3, one child process per file, default
memory and concurrency limits) and stored in PostgreSQL 14. The stored rows were compared field by field with the IfcOpenShell reference extractor on 50
sampled elements per file: **100 % agreement on every field of every readable file**, and every element of the
reference is stored. Times include the database transaction. Development VM, one worker.

| Model | Size | Elements stored¹ | Ingest time | Peak memory |
|---|---:|---:|---:|---:|
| web-ifc `example` | 0.4 MB | 115 | 0.1 s | 188 MB |
| xBIM sample house | 2.3 MB | 60 | 0.2 s | 192 MB |
| Duplex | 2.4 MB | 218 | 0.3 s | 192 MB |
| AC20-FZK-Haus | 2.6 MB | 85 | 0.2 s | 190 MB |
| Private project A (anonymised) | 4.9 MB | 646 | 0.6 s | 214 MB |
| Digital Hub | 14.3 MB | 720 | 1.8 s | 308 MB |
| Viadotto Acerno (bridge) | 33.0 MB | 6,891 | 3.6 s | 320 MB |
| Schependomlaan | 49.3 MB | 3,635 | 6.7 s | 597 MB |
| ISSUE_098 (large model) | 72.9 MB | 11,298 | 12.1 s | 807 MB |
| KIT simple road (IFC4X3_RC2) | 0.4 MB | — | rejected at upload² | — |

¹ Elements plus spatial elements (site, building, storeys, spaces), so the counts are higher than the 3D element
counts above. ² IfcOpenShell cannot read the pre-release RC2 schema; the upload gets a readable "schema not
supported" message. Raw results: [`bench/results/ingest-v0.2.1.json`](bench/results/ingest-v0.2.1.json).
Extracted counts and field agreement are identical to v0.2.0
([`ingest-v0.2.0.json`](bench/results/ingest-v0.2.0.json)); times are within ±5 % and peak memory within +10 MB.
Peak memory is about 11 × the file size + 150 MB; see [backend/README.md](backend/README.md#sizing) for the
limits this sets.

## Tests

| Suite | What | Command |
|---|---|---|
| Backend (pytest, real PostgreSQL), 233 tests | extraction golden test against the demo model's expected values, upload validation and storage, ingestion transactions, re-upload and revision reconciliation, failure at every stage, worker crash/timeout/stale-job recovery, **permission matrix over every API route**, CSRF refusal on every state-changing route, API responses; **v0.2.1 regression tests** for every review finding (stale worker attempts, upload vs. garbage collection with real concurrent sessions, identity flags, database constraints, 0 bytes read for rejected uploads, memory/concurrency/queue limits, proxy-aware throttling, controlled 4xx answers for the tested malformed and concurrent requests) | `pytest` (in `backend/`) |
| Backend corpus (local only), 11 tests | ingest every corpus file and compare with the IfcOpenShell reference | `pytest -m corpus` |
| Unit (Vitest), 30 tests | property normalisation (IFC2X3/IFC4 type links, same-named sets, absent values), spatial tree conversion, file-type detection, render filtering, stored-vs-local comparison | `npm test` |
| Comparator (node:test), 4 tests | the benchmark's scoring logic | `node --test bench/compare.test.mjs` (repo root) |
| End-to-end (Playwright), 22 tests | load, click-to-select with pixel-checked highlight, IFC data panel, hide/isolate/show all, storey isolate, error states, demo model, **no-egress proof**, CSP enforcement, detector self-checks, benchmark engine smoke test; **with the backend:** register → project → upload → ingest → reopen, stored data agrees with the viewer for every demo element, other users get 404, a signed-in user's local file is uploaded only after Save to project, a truncated upload fails with a readable message, signing out closes the open model (also mid-download and when the logout request fails). The no-egress proof runs with the backend up, so it also shows that a guest sends nothing to it | `npm run test:e2e` |
| Lint and checks | ruff, migrations up to date, Django deployment checks, TypeScript `strict` | see [backend/README.md](backend/README.md), `npm run typecheck` |

The end-to-end tests run against the **production build** and a real backend on a throwaway database, and use the
synthetic demo model. CI therefore needs no private data. GitHub Actions runs everything on each push ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

Node.js versions: CI runs Node 24; development and the local test runs used Node 26. `package.json` allows 22.12+,
24 and 26. The commands above work on all of them. Pass `node --test` a test file rather than a directory: Node 26
searches inside a directory argument, while Node 22 and 24 treat it as a file pattern that matches no test file.

## Architecture

```mermaid
flowchart LR
  subgraph Browser["apps/viewer"]
    F[".ifc file<br/>(guest: File API, stays in tab)"] --> M["main.ts<br/>UI state, hash routes"]
    M --> E["ViewerEngine interface<br/>(GlobalId at the boundary)"]
    E --> T["ThatOpenEngine<br/>That Open Components + Fragments"]
    T --> N["thatopen-normalize.ts<br/>→ ElementInfo (present | absent)"]
    N --> P["Property panel + spatial tree<br/>(textContent only)"]
    M --> A["Account pages + Stored in project<br/>(signed in only)"]
  end
  subgraph Server["backend/ (Django + DRF, 127.0.0.1)"]
    API["REST API<br/>session auth + CSRF"]
    WK["ingest_worker<br/>IfcOpenShell, child process per file"]
    DB[("PostgreSQL<br/>projects, versions,<br/>element snapshots (JSONB),<br/>stable references")]
    FS[("File store<br/>by SHA-256")]
  end
  A -- "/api, same origin" --> API
  API --> DB
  API --> FS
  WK --> DB
  WK --> FS
```

```
apps/viewer/            Vite + TypeScript app (no UI framework)
  src/engine/           ViewerEngine interface, That Open adapter (+ normaliser), ifc-lite adapter (benchmark)
  src/ui/               property panel, spatial tree, account and project pages, stored-data section
  src/api/              API client, stored data → ElementInfo mapping and comparison
  tests/unit, tests/e2e, tests/fixtures/demo-house.ifc (+ expected values)
backend/                Django project
  config/               settings from environment variables
  projects/             projects, models, versions, file storage, upload, auth, permissions
  bim/                  IfcOpenShell extraction, element snapshots and stable references, ingestion, worker
  tests/                pytest suite (PostgreSQL)
bench/                  benchmark harness, comparator, results (aggregates only)
tools/reference/        IfcOpenShell ground-truth extractor (uses backend/bim/ifc_extract.py)
tools/fixtures/         generator for the synthetic demo model
corpus/manifest.json    test corpus: sources + sha256 (files not committed)
docs/                   comparison report, ADR-001 (viewer), ADR-002 (data model and identity), limitations
```

## Limitations

The main limitations are listed below. The full list is in [docs/limitations.md](docs/limitations.md).
- IFC4X3 containers such as `IfcRoadPart` show as `UNKNOWN`, a web-ifc mapping gap.
- web-ifc runs single-threaded.
- Units are shown as stored.
- Only one model can be open at a time.
- `.ifczip` and ifcXML are not supported.
- Backend: every project member is an owner (no sharing yet), no password reset, no geometry caching (a saved
  model is converted in the browser on each open), and no packaged deployment yet.
- Backend extraction memory grows with file size (about 11 × the file); jobs above the configured limit fail
  rather than run. Rate limits keep counts consistent but are not denial-of-service protection; that belongs to
  the reverse proxy.

## Roadmap

Nothing in this section is implemented yet.

v0.2.0 delivered the first half of the platform's core flow: **IFC upload → backend ingestion (IfcOpenShell) → BIM
object records in PostgreSQL**. The next milestone builds on it:

**management assigns tasks to elements → each worker sees their assigned elements highlighted in 3D.**

- **Tasks** reference the stable element references from v0.2.0, never IFC data, so they survive model revisions
  ([ADR-002](docs/adr/002-data-model-and-identity.md)).
- **Highlighting** uses the viewer's existing multi-element `select(globalIds[])` and `isolate(globalIds[])`.
- **Project sharing** with the reserved `viewer` role, so workers can see a project without editing it.
- **Docker Compose** for a one-command self-hosted install, and Fragments caching so saved models open faster.

AI features, such as natural-language questions over the BIM data, are planned for later milestones. They will be built on this verified data
layer.

"BIM-1" was the project's working name during the v0.1.0 work. It still appears in the historical
[comparison report](docs/viewer-comparison.md) and [ADR-001](docs/adr/001-viewer-choice.md).

## License

MIT for this project's own code ([LICENSE](LICENSE)). Third-party packages keep their own licenses, listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) (viewer) and
[backend/THIRD_PARTY_NOTICES.md](backend/THIRD_PARTY_NOTICES.md) (backend). That Open Components and Fragments are
MIT. web-ifc and ifc-lite are MPL-2.0. Django and Django REST Framework are BSD-3-Clause. IfcOpenShell
(LGPL-3.0-or-later) and psycopg (LGPL-3.0) are used as separately installed libraries. All are used unmodified.

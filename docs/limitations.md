# Known limitations (v0.2.0)

Everything here was observed and measured on the test corpus (`corpus/manifest.json`) or the synthetic demo model.
Viewer numbers are in [viewer-comparison.md](viewer-comparison.md); backend ingestion numbers are in
`bench/results/ingest-v0.2.0.json`.

## Scope (deliberately not in this version)

- No tasks, logistics, service manuals or AI features. v0.2.0 adds accounts, projects, stored IFC files and
  extracted element data; nothing else.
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

## Backend: projects, storage and ingestion (v0.2.0)

- **Roles.** Every project member is an owner. The `viewer` role exists in the schema but is not used yet; there is
  no way to invite another user to a project. Projects are private to their creator.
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
- **Uploads go to one server process.** Files are streamed to disk and hashed while uploading; the limit is
  `MAX_UPLOAD_MB` (500 MB by default). `.ifczip` and ifcXML are rejected. A truncated file (no
  `END-ISO-10303-21;`) fails in the worker with a readable message.
- **No geometry is cached.** Reopening a saved model downloads the original IFC and converts it in the browser
  again (about 9 s for the 73 MB file); Fragments caching is planned.
- **Extraction is single-threaded per file.** Measured: 12.6 s and 0.8 GB peak memory for the 73 MB file
  (11,298 elements). Several `ingest_worker` processes can run in parallel.
- **Re-extraction.** Changing the extractor does not update stored versions; there is no command to re-extract a
  version yet. Retry applies only to failed versions; to re-extract a ready one, upload the file to a new model.
- **Deleting** a project deletes its rows; the stored files stay until `manage.py gc_files` is run.
- **No packaged deployment.** v0.2.0 documents a venv + PostgreSQL setup ([backend/README.md](../backend/README.md)).
  Docker Compose and a production reverse-proxy recipe are planned for v0.3.0.
- **Development database on the build VM** lives on the container's local disk and is lost if the container is
  reset; uploaded files are on persistent storage. Use `pg_dump` for anything worth keeping.

## Benchmark-only engine (ifc-lite)

`?engine=ifclite` exists only for the comparison benchmark. It has no batching or LOD (one draw call per element),
so it is not suitable for large models, and it is not optimised further.

## Test environment

- Headless Chromium on the development VM renders WebGL in software (SwiftShader). Load times are pessimistic, and
  frame rate is not measured. Check orbit smoothness on large models in a desktop browser.
- Interaction tests use the synthetic demo model, so CI needs no private data. The corpus benchmark and the corpus
  ingestion tests (`pytest -m corpus`) run only where the corpus files are present.

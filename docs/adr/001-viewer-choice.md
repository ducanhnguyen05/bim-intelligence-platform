# ADR-001: Browser IFC viewer library

- Status: **Accepted** (2026-12-03, by the project owner)
- Proposed: 2026-12-02
- Evidence: [viewer-comparison.md](../viewer-comparison.md); raw numbers in `bench/results/summary.json`,
  `bench/results/lookup-latency.json`, `bench/results/drawcalls.json`

## Context

BIM-1 needs a browser viewer that opens a local IFC without uploading it, renders it, lets the user pick an element
and shows that element's IFC data truthfully. It must work offline (no runtime CDN) and be open source.
Two candidates were measured behind one `ViewerEngine` interface on a 10-file corpus (0.4–73 MB; IFC2X3, IFC4,
IFC4X3) against IfcOpenShell as ground truth: That Open Components + Fragments (MIT, web-ifc MPL-2.0) and
ifc-lite (MPL-2.0).

## Decision

Use **That Open Components + Fragments** as BIM-1's primary viewer engine (the default in the app).
Keep the `ViewerEngine` interface so the engine can be replaced. Keep the ifc-lite adapter only as the benchmark
comparison engine behind `?engine=ifclite`, without further optimisation.

The decision rests on these measured results (median of 3 runs, headless Chromium, software WebGL):

| | That Open | ifc-lite |
|---|---|---|
| Corpus files loaded (10, IFC2X3 / IFC4 / IFC4X3) | 10 | 10 |
| Property agreement with IfcOpenShell (9 files × 50 elements) | 100 % on every field except 96 % spatial container on the IFC4X3 bridge file | 100 % |
| Load time, 73 MB IFC2X3 file | 9.3 s | 22.7 s |
| JS heap, 73 MB file | 113 MB | 428 MB |
| Draw calls per frame, 73 MB file | 259 | 29,566 |
| Requests leaving the app origin | 0 | 0 |

## Consequences

- Large models (49–73 MB) load 1.3–2.4× faster than with ifc-lite, with about a quarter of the JS heap on the
  largest file, and render with batched, culled draw calls (259 vs 29,566).
- We own four workarounds in `src/engine/thatopen.ts`: self-hosted WASM and worker, all `IfcElement` subclasses
  added to the import allowlist, IFC2X3 door/window styles added, and level-by-level property fetching. The
  benchmark guards each of them; re-run it on every dependency upgrade.
- Known gap: containers of some IFC4X3 infrastructure classes (`IfcRoadPart`) show as "UNKNOWN".
- web-ifc runs single-threaded until its multithreaded build works with our bundler.
- Small files load slightly slower than with ifc-lite (by up to about 0.6 s).

## Alternatives considered

- **ifc-lite**: equal correctness after two fixes, faster on small files, cleaner typed property API, and the best
  IFC4X3 handling. Rejected for the viewer because it has no viewer layer. Large models would need our own
  batching, instancing and LOD to stay interactive. Kept as a candidate for data-only extraction later.
- xeokit (AGPL) and BIMsurfer: not measured this week. The architecture plan (kept outside this repo) prioritised
  That Open and ifc-lite.

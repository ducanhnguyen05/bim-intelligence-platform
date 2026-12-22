# Project handover

Last update: 2026-12-22 (v0.6.0 CP3.1 done: operational documents, rolled out to the development system; waiting for
owner review).
Agent rules are in [CLAUDE.md](../CLAUDE.md). Machine paths, scripts, backups and private models are in the private
handover outside Git (CLAUDE.md says where).

## Baseline
- Released version **v0.5.0**: branch `main`, tag `v0.5.0`, commit `677768f`.
- v0.6.0 is in development on the branch `feature/v0.6.0-service-management`, pushed by the owner; CI passed on
  `30038e0` (run 51040049195). The
  [approved decisions](service/cp0-approved-decisions.md) apply; the [CP0 review](service/cp0-architecture-review.md) is
  the research behind them.
- CP0.1 (PostgreSQL 16.16) is accepted ([report](service/cp01-postgresql-upgrade.md)).
- CP1 is accepted ([report](service/cp1-report.md)).
- CP2 is finished ([report](service/cp2-report.md)), HEAD `30038e0`. The owner accepted its defaults. Its held-location
  gap ("Show in 3D" enabled for held locations) is fixed in `12ede2f`.
- CP3.0 (research and design) is finished ([report](service/cp30-document-architecture-review.md)). The owner approved
  its decisions ([CP3-D1 to D12](service/cp30-approved-decisions.md)).
- **CP3.1 is finished and waits for owner review** ([report](service/cp31-report.md)): S1–S7 built, S8 deferred. The owner
  pushed it up to `67c8367`; CI failed there. The two corrections the owner approved are local commits, not pushed:
  `97b471b` (pypdf in CI's test lock file) and `cf939f7` (viewer: an app fix and test timing; CI job limit 35 min).

## Implemented (v0.1.0 to v0.5.0)
| Module | Reference |
|---|---|
| IFC viewer: selection, properties, isolate and hide | [ADR-001](adr/001-viewer-choice.md) |
| Projects, model versions, ingestion, stable BIM element identity | [ADR-002](adr/002-data-model-and-identity.md) |
| Roles, construction tasks and their history, status colours in 3D | [ADR-003](adr/003-roles-tasks-and-history.md) |
| Logistics: materials, stock ledger, deliveries, readiness, Excel import | [ADR-004](adr/004-logistics-ledger-and-readiness.md) |
| Local AI assistant: grounded answers, 3D references, proposals the user confirms | [ADR-005](adr/005-local-ai-assistant.md) |
| v0.6.0 CP1, unreleased: service roles, assets, work orders, requests, records, Service workspace, property tabs | [ADR-006](adr/006-service-management.md) (accepted) |
| v0.6.0 CP2, unreleased: maintenance plans, scheduler, due list, location confirmation, 3D service colours, Harbour Workshop demo | [ADR-006, CP2](adr/006-service-management.md#cp2-recurring-maintenance) (proposed) |
| v0.6.0 CP3.1, unreleased: service documents (PDF revisions, review and publication, links, equipment types, warranty evidence, page text search) | [ADR-007](adr/007-service-documents.md) (proposed) |

Known limitations: [limitations.md](limitations.md). Release notes: [release-v0.5.0.md](release-v0.5.0.md)
(its gate checkboxes are from before the release).

## Test status
Code of the CP3.1 branch. All runs on PostgreSQL 16.16. Details: [CP3.1 report](service/cp31-report.md#7-tests).

| Check | Result | Date |
|---|---|---|
| Backend pytest | 2592 passed, 12 deselected (CP2: 2157; CP1: 1957); 3 tests added after it, then 1407 passed in the document, permission and service-due modules | 2026-12-22 |
| ruff, Django check, migration drift, deployment checks | clean | 2026-12-22 |
| Viewer typecheck and unit tests | clean, 80 passed (CP2: 75) | 2026-12-22 |
| Playwright e2e (scripted AI provider) | 62 passed, 4 skipped by design (CP2: 55 and 3); race and plan tests also 3× each, all passed | 2026-12-22 |
| Browser smoke tests after the live migration: old demo accounts; CP2 service roles; CP3.1 documents | all passed (37, 51 and 47 checks) | 2026-12-22 |
| **Real** Qwen3.5-9B | not run in CP3.1 (no model feature changed); last run 2026-12-21 for CP2 | – |
| CI on `67c8367` (PostgreSQL 17), run 51186689829 | Compose **passed**; backend **failed** (pypdf missing from `requirements-dev.txt`, fixed locally, clean-venv suite 2595 passed); viewer **failed** (browser-test timeouts, see-through race, job time limit; fixed locally in `cf939f7`, including an app defect: "Show normally" pressed while a see-through was still being drawn left it on) ([report §11](service/cp31-report.md#11-ci-correction-after-the-owners-push-2026-12-22)) | 2026-12-22 |
| Held-out evaluation, Qwen3.5-9B | 95 and 96 of 100 ([CP4 report](ai/cp4-report.md)) | 2026-12-06 |

`assistant.spec.ts:89` can exceed its time limit on a slow machine with a software renderer (seen on 2026-12-10). The
real-model check is a smoke test, not a measure of quality; tests with the scripted ("fake") provider say nothing about
the model.

## Environment
- The development database is restored and consistent. API, worker and viewer run natively, without Docker.
- Local AI works on an RTX PRO 4500 (32 GB) with the pinned environment. The served
  BF16 configuration needs native BF16 (in practice Ampere, compute capability 8.0, or newer), a matching driver and
  build, and about 27 300 MiB free. Other cards are untested. A Tesla V100 does not work.
- The database cluster and the model endpoint key do not survive a new container; the private handover has the steps.
- Backups: use the newest complete folder whose `SHA256SUMS` verify and whose manifest says `database=bim_platform`.
- The native development server is PostgreSQL 16.16 since 2026-12-11; Compose and CI use 17. Backups taken from it need
  PostgreSQL 16 or newer.
- The PostgreSQL 14.25 installation, cluster and backups are kept until the owner decides otherwise.
- The development database has the CP3.1 schema (since 2026-12-22) and two more synthetic projects, *Riverside Clinic
  service (demo)* (CP1) and *Harbour Workshop (demo)* (CP2, with synthetic documents since CP3.1). Their accounts and how
  to remove them are in the private handover. A verified backup was taken before and after each migration.
- The worker also extracts PDF text, between IFC jobs. `backend/.env` sets `DOCUMENT_DB_DISK_PATH` to the database's
  data directory so the 3 GiB database-disk reserve is enforced; without it the guard cannot check
  (`manage.py check` warns).
- Service documents cannot be deleted (CP3-D10); `documents_check` reports problems and deletes only old unreferenced
  files, and only with `--delete`.
- The ingestion worker also runs the maintenance scheduler (at start, then every 15 minutes). If it is stopped, no orders
  are created from plans, and managers see the scheduler as late.
- Backups are all on one persistent disk; there is no off-site copy.

No known blockers.

## Approved decisions
- Default model Qwen3.5-9B; gpt-oss-20b (effort medium) is the operator-selected alternative. One server at a time.
- The synthetic Riverside Clinic is the model for CI and AI evaluation. Two private IFC models are approved for local
  development only: unchanged, never committed, no public screenshots. Neither contains MEP equipment, so service and
  RAG work needs synthetic fixtures.

## Roadmap (approved direction)
- **v0.6.0**: service and maintenance management with RAG over PDF manuals, in checkpoints CP1 to CP5. CP0.1 and CP1 are
  done; CP2 (recurring plans, due list, service colours in 3D, held locations, Harbour Workshop) is finished; CP3.1
  (the PDF library) waits for review. Still to come, each with its own approval: CP4 embeddings, RAG and read-only
  service tools; CP4.1
  sharing bundles (required) and optional photos, shortage projection, monitoring and forecasts; CP5 release evaluation.
  Scope, order and rules: [approved decisions](service/cp0-approved-decisions.md).
- **v0.7.0**: unified UI/UX and viewer improvements.
- **v0.8.0**: deployment and portfolio demo.
- **v1.0.0**: final integration and release.

## CP2 summary
- **Implemented:** the items in the [report's table](service/cp2-report.md#1-verdict-and-scope): plans, scheduler, due
  list, location confirmation, 3D service colours, the Harbour Workshop demo, CI steps. Live since 2026-12-21.
- **Tested:** see the test table above. All 9 steps of the brief's browser walkthrough are automated
  (`service-plans.spec.ts`); 13 races on real PostgreSQL; rehearsed migration, live comparison, backup restored and
  compared ([rollout](service/cp2-report.md#6-live-rollout-and-recovery)).
- **Only proposed:** the CP2 part of ADR-006 and the decisions in the report's section 2 wait for the owner. Everything
  listed under CP3 to CP5 above.
- **Not run in CP2:** Compose and CI on PostgreSQL 17 (no Docker, no push). CI has since passed on `30038e0`
  after the owner's push, including the Compose backup–restore and scheduler checks.
- **Open:** native Finnish review (D9), personal-data retention (D10), off-site backups.

## CP3.0 summary
- **Implemented:** nothing. Research, measurements and design only.
- **Tested (isolated, outside the repository):** the CP2 held-location behaviour on a scratch cluster with the Harbour
  seed; pypdf 7.4.2 and pdfplumber 0.11.11 on synthetic PDFs; PostgreSQL full-text search on 60,000 synthetic pages.
- **Only proposed:** the `documents` app design, permission matrix, CP3.1 slices and decisions D1–D12 in the
  [report](service/cp30-document-architecture-review.md).
- **Found:** the container disk that holds the database is 99 % full; documents must not share the IFC file table
  because `gc_files` would delete them.

## CP3.1 summary
- **Implemented:** the CP2 held-location fix (`12ede2f`), then S1–S7 as in the
  [report's table](service/cp31-report.md#1-verdict-and-scope): the `documents` app, streamed upload with quota and disk
  guards, pypdf extraction in a limited child process, review and publication, links and equipment types, warranty
  evidence, page search, the viewer pages, the Harbour documents seed, CI and Compose steps, ADR-007 and screenshots.
  Live since 2026-12-22.
- **Tested:** see the test table above; rehearsed migration on a restored copy, live comparison, browser smoke tests,
  final backup restored and compared ([rollout](service/cp31-report.md#8-live-rollout-and-recovery)).
- **Only proposed:** ADR-007 and the decisions in the report's section 3 wait for the owner.
- **CI correction (after the owner's push):** implemented in `97b471b` and `cf939f7`, tested locally (clean-venv
  backend suite 2595 passed; Playwright 62 passed); CI itself runs only after the next push
  ([report §11](service/cp31-report.md#11-ci-correction-after-the-owners-push-2026-12-22)).
- **Not run:** the CI run on the corrected branch; real manufacturer PDFs.
- **Deferred:** S8, technician report submission.

## Next checkpoint
Owner review of CP3.1 and its CI correction, then a push so CI can confirm it. Recommended next: CP4 (document retrieval for the assistant), which needs its own approval,
including the embedding model and runtime. CP4 is not authorized.

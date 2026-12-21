# Project handover

Last update: 2026-12-21 (v0.6.0 CP2 done: recurring maintenance, BIM locations, 3D service colours; waiting for owner
review).
Agent rules are in [CLAUDE.md](../CLAUDE.md). Machine paths, scripts, backups and private models are in the private
handover outside Git (CLAUDE.md says where).

## Baseline
- Released version **v0.5.0**: branch `main`, tag `v0.5.0`, commit `677768f`.
- v0.6.0 is in development on the local branch `feature/v0.6.0-service-management` (not pushed). The
  [approved decisions](service/cp0-approved-decisions.md) apply; the [CP0 review](service/cp0-architecture-review.md) is
  the research behind them.
- CP0.1 (PostgreSQL 16.16) is accepted ([report](service/cp01-postgresql-upgrade.md)).
- CP1 is accepted ([report](service/cp1-report.md)).
- **CP2 is finished and waits for the owner's review** ([report](service/cp2-report.md)). Local HEAD after CP2: see the
  report's Git section (`cb7dd37` plus the report commit). CP3 is not authorized.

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

Known limitations: [limitations.md](limitations.md). Release notes: [release-v0.5.0.md](release-v0.5.0.md)
(its gate checkboxes are from before the release).

## Test status
Code of the CP2 branch. All runs on PostgreSQL 16.16. Details: [CP2 report](service/cp2-report.md#5-tests).

| Check | Result | Date |
|---|---|---|
| Backend pytest | 2157 passed, 12 deselected (CP1: 1957; v0.5.0: 1346) | 2026-12-21 |
| ruff, Django check, migration drift, deployment checks | clean | 2026-12-21 |
| Viewer typecheck and unit tests | clean, 75 passed (CP1: 70) | 2026-12-21 |
| Playwright e2e (scripted AI provider) | 55 passed, 3 skipped by design (CP1: 50 and 2) | 2026-12-21 |
| Browser smoke test after the live migration: old demo accounts; Harbour and service demo roles | all passed (37 checks; CP2 role checks) | 2026-12-21 |
| **Real** Qwen3.5-9B through the browser: 2 questions, 1 proposal (rejected) | passed, 2.2 to 12.6 s each | 2026-12-21 |
| Compose and CI (PostgreSQL 17) | **not run**: no Docker here, no push | – |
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
- The development database has the CP2 schema (since 2026-12-21) and two more synthetic projects, *Riverside Clinic
  service (demo)* (CP1) and *Harbour Workshop (demo)* (CP2). Their accounts and how to remove them are in the private
  handover. A verified backup was taken before and after each migration.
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
  done; CP2 (recurring plans, due list, service colours in 3D, held locations, Harbour Workshop) waits for review. Still
  to come, each with its own approval: CP3 PDF library; CP4 embeddings, RAG and read-only service tools; CP4.1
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
- **Not run:** Compose and CI on PostgreSQL 17 (no Docker, no push).
- **Open:** native Finnish review (D9), personal-data retention (D10), off-site backups.

## Next checkpoint
The owner reviews the [CP2 report](service/cp2-report.md) and the [screenshots](screenshots/service-cp2/README.md). The
recommended next step is CP3, the PDF library; it starts only with an approved scope and needs a separate approval for a
PDF parser package.

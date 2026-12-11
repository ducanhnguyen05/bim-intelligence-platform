# Project handover

Last update: 2026-12-11 (v0.6.0 CP0 decisions approved; no application code changed).
Agent rules are in [CLAUDE.md](../CLAUDE.md). Machine paths, scripts, backups and private models are in the private
handover outside Git (CLAUDE.md says where).

## Baseline
- Released version **v0.5.0**: branch `main`, tag `v0.5.0`, commit `677768f`.
- v0.6.0: design approved, **nothing implemented**. The [approved decisions](service/cp0-approved-decisions.md) apply; the
  [CP0 review](service/cp0-architecture-review.md) is the research behind them.
- Authorized now: **CP0.1 only**, the upgrade of the native development database. CP1 is not authorized.

## Implemented (v0.1.0 to v0.5.0)
| Module | Reference |
|---|---|
| IFC viewer: selection, properties, isolate and hide | [ADR-001](adr/001-viewer-choice.md) |
| Projects, model versions, ingestion, stable BIM element identity | [ADR-002](adr/002-data-model-and-identity.md) |
| Roles, construction tasks and their history, status colours in 3D | [ADR-003](adr/003-roles-tasks-and-history.md) |
| Logistics: materials, stock ledger, deliveries, readiness, Excel import | [ADR-004](adr/004-logistics-ledger-and-readiness.md) |
| Local AI assistant: grounded answers, 3D references, proposals the user confirms | [ADR-005](adr/005-local-ai-assistant.md) |

Known limitations: [limitations.md](limitations.md). Release notes: [release-v0.5.0.md](release-v0.5.0.md)
(its gate checkboxes are from before the release).

## Test status (all on commit `677768f`)
| Check | Result | Date |
|---|---|---|
| Backend pytest | 1346 passed, 12 deselected | 2026-12-10 |
| Viewer typecheck and unit tests | clean, 57 passed | 2026-12-10 |
| Playwright e2e (scripted AI provider) | 44 passed, 1 skipped by design, 1 timeout | 2026-12-10 |
| Browser smoke test, six demo roles | 36 of 36 | 2026-12-11 |
| **Real** Qwen3.5-9B through the browser: 2 questions, 1 proposal (rejected) | passed, 2.3 to 7.2 s each | 2026-12-11 |
| Held-out evaluation, Qwen3.5-9B | 95 and 96 of 100 ([CP4 report](ai/cp4-report.md)) | 2026-12-06 |

The e2e timeout is `assistant.spec.ts:89`, which exceeded its 240 s limit on a slower machine with a software renderer.
It passed there with `--trace off`. The full suites were not rerun on 2026-12-11. The three real-model checks are a smoke
test, not a measure of quality; tests with the scripted ("fake") provider say nothing about the model.

## Environment
- The development database is restored and consistent. API, worker and viewer run natively, without Docker.
- Local AI works on an RTX PRO 4500 (32 GB) with the pinned environment. The served
  BF16 configuration needs native BF16 (in practice Ampere, compute capability 8.0, or newer), a matching driver and
  build, and about 27 300 MiB free. Other cards are untested. A Tesla V100 does not work.
- The database cluster and the model endpoint key do not survive a new container; the private handover has the steps.
- Backups: use the newest complete folder whose `SHA256SUMS` verify and whose manifest says `database=bim_platform`.
- PostgreSQL 14, used by the native development server, reached end of life on 2026-11-12. Compose and CI use 17. The
  upgrade to 16.16 is CP0.1.

No known blockers.

## Approved decisions
- Default model Qwen3.5-9B; gpt-oss-20b (effort medium) is the operator-selected alternative. One server at a time.
- The synthetic Riverside Clinic is the model for CI and AI evaluation. Two private IFC models are approved for local
  development only: unchanged, never committed, no public screenshots. Neither contains MEP equipment, so service and
  RAG work needs synthetic fixtures.

## Roadmap (approved direction, **nothing implemented**)
- **v0.6.0**: service and maintenance management with RAG over PDF manuals, in checkpoints CP0.1 to CP5. Scope, order and
  rules: [approved decisions](service/cp0-approved-decisions.md).
- **v0.7.0**: unified UI/UX and viewer improvements.
- **v0.8.0**: deployment and portfolio demo.
- **v1.0.0**: final integration and release.

## Next checkpoint
CP0.1: upgrade the native development server to PostgreSQL 16.16, verify it and report. Then stop for the owner's review.

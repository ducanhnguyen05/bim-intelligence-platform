# v0.6.0 CP1: core service management, report

Date: 2026-12-11. Branch `feature/v0.6.0-service-management`, local only (nothing pushed, merged or tagged).
Brief: CP1 only. CP2 is not started.

**Verdict: GO for owner review.** Everything in the brief is implemented and tested. The open points are listed under
[Risks and open points](#risks-and-open-points). None blocks the review.

## What was built

| Requirement | Where | Tests |
|---|---|---|
| Roles Facility Manager (`facility_manager`) and Service Technician (`technician`); old roles unchanged | `projects/models.py`, `projects/access.py`, `projects/migrations/0007_service_roles.py`, viewer `api/client.ts`, `ui/workspacePages.ts` | `test_permissions.py` (seven roles, anonymous, stranger, two technicians), `test_service_migrations.py` |
| One authorization policy for lists, details, counts and writes | `service/policy.py`, `access.CAN` | `test_permissions.py`, `test_service.py` (access over time, hidden totals, other project) |
| Assets: register, bulk preview and confirm (≤ 200, all or none), edit, retire, replace, location hold | `service/services.py`, `service/read.py`, `service/api.py`; viewer `service/assetPages.ts`, `service/elementSection.ts` | `test_service.py`, `test_service_db.py`, `test_service_concurrency.py`, `service.spec.ts` |
| Work orders: kinds, statuses, assignment, acting for a technician, review defaults, no self-review | same; viewer `service/orderPages.ts`, `service/forms.ts` | `test_service.py` (status matrix, review rules), `test_service_db.py` (direct SQL), `service.spec.ts` |
| Completion records, rejection and resubmission, amendments, condition rule | same; viewer `service/views.ts`, `service/requestPages.ts` | `test_service.py`, `test_service_db.py`, `test_service_concurrency.py` |
| Defect and question requests, request board, one order per accepted defect, `request_id` replay | same; viewer `service/requestPages.ts` | `test_service.py`, `test_service_concurrency.py`, `service.spec.ts` |
| Append-only history, `row_version`, lock order, database guards | `service/models.py`, `service/migrations/0002_service_triggers.py`, `projects/locks.py` (4a to 4e) | `test_service_db.py`, `test_service_concurrency.py` (19 races) |
| Role change and removal release work | `projects/members.py`, `services.release_member` | `test_service.py`, `test_service_concurrency.py`, `service.spec.ts` |
| Identity review details hidden from the new roles | `bim/api.py`, `identity.review_details` | `test_service.py::test_service_roles_get_the_ifc_but_not_who_reviewed_it` |
| Assistant: no service tools; new roles get model tools only | `assistant/tools.py`, `context.py`, `orchestrator.py`, `api.py` | `test_service_assistant.py` (scripted provider) |
| Property tabs IFC / Tasks / Materials / Service | viewer `ui/propertyTabs.ts`, `logistics/elementMaterials.ts`, `main.ts`; backend `bim_object` filter on requirements | `service.spec.ts`, `test_logistics_api.py`, `tests/unit/service.test.ts` |
| Service workspace and My work, English and Finnish | viewer `service/`, `i18n/service.{en,fi}.ts` | `service.spec.ts`, unit tests |
| Separate synthetic demo | `service/management/commands/seed_service_demo.py` | `test_service_demo.py` |

Rules and reasons: [ADR-006](../adr/006-service-management.md). API: [backend/README.md](../../backend/README.md#service-management-v060).
User guide: [user-guide.md](user-guide.md). Limitations: [limitations.md](../limitations.md#service-management-v060-in-development).

### Decisions made in CP1

The brief left these open. Each one is recorded in ADR-006.

- Work cannot start without an assignee. Reassigning started work returns it to `open`.
- Work under review can be neither edited, reassigned nor cancelled.
- A manager acts for a technician only by naming them (`on_behalf_of`). The history shows both people.
- No self-review, owners included. A project needs a technician and a second owner or facility manager.
- Only preventive work can skip review, and only before the start and before any submission.
- The checklist is fixed once work has started.
- The asset's condition follows accepted work only, and only if that work is newer than the condition already known.
- A question is answered in writing. Only a defect becomes an order.
- A technician who loses the role loses unfinished work. Submitted work stays in review. If it is rejected, the order
  becomes open and unassigned.
- A member without a service role gets `403` for service ids, as elsewhere in the matrix; a technician gets `404` outside
  their scope.
- Spaces, storeys and openings cannot be assets.

### Where CP1 differs from the CP0 review

| CP0 | CP1 |
|---|---|
| `work_order_event` table | `service_event`, one history for assets, orders and requests |
| `records/{id}/amendments/` | `service-records/{id}/amendments/` |
| A single owner may approve their own work | Not allowed (approved decision D7) |
| Any accepted request creates an order | Only defects (brief) |
| Condition only | Also `condition_on` and `condition_entered_at`, needed for the condition rule |

### Not in CP1

All of these are deferred as the brief requires:
- recurring plans and the scheduler;
- due-date and service colours in 3D;
- confirming a held location again (CP1 only shows the hold);
- Harbour Workshop;
- PDFs and RAG;
- assistant service tools;
- sharing bundles;
- photos and analytics.

The approved future scope is unchanged ([approved decisions](cp0-approved-decisions.md)).

## Tests

All runs used PostgreSQL 16.16 on 2026-12-11. Write tests used pytest's own database or `bim_platform_e2e` on a scratch
cluster, never the live database.

| Check | Command | Result |
|---|---|---|
| Backend, full normal selection | `pytest -q` | **1957 passed, 12 deselected**, 214 s (baseline 1346 / 12; the same 12 deselected by the configuration) |
| Lint and format | `ruff check . && ruff format --check .` | clean |
| Django check, migration drift | `manage.py check`, `makemigrations --check --dry-run` | no issues, no changes |
| Deployment checks | `check --deploy --fail-level WARNING` with the CI settings | no issues (1 silenced, as before) |
| Viewer typecheck | `npm run typecheck` | clean |
| Viewer unit tests | `npm test` | **70 passed** (baseline 57) |
| Playwright, full normal suite | `npm run test:e2e` | **50 passed, 2 skipped**, 8.2 min (baseline 45 passed, 1 skipped). The 5 new tests are in `service.spec.ts`. Skipped: the two opt-in screenshot generators |
| Frozen v0.5.0 evidence | `sha256sum -c` against the hashes taken before CP0.1 | all of `bench/` and `docs/ai/` unchanged (406 tracked files hashed). Changed on purpose: `docs/PROJECT_HANDOVER.md` and `docs/limitations.md` (new service section) |
| Inventory and storage, live | `verify_inventory`, `storage_check` | consistent (11 materials, 15 ledger rows), 0 problems |

No test was removed, weakened or rerun until it passed. During development, one expectation in the new browser test
(404 where the design gives 403) and one step of the screenshot script were wrong. I fixed them, and the final full run
passed on the first attempt.

**Not run here:** the Compose deployment and CI (PostgreSQL 17). Docker is not available on this machine, and CI runs only
after a push, which needs approval. The migrations use plain SQL and PL/pgSQL with nothing version-specific, so they are
expected to work on 17, but that is untested.

### Browser walkthrough (`apps/viewer/tests/e2e/service.spec.ts`)

| Step of the brief | Test step | Shown |
|---|---|---|
| 1 | Owner gives the roles on the Members page (one by mistake, then corrected); the facility manager registers the door selected in 3D | yes |
| 2 | Inspection created with a checklist and assigned to technician A | yes |
| 3 | A starts, reports a defect, submits; the manager sends it back; A submits again; the manager approves | yes |
| 4 | The defect is accepted; exactly one corrective order, for technician B | yes |
| 5 | B starts, blocks, resumes, submits work, checklist, condition and parts | yes |
| 6 | The owner approves; a correction is added and the record stays unchanged | yes |
| 7 | Each technician sees only their own records; old roles have no Service tab or data; the owner sees all four tabs; Finnish | yes, plus a locally opened file without tabs |
| 8 | Stale edits keep the input; lost assignment and lost role close the page; bulk registration all or none | yes |

**Not covered by a browser test:** retiring and replacing an asset; answering a question, asking back, replying and
withdrawing a request. These pages exist, and the backend tests cover the operations.

### Real model

The existing smoke test ran after the migration on the live site with Qwen3.5-9B. It covered:
- an old role's read-only question (6.3 s);
- references highlighted in 3D (5.6 s);
- a proposal, which was rejected (2.0 s).

All passed. This is a smoke test, not a quality measure. The new roles' limits were tested with the scripted provider
only.

## Live rollout

1. Writers stopped with the project's scripts.
2. Fresh backup, checksums verified.
3. The backup was restored into a new, isolated PostgreSQL 16 cluster. The restored copy matched the live database line
   for line.
4. The three migrations ran on that copy. The inventory was consistent. Of 980 reads, only one changed: the owner's member
   list, which now includes open work orders.
5. The same migrations ran on the live database, which then matched the copy (only the migration timestamps differ).
   `migrate --check`, `check`, `verify_inventory` and `storage_check` were clean.
6. The services were started with the normal scripts. The browser smoke test with the old demo accounts and the real-model
   smoke test both passed.
7. The service demo was created as a separate synthetic project. The original demo project's 980 reads stayed identical.
8. With writers stopped again: a new backup, restored into another new cluster and compared. All table data, sequences,
   columns, indexes, triggers, functions and owners matched. 16 CHECK constraints from the new migrations differ only in
   how PostgreSQL prints the casts after a restore; they are identical once normalized, and the restored copy still refused
   an invalid role. The storage archive matched live storage, and all 3300 reads matched.

A second backup was taken by mistake a few seconds after step 8, with services running. It is complete and was kept, but
not compared. The backups and logs are outside Git. The private handover says where.

During development the live API and viewer reloaded the uncommitted CP1 code while the database still had the v0.5.0
schema. Nothing was written: the API log shows no errors, and failed writes would have rolled back. I switched the live
API and web to a separate copy of the accepted version until the migration. The private handover now warns about this.

## Demo

On the development machine, open the viewer (port 5174, forwarded) and sign in with one of the `service.*` accounts.
Their passwords are in a private file outside Git; the private handover names it. Then open the project *Riverside Clinic
service (demo)*.

| Account | Role |
|---|---|
| service.owner | Owner |
| service.manager | Facility Manager |
| service.technician-a, service.technician-b | Service Technicians |
| service.site-manager, service.worker, service.logistics, service.viewer | Old roles, no service data |

The project contains 6 assets, 7 work orders in every state, and 3 requests. It is synthetic and has AI disabled. Remove it
with `seed_service_demo --remove`, then `gc_files`. This deletes only that project and these accounts.

## Screenshots

Thirteen pictures of the synthetic demo are in [docs/screenshots/service-cp1/](../screenshots/service-cp1/README.md):
- asset register and asset detail;
- 3D selection with the Service tab, and registration from 3D;
- request board, and converting a defect to an order;
- review, and a record with a correction;
- technician's My work and completion form;
- the owner's four property tabs, and a worker without the Service tab.

No older screenshot was changed.

## Git

Commits after `b2b3966` (CP0.1), in order:

| Commit | Content |
|---|---|
| `fe24c4f` | Roles, service domain and migrations |
| `f83f0c1` | REST API; role limits for identity reviews and the assistant |
| `5bdb261` | Backend tests |
| `c930091` | Logistics: requirements filtered by element (for the Materials tab) |
| `c83a577` | Viewer: service pages, My work, property tabs |
| `a9cca90` | Synthetic service demo command |
| `7a4f849` | Viewer tests |
| `5b2bd67` | ADR-006, API reference, guide, limitations |
| `94daf3b` | Screenshots |
| next | This report and the handover |

In total: 84 files changed, about 10 100 lines added and 70 removed. About a quarter of it is tests. No dependency was changed. The
working tree is clean after the last commit.

## Risks and open points

- **Two people are needed for reviewed work.** This is deliberate (D7), but a very small team cannot finish such work.
- **Location hold is display only** until CP2.
- **Untranslated text.** Finnish is not reviewed by a native speaker (D9). Server error messages, the Members page and the
  Materials tab are English only.
- **Visible metadata.** Order numbers are sequential. Free text is not checked for personal data (D10 still open).
  `uploaded_by` of model versions stays visible to all members, as in v0.5.0.
- **Untested platforms:** Compose and CI on PostgreSQL 17.
- **Backups** are all on one disk, with no off-site copy.
- **Rollback to v0.5.0** means restoring the last backup without the service schema. Service data written after it would
  be lost. The migrations can be reversed only while no assets and no new-role members exist.

## Next

The owner reviews this report and the screenshots. CP2 needs a separate approval.

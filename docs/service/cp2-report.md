# v0.6.0 CP2: recurring maintenance, BIM locations and 3D service colours, report

Date: 2026-12-21. Branch `feature/v0.6.0-service-management`, local only (nothing pushed, merged or tagged).
Brief: CP2 only. CP3 is not started.

## 1. Verdict and scope

**Verdict: GO for owner review.** Everything in the CP2 brief is implemented, tested and rolled out to the local
development system. The open points are in [section 8](#8-deviations-decisions-defects-and-what-was-not-verified). None
blocks the review.

| Requirement | Where | Tests |
|---|---|---|
| Maintenance plans: calendar or after completion, interval 1–120 days/weeks/months/years, lead time 0–90 days (default 14), states, reasons, `row_version`, nothing deleted | `service/models.py`, `service/plans.py`, `service/migrations/0003_maintenance_plans.py`, `0004_plan_triggers.py` | `test_service_plans.py` (34, including direct SQL against the guards), `test_service_migrations.py` |
| Date arithmetic: fixed calendar with month-end clamping, lead window, missed dates, pause and resume, completion-based next date | `service/recurrence.py` | `test_service_recurrence.py` (7, including leap day and month end), `test_service_plans.py` |
| Scheduler: one function for the worker (at start, then every 15 minutes) and `manage.py service_tick` (`--dry-run`, `--json`, `--date` on test databases only); one transaction per plan; health shown to managers | `service/scheduler.py`, `bim/worker.py`, `service/management/commands/service_tick.py` | `test_service_plans.py`, `test_service_plan_concurrency.py` (13 races) |
| Orders from plans: plan and date both set or both empty, unique per plan and date, copied plan text, unassigned with a warning when the default technician has left | `service/models.py`, triggers in `0004` | `test_service_plans.py` (direct SQL included) |
| Location lifecycle: held when removed, under identity review or returned; explicit confirmation by owner or facility manager | `service/services.py`, `service/read.py`, `service/api.py`, trigger `service_asset_location_guard` | `test_service_location.py` (5), `service-plans.spec.ts` |
| Due list with groups, plan list and detail, asset plans, overlay per model version, summary with scheduler health | `service/read.py`, `service/api.py`, `config/urls.py` | `test_service_due.py` (9), `test_permissions.py` |
| Viewer: Due and Plans tabs, plan form with the server's date preview, plan page, location confirmation, plans on the asset page and the Service property tab, English and Finnish | `apps/viewer/src/service/planPages.ts`, `pages.ts`, `assetPages.ts`, `orderPages.ts`, `elementSection.ts`, `i18n/plans.{en,fi}.ts` | `service-plans.spec.ts`, `tests/unit/service.test.ts` |
| 3D: Construction / Service / None by role, legend, see-through, "Show in 3D" focus, drawing order selection > AI > layer > model | `tasks/taskPanel.ts`, `engine/thatopen.ts`, `main.ts`, `service/model.ts` | `service-plans.spec.ts` (pixel checks), `appearance.spec.ts`, unit tests |
| CP1 screenshot findings (wrapping, long pages, equipment hidden inside the building) | `views.ts` (`nowrap`), `styles.css`, see-through and focus | `service-plans.spec.ts` (1280 × 560, keyboard), screenshots 02, 04, 05, 07, 12 |
| Harbour Workshop: synthetic deterministic IFC4 in three versions, equipment manifest, idempotent seed with all roles | `tools/fixtures/make_harbour_workshop.py`, `backend/demo/`, `seed_harbour_demo.py` | `test_harbour_demo.py` (7) |
| CI: scheduler checks in the Compose job and after the restore | `.github/workflows/ci.yml` | not run (section 5) |

Not in CP2, as the brief says: PDFs, parsers, embeddings, RAG, assistant tools for service data, stock reservation by
plans, Celery or cron. The assistant still has no plan or service tools (`test_service_due.py` checks both the tool list
and the code).

Rules and reasons: [ADR-006](../adr/006-service-management.md#cp2-recurring-maintenance) (CP1 accepted, CP2 proposed).
API: [backend/README.md](../../backend/README.md#service-management-v060). Guide: [user-guide.md](user-guide.md).
Limitations: [limitations.md](../limitations.md#service-management-v060-in-development).

## 2. Recurrence, decisions, schema and locks

### Examples

| Case | Result |
|---|---|
| Monthly from 31 January 2027 | 28 Feb, 31 Mar, 30 Apr, 31 May … (always counted from the first date, so no drift) |
| Yearly from 29 February 2028 | 28 Feb 2029, 2030, 2031, then 29 Feb 2032 |
| Lead time 14 days, date 15 January 2027 | the order is created on 1 January 2027 (`date − lead ≤ today`, UTC) |
| Monthly, first date 12 October 2026, first run 21 December 2026 | one order for 12 December; 12 October and 12 November are recorded as skipped in one event and shown in the due list (Harbour MP-3, screenshot 06) |
| Paused 1 March, resumed 20 May, monthly on the 10th | nothing created while paused; 10 March, April and May are recorded as skipped; the next order is for 10 June |
| Every 6 months after completion, first date 1 December 2026, work performed 18 December and approved | next date 18 June 2027 (Harbour MP-2, screenshot 14). While the work waits for review, no next date exists and nothing new is created |
| Completion-based order cancelled | the plan shows "Next date needed"; nothing is created until a manager sets a new first date (reset). The calendar basis is not affected by cancellation |
| Default technician lost the role | the plan's default is cleared with an event; an order created later is unassigned and its event carries a warning |
| Asset held (location uncertain) | orders are still created and flagged "Location uncertain"; out of service does not pause a plan either |

A long outage costs one run: the missed dates are computed, not looped over. The scheduler never cancels an older active
order.

### Decisions made in CP2 without explicit guidance

- A new plan may start **up to 365 days back** to continue an existing regime. The past dates count as missed, and the
  form's preview lists them as "will be skipped" before saving.
- "Due soon" means within **30 days**. The scheduler counts as **late** after three intervals (45 minutes) without a run.
- An overdue order that is **awaiting review** makes the asset **overdue** (red), not "in progress": the work is not
  accepted yet, and the date has passed.
- **See-through** in the Service layer is on by default: most equipment is inside walls and ceilings. "Show in 3D" draws
  everything else faint and keeps the camera at least 7 m away. Both can be switched off.
- Overlay panel by role: owners Construction, Service and None; managers and workers their construction layer and None;
  facility managers and technicians Service and None; logistics and viewers no panel (as before).
- Under None, *Isolate* keeps working on the elements of the layer last shown, uncoloured, as before CP2.

### Schema and routes

- `service.0003_maintenance_plans`: table `maintenance_plan`; `work_order.plan` and `occurrence_date`;
  `service_event.plan` and `operation`; `service_scheduler_state`; constraints and indexes.
- `service.0004_plan_triggers`: guards for plans (bounds, retired is final, immutable links), orders from plans (same
  project and asset, date never changed), location confirmation (only forward) and retirement of plans with their asset;
  the event guard now covers plan events.
- Both migrations add tables and nullable columns only. On the live data, every existing column of every table kept its
  exact content (section 6). They can be reversed only while no plans or scheduler events exist
  (`test_service_migrations.py`).
- New routes: `assets/{id}/plans/` (list, create), `projects/{id}/maintenance-plans/`, `maintenance-plans/{id}/`
  (+ `state/`, `schedule/`), `assets/{id}/confirm-location/`, `projects/{id}/service/due/`,
  `versions/{id}/service-overlay/`. Create and schedule take `preview: true` for the server's dates without saving.
  Full table and error codes: [backend/README.md](../../backend/README.md#service-management-v060).

### Lock order

`projects/locks.py`: membership (1) → AI proposal (1a) → model version (2) → model (3) → BIM object (4) → registration
(4a) → asset (4b) → **maintenance plan (4c)** → request (4d) → work order (4e) → numbering (4f, orders and plans) →
logistics and tasks (5–12). The scheduler takes membership shared → asset `FOR SHARE` → plan `FOR UPDATE`, one plan per
transaction. Review, submission and cancellation lock the order's plan after the asset and before the order. The unique
(plan, date) constraint is the backstop.

## 3. Permissions, concurrency, failures, locations and colours

### Permissions

| Role | Plans, due list | Overlay | Orders from plans |
|---|---|---|---|
| Owner, Facility Manager | read and manage | whole project | all, with plan link |
| Service Technician | `403` | only assets of their own unfinished orders (`scope: mine`) | their own, with the date, without the plan |
| Manager, Worker, Logistics, Viewer | `403` | `403` | none (no service data, as in CP1) |

Every new route is in the permission matrix of `test_permissions.py` for the seven roles, anonymous, a stranger and
another project's member. The checks are in the service and query layer, not in the viewer. Counts, labels and overlay
states are derived from what the caller may see; `test_service_due.py` checks that technicians get dates of their own
orders only and no plan identifiers. On the live system, the browser smoke test confirmed the same status codes for every
Harbour role and three roles of the CP1 service demo (section 6).

### Concurrency and failures (`test_service_plan_concurrency.py`, 13 races on real PostgreSQL, two connections)

Two ticks create one order; an edit waits for a tick and is then stale (`409`); a tick waits for an edit and uses it; a
tick waits for a pause; a role change and a tick in both orders (released order, or unassigned with a warning); review and
tick on one plan; reset and tick; cancellation and tick; retirement and tick in both orders; a failure between two writes
is rolled back and the next run recovers; a location confirmation waits for an ingestion. The CP1 races (membership,
review, inventory, ingestion) were re-run in the full suite.

A failing plan does not stop the others: its transaction rolls back, the failure is logged by type only and reported in
`failures`. The worker logs a failed run and retries at the next interval. On the old (CP1) schema, the CP2 scheduler
stopped with a database error and wrote nothing, from the command and from the worker's loop alike (section 6).

### Locations

Held when the element was removed, needs an identity review, or was missing from a newer ready version and came back. A
returning element does not end the hold. The identity review is resolved by an owner or manager in the model; a facility
manager is only told that it is needed. An owner or facility manager then confirms the location on the current version,
with `row_version` and a reason, checked again under the model lock. No 3D action is offered for a removed element.

### Colours (one state per asset, first that applies)

| State | Colour | Shown |
|---|---|---|
| Location uncertain | none | listed under the legend, never coloured |
| Out of service | grey `#6b7280` | |
| Overdue | red `#b91c1c` | includes overdue work awaiting review |
| In progress | orange `#f97316` | in progress, blocked, awaiting review |
| Due within 30 days | yellow `#facc15` | |
| Up to date | green `#16a34a` | |
| No plan | light grey `#cbd5e1` | neutral, never green |
| Retired | none | |

Drawing order: selection (cyan) > AI highlight (indigo) > layer colour > the model's own colours. A newer overlay answer
always wins; a stale one never repaints. No service colours on historical versions. The pixel checks in
`service-plans.spec.ts` cover the order on the air handling unit, red → AI → selection → back, and None without colours.

## 4. Harbour Workshop and screenshots

`tools/fixtures/make_harbour_workshop.py` writes three IFC4 files with fixed GlobalIds and no timestamps, so the bytes
are the same on every run (checked by the test). The building: one workshop floor and a plant deck, 31 elements, eleven
pieces of equipment from a synthetic maker. v2 removes one smoke detector and changes an emergency light's class; v3
brings the detector back. `backend/demo/harbour-workshop.manifest.json` lists the equipment, and the seed checks it
against the model.

`ALLOW_DEMO_DATA=true manage.py seed_harbour_demo --credentials-file <new private file>` creates the project *Harbour
Workshop (demo)* through the normal services:
- eight `harbour.*` accounts, one per role, plus a second technician;
- three model versions, eleven assets and twelve plans in every state;
- nine generated orders and four construction tasks;
- materials with a delivery and a stock count.

Running it again changes nothing, and `--remove` deletes exactly what it created. It never reads or changes another
project. The assistant stays disabled in it. Passwords go to the private file only; where it is on this machine is in the
private handover.

Screenshots: [docs/screenshots/service-cp2/](../screenshots/service-cp2/README.md), 19 images, 1440 × 900, with an index
of role and content. All come from the scripted browser test on a test database with synthetic data. No AI model is
shown. I reviewed every image before committing; the review led to three fixes (a misleading "Registered … v3" fact,
"1 orders", and the seed working on the wrong order of a plan). Polish for v0.7.0 is listed in
[limitations.md](../limitations.md#polish-noted-for-v070-cp2-screenshots).

## 5. Tests

All runs on PostgreSQL 16.16 on 2026-12-21, on pytest's own database or `bim_platform_e2e` on a scratch cluster, never
the live database.

| Check | Result | CP1 |
|---|---|---|
| Backend `pytest -q` | **2157 passed, 12 deselected** (238 s); the same 12 deselected by configuration | 1957 / 12 |
| `ruff check`, `ruff format --check` | clean | clean |
| `manage.py check`, `makemigrations --check --dry-run` | no issues, no changes | same |
| `check --deploy --fail-level WARNING` (CI settings) | no issues (1 silenced, as before) | same |
| Viewer typecheck, build | clean | clean |
| Viewer unit tests | **75 passed** | 70 |
| Playwright, full normal suite | **55 passed, 3 skipped** (9.8 min). Skipped: the three opt-in screenshot generators | 50 / 2 |
| Frozen v0.5.0 evidence | `sha256sum -c` over the 406 hashed files: `bench/`, `docs/ai/`, the Riverside fixture and older screenshots unchanged. Changed on purpose: `docs/PROJECT_HANDOVER.md`, `docs/limitations.md` | same |
| Private models | unchanged (hashes as in the recovery report), Git-ignored, not in any screenshot | same |

The first full Playwright run had one failure in `appearance.spec.ts`: under None, *Isolate* was disabled, and two labels
had been renamed. I restored the old isolation behaviour, updated the two labels, and the final full run passed. The
screenshot generator failed once at image 12 on a cold stack and passed when run again; the trace was overwritten, so the
cause is not known.

### Browser walkthrough (`apps/viewer/tests/e2e/service-plans.spec.ts`, 5 tests)

| Step of the brief | Test |
|---|---|
| 1 Owner switches overlays | test 1: Construction, Service, None on the same building |
| 2 Monthly plan with checklist, lead, review, technician, preview | test 2: created through the form after *Check dates* |
| 3 Tick, one order, repeat without duplicate, due list and asset link | test 2: two ticks, one order for the plan; due list and asset page |
| 4 Technician: own work, 3D focus, checklist, review; completion basis | test 2: *Show in 3D*, see-through, submit, approval; next date absent while submitted, moved by `performed_on` + 6 months after approval |
| 5 Pause, resume, skipped dates, cancellation and reset | test 3: backdated plan, skipped event, pause and resume, cancelled completion order, reset in the browser |
| 6 Removal keeps the plan, hold, return, confirmation | test 4: v2 removal, *Show in 3D* withheld, plan still due; identity review message; v3 return still held until confirmed |
| 7 Colours, selection and AI order, technician scope, old roles | tests 1 and 5: pixel order; technician sees AHU-01 and P-01 only; worker, site manager, logistics and viewer `403` |
| 8 Long pages, focus, Finnish, role loss | test 5: 1280 × 560 with the keyboard, Finnish; role loss as in CP1 (`service.spec.ts`) |
| 9 Construction, logistics, members, privacy, AI, inventory | the rest of the full suite (scripted provider) and `verify_inventory` |

### Not run here

- **Compose and CI** (PostgreSQL 17): Docker is not available on this machine, and CI runs only after a push, which needs
  approval. The new CI steps are written and the YAML is valid. The migrations use plain SQL and PL/pgSQL with nothing
  version-specific, but they are untested on 17.
- No frozen evaluation was rerun.

### Real model

The existing old-role smoke test ran on the live site after the migration, with Qwen3.5-9B on the local server, as the
construction manager of the original demo:
- read-only question "Which tasks are overdue?": 9 tasks, the same 9 the database lists (12.6 s);
- "Which windows are on the ground floor? Highlight them in 3D.": the 4 windows, highlighted (5.9 s);
- a priority change: one proposal, rejected; no task changed before or after (2.2 s).

All passed. This is a smoke test, not a quality measure. CP2 has no service features for the model, and none are claimed.
Everything else in this report used the scripted provider. The model server was stopped again afterwards.

## 6. Live rollout and recovery

Scripts and logs are outside Git; the private handover says where.

1. **Stop and back up.** API, worker and viewer were already stopped since the session start; the scripts confirmed it.
   A fresh backup was taken. The live database was fingerprinted before and after it: no change.
2. **Rehearsal on an isolated copy.** The backup was restored into a new PostgreSQL 16 cluster on another port, with
   storage unpacked from the same backup into a separate folder.
   - The copy equals live, once the known cast notation of 16 CHECK constraints is normalized (as in CP1).
   - With the old schema, `service_tick` and the worker's loop both stopped with a database error; the copy was unchanged.
   - Both migrations applied. `verify_inventory` was consistent and all 3300 role reads were identical. Only Django's
     bookkeeping tables (permissions, content types, migrations) gained rows.
   - A second restore showed that every existing column of every table kept its exact content.
   - A scheduler run without plans created nothing. The Harbour seed ran on the copy with its own storage; a second seed
     and the next tick changed nothing; the earlier data and files were untouched.
3. **Live migration** with the committed code (`cb7dd37`). Live was unchanged since the backup and its column digests
   equalled the rehearsed copy. After the migration, live equalled the migrated copy (apart from migration timestamps),
   every existing column was unchanged, and the 3300 reads were identical.
4. **Start.** api, worker and web started in that order. The worker's first scheduler run evaluated 0 plans and changed
   only the scheduler state row.
5. **Harbour seed** on live: one project, 9 orders created by its own scheduler run, 3 dates skipped. The earlier
   projects' reads were unchanged (0 of 3300 changed), and no earlier stored file changed (3 new files: the Harbour
   models). `verify_inventory` and `storage_check` were clean.
6. **Browser smoke on live.**
   - Old demo accounts: the 37 CP1 checks all passed.
   - New script for CP2, read-only: every Harbour role and three roles of the CP1 service demo, checking role, tabs,
     overlay options, colours, status codes, due list and scheduler health. All passed on the second run; the first
     failed on two errors in my script (it read the options before they loaded, and expected a panel that logistics and
     viewers do not have).
7. **Final backup and restore check.** With writers stopped, a new backup was taken and restored into another new
   isolated cluster, with its storage unpacked separately. Data, sequences, schema, triggers, functions and owners
   matched live (20 CHECK constraints differ only in cast notation). The storage archive matched (4 files), all 8441
   reads matched, `migrate --check`, `verify_inventory` and `storage_check` were clean, and the copy had 12 plans,
   16 orders and no duplicate (plan, date). A scheduler run on the restored copy created no order: the order list was
   identical before and after. The services were restarted; the worker's start-up run created nothing. Backup name and
   checksums are in the private handover.

The live migration script stopped once, after all checks and the seed, on its last summary line. `diff` exits with 1 when
it finds differences, and the script turned that into an error. I ran the two remaining read-only checks by hand and
fixed the script.

The PostgreSQL 14 installation, its cluster and all earlier backups are kept. Backups are all on one persistent disk:
there is still **no off-site copy**.

**Process state at hand-off:** PostgreSQL 16 and the api, worker and viewer are running with the committed CP2
code. The local model server is stopped. The scratch clusters, unpacked storage copies and temporary code copy made for
CP2 were deleted after checking that they held only restored copies or test data.

**Resume on a new machine:** follow the private handover. Restore the newest verified backup named there into a new
cluster with `db-init.sh`, compare storage with its `storage.tar`, start with `start.sh`, then run `migrate --check`,
`verify_inventory`, `storage_check` and `service_tick --dry-run`. The scheduler runs as soon as the worker starts; a
restored copy does not create a duplicate (step 7 above).

## 7. Git

Branch `feature/v0.6.0-service-management`. Commits after `edaa518` (CP1 report), in order:

| Commit | Content |
|---|---|
| `2031a12` | Plan schema, recurrence and database guards |
| `d7d3b4c` | Plans, scheduler, due list, location confirmation and overlay API |
| `38b92f6` | Harbour Workshop synthetic model and demo seed |
| `03b58ba` | Viewer: plans, due list, location confirmation, 3D service colours |
| `0e6844c` | Viewer tests: walkthrough, pixels, roles, screenshot spec |
| `dbbf900` | Harbour seed shows every service state |
| `68c7427` | CI: scheduler checks in Compose and after the restore |
| `f8bd632` | Docs: ADR-006, API, guide, limitations |
| `cb7dd37` | Screenshots |
| next | This report and the handover |

In total about 80 files changed, 8 700 lines added and 130 removed, about a quarter of it tests. No dependency was added
or changed. All commits are under the owner's configured identity, without AI co-author lines. Before each commit, the
staged changes were scanned for keys, assigned secrets, tokens, private paths, private model names and e-mail
addresses, with only file, line and rule printed: no findings. The working tree is clean after the last commit.

Suggested, only if the owner wants it: `git push -u origin feature/v0.6.0-service-management` (this starts the first
CI run of the branch).

## 8. Deviations, decisions, defects and what was not verified

**Deviations from the brief or CP0:** none in behaviour. The decisions in section 2 fill gaps the brief left open; they are
also in ADR-006, which stays *proposed* for CP2.

**Known defects and limits**
- The screenshot generator failed once at image 12, cause unknown (section 5).
- Finnish: not reviewed by a native speaker. Parts of the shared page header (projects link, role, signed-in line,
  *Close*, the empty-model note) are still English.
- Scheduler inside the ingestion worker: if the worker is stopped, nothing is created, and managers see the scheduler as
  late. One run handles at most 10 000 plans; the rest follow at the next run.
- The overlay refreshes every 30 seconds and on actions; it is not live.
- Untested platforms: Compose and CI on PostgreSQL 17.
- The local development services reload on every code change, so further development must use a separate stack (as
  in CP2) or stop them first.
- Backups: one disk, no off-site copy.
- UI polish for v0.7.0 is listed in [limitations.md](../limitations.md#polish-noted-for-v070-cp2-screenshots).

**Not verified**
- Compose, CI, PostgreSQL 17.
- The scheduler over days of real time (the tests use reference dates; live ran for one session).
- Service features with a real model: none exist, and none are claimed.

**Open choices for the owner:** accept or change the CP2 decisions in section 2; native Finnish review (D9);
personal-data retention (D10).

## 9. Next checkpoint

The recommended next checkpoint is **CP3, the PDF library**:
- separate secure storage and clean-up for manuals;
- text extraction with a page-quality check;
- linking to assets and types, versions and publication;
- keyword search.

It needs a separate approval for the PDF parser package, which is a new runtime dependency. No model or embedding is part
of CP3.

**Stop for owner review.** CP3 is not started.

# v0.6.0 CP2: plan and test map

Written 2026-12-21, before any CP2 code change. The CP2 report will say where the result differs.

## Starting point

- Branch `feature/v0.6.0-service-management` at `edaa518` (CP1). Not pushed, so there is no CI run for it.
- The machine restarted: all project services were stopped. Only the live database was started, for checks. It is on
  the CP1 schema with no pending migrations.
- Newest verified backup: `bim_platform-20261211T185035Z` (writers stopped, restored and compared). The later
  `…185055Z` was taken with services running and was not compared, so it is not used.
- Development uses a scratch PostgreSQL 16 cluster restored from that backup. The live API, worker and viewer stay
  stopped until the rollout, so no development code runs against live data.

## Design in one page

| Part | Plan |
|---|---|
| Plans | New `maintenance_plan` table. Fields: asset; number per project (`MP-n`); title; kind (preventive or inspection); instructions; checklist; priority; review; default technician; basis (calendar or completion); interval unit (day, week, month, year) × count (1–120); first due date; lead days (0–90, shorter than one interval); state (enabled, paused, retired); cursor; `needs_reset`. |
| Orders | `work_order.plan` and `occurrence_date`: both or neither. Unique per plan and date, same asset, never changed. The order copies the plan's text, checklist, review rule and technician when it is created. |
| History | `service_event` gets a plan subject and an `operation` field. Scheduler events have no human actor; they name the operation. Skipped dates are stored in the event. |
| Calendar plans | Occurrence n = first due date + n × interval, always from the first date. Missed cycles: only the latest past one is created and the others are recorded as skipped. An upcoming one inside the lead window is created too. Completion and cancellation do not move the calendar. Paused plans resume at the next date not in the past; the dates in between are recorded as skipped. |
| Completion plans | One outstanding order at most. The next due date is the accepted work's `performed_on` + interval, set in the transaction that accepts the work. A cancelled order needs a manager to choose the next date (reset). |
| Scheduler | `service/scheduler.py`. The ingestion worker runs it at start and every 15 minutes between jobs. `manage.py service_tick` runs the same function, with `--dry-run` (rolled back) and `--date` (test and demo databases only). Each plan is handled in its own transaction, with locks in the documented order; uniqueness is the backstop. The last run is recorded for diagnosis. |
| Locks | Insert `maintenance_plan` between asset (4b) and request (4c). Review, submit and cancel lock the order's plan after the asset and before the order. |
| Location | `assets/{a}/confirm-location/`: owner or facility manager, current ready version, element present, no open identity review, checked under the model lock. Trigger rule: a confirmed version only moves forward. |
| Retirement | Retiring or replacing an asset retires its plans in the same transaction. Nothing is moved to the replacement. |
| Membership | A default technician who leaves the role is cleared from plans, with an event. At generation the technician is checked again; if gone, the order is created unassigned with a warning. |
| Reads | Due list for managers; plan list and detail; service state per asset; overlay per model version (current version only); counts in the summary. Technicians get only states derived from their own orders. |
| Viewer | Due and Plans tabs, plan form with a server-computed preview, plan detail with history, plans and next due on the asset page and the Service property tab, location confirmation, and the Construction / Service / None switch in the 3D panel, with a legend. |
| Demo | `tools/fixtures/make_harbour_workshop.py` builds three deterministic IFC4 versions (v2 removes one element and changes one class; v3 brings the removed one back). `seed_harbour_demo` builds a separate project through the normal services. |

## Test map

| Area | Tests |
|---|---|
| Date arithmetic | `test_service_recurrence.py`: month end, leap day, day and week units, lead window, catch-up without loops, no drift |
| Scheduler | `test_service_plans.py`: generation, repeated ticks, missed cycles, long downtime, pause and resume, cancellation, completion-based next date, rejected and pending work, no-review completion, edits, default technician, retired, out-of-service and held assets, dry run, date override guard |
| Database | `test_service_db.py` additions: plan bounds, plan and order links, duplicate occurrence, history immutability, deletion only with the project |
| Races | `test_service_concurrency.py` additions: two ticks, tick vs edit / pause / review / cancel and reset / retirement / role change, failure between writes and recovery |
| Location | confirmation rules, ingestion race, reappearance, class change, regenerated ids |
| Permissions | `test_permissions.py`: every new route for the seven roles, anonymous, stranger, other project; counts and overlay |
| Assistant | existing tools do not return plan data; no new tools |
| Demo | generator determinism and validation; seed idempotency, scope and inventory consistency |
| Viewer | unit tests for colours and precedence; `service-plans.spec.ts` walkthrough with pixel checks; screenshot spec writing to `docs/screenshots/service-cp2/` |
| Regression | full backend, viewer and Playwright suites; frozen hashes; inventory and storage checks; backup and restore |

# ADR-006: Service assets, work orders, requests, completion records and recurring maintenance

- Status: CP1 part **accepted** by the owner (2026-12-21, after the CP1 report and screenshots). CP2 part (recurring
  maintenance, location confirmation, 3D service colours) **proposed for owner review** (2026-12-21).
- Code: `backend/service/` (`models.py`, `policy.py`, `services.py`, `plans.py`, `recurrence.py`, `scheduler.py`,
  `read.py`, `api.py`, migrations `0001`–`0004`, `management/commands/seed_service_demo.py`, `seed_harbour_demo.py`,
  `service_tick.py`), `backend/projects/access.py`, `projects/locks.py`, `projects/migrations/0007_service_roles.py`,
  `bim/worker.py`; generator `tools/fixtures/make_harbour_workshop.py`; viewer: `apps/viewer/src/api/service.ts`,
  `src/service/`, `src/tasks/taskPanel.ts`, `src/ui/propertyTabs.ts`
- Tests: `backend/tests/test_service*.py` (CP2: `test_service_recurrence.py`, `test_service_plans.py`,
  `test_service_due.py`, `test_service_location.py`, `test_service_plan_concurrency.py`), `test_harbour_demo.py`,
  `test_permissions.py`; viewer: `tests/unit/service.test.ts`, `tests/e2e/service.spec.ts`, `service-plans.spec.ts`
- API: [backend/README.md](../../backend/README.md#service-management-v060)

## Context

After handover a building is inspected and repaired. The platform needs to know which equipment is maintained, who does
the work, what was found, and who accepted it. The record must still be true years later, when the model has new versions
and people have left. CP1 covered work created by hand; CP2 adds recurring maintenance, the explicit confirmation of an
uncertain location and the service colours in the 3D view. Manuals and assistant tools belong to later checkpoints.

## Decision

### Roles

Two roles join the five existing ones. A person still has one role per project.

| Capability (`access.CAN`) | Owner | Facility Manager | Service Technician | Manager, Worker, Logistics, Viewer |
|---|---|---|---|---|
| `service.view` | yes | yes | own scope | – |
| `service.manage` (assets, orders, requests) | yes | yes | – | – |
| `service.review` (never own work) | yes | yes | – | – |
| `service.work_own` (start, block, submit, request) | – | – | assigned orders | – |
| Construction, materials, stock, deliveries | as before | – | – | as before |
| `identity.review_details` (notes and names of identity reviews) | yes | – | – | yes |
| IFC file, 3D model, element data | yes | yes | yes | yes |

Downloading an IFC file gives everything embedded in it. The application does not redact the file, whatever the role.

`service/policy.py` is the only place that decides what a technician may see. Lists, details, counts, searches and writes
all start from its querysets. A technician sees:

- orders assigned to them, except cancelled ones;
- an asset and its history in reduced form, only while they have an active order on it (open, in progress, blocked or
  awaiting review);
- their own requests and the records of work they performed, as long as they are a technician in the project. These
  show the context stored at submission, not current data.

Strangers get `404`. Members whose role has no service access get `403`. A technician gets `404` for anything outside
their scope, whether it exists or not.

### Assets

- An asset is registered by an explicit choice of one element, or of up to 200 in a list. Nothing is registered
  automatically, and no construction task is required.
- One current asset per model element, one code per project. Retired assets keep their code and history.
- Registration needs an element of the model's current version that is present and has an unambiguous identity.
  Spaces, storeys and openings are refused.
- IFC values and entered values stay apart. The form suggests the element's name, and the user accepts it by saving.
- **Bulk registration** shows a preview with a reason for each refused item. The confirmation checks every item again
  under the locks and registers all or none; a refused item returns `409 items_refused`.
- **Retirement** needs a reason, and is refused while orders are active or requests undecided. **Replacement** retires
  the old asset and creates a new one on the same element, linked to it. No history or technical data is copied.
- **Location hold.** If the element was removed, needs an identity review, or was missing from a later version, the asset
  is marked "location uncertain". This is computed when read, so nothing is lost and work can continue. See "Location
  lifecycle" below for how the hold ends (CP2).

### Work orders

| From | To | Who |
|---|---|---|
| `open` (assigned) | `in_progress` | assignee, or a manager on their behalf |
| `in_progress` | `blocked` (reason), and back | assignee, or a manager on their behalf |
| `in_progress` | `awaiting_review`, or `completed` without review | by submitting a completion record |
| `awaiting_review` | `completed`, or `in_progress` with a reason | another owner or facility manager |
| `open`, `in_progress`, `blocked` | `cancelled` (reason) | owner or facility manager |
| `in_progress`, `blocked` | `open` | by assigning someone else or nobody |

Everything else is refused. `completed` and `cancelled` are final: further work is a new order. "Assigned" is shown for
an open order with an assignee and is not stored.

Chosen in CP1:

- Work cannot start without an assignee.
- Work under review can be neither edited, reassigned nor cancelled. Someone decides first.
- The checklist is fixed once work has started.
- Corrective work and inspections always need a review. Preventive work needs one unless the manager switches it off, which
  is possible only before the start and before any submission.
- A manager who acts for a technician must name them (`on_behalf_of`). The history then shows both people.
- **Nobody reviews work they performed or submitted.** Owners have no exception. A project therefore needs a technician
  and a different owner or facility manager. The interface says so when the reader cannot review.
- "Today" is the date in UTC.

### Completion records

- Submitting creates the record and moves the order in one transaction. It stores the asset, element and checklist as
  they were. Required: date (not in the future), work done, condition, an answer for each mandatory item.
- A submitted record never changes, except for one review decision. A rejected record stays, and the next submission is a
  new record.
- Corrections are amendments with author, time and reason, on accepted records only, by an owner or facility manager.
- Parts are text. They do not change the inventory, and the form says so.
- **Condition rule.** Only accepted work changes the asset's condition, and only if it was performed later than the
  condition already known (same day: submitted later). Rejected and backdated work cannot overwrite a newer finding.
  Amendments do not change the condition.

### Requests

- A technician sends a request from an active order of their own: a **defect** or a **question**.
- Accepting a defect creates exactly one corrective order in the same transaction. A question is answered in writing and
  never becomes an order. Both can be rejected with a reason, or returned with a question. The technician can reply, or
  withdraw until a decision is made.
- Sending the same `request_id` again returns the first result (`200`) if the content is the same, otherwise
  `409 request_id_conflict`.
- The technician sees the decision, but the resulting order only if it is assigned to them.

### History, locks and database guards

- `service_event` holds the history of assets, orders and requests. It is append-only, and each event is written in the
  transaction of its change.
- Every change sends `row_version`. An outdated one gets `409 stale` with the current row.
- The lock order is documented in `projects/locks.py` (steps 4a to 4e). Every service write first takes the project's
  membership lock in shared mode and reads the role again, so it cannot overlap a role change.
- Constraints and triggers repeat the rules that must hold whoever writes: one current asset per element, one order per
  request, same project everywhere, allowed transitions, eligible assignees, no self-review, immutable records and events,
  deletion only with the whole project.

### Role changes and removal

In the same transaction, under the exclusive membership lock:

- A technician who leaves the role loses their open, started and blocked orders. These return to open and unassigned.
- Submitted work stays in review with its author. If it is rejected, the order becomes open and unassigned.
- A facility manager who leaves is cleared as responsible person. Names in the history stay.
- The last owner stays protected, and workers' tasks behave as before.

### Assistant

No service tools. Facility managers and technicians can ask about the model only. Task, material and proposal tools refuse
them, also if the role changes during a run.

## CP2: recurring maintenance

### Plans

- A **maintenance plan** belongs to one asset: title, kind (preventive or inspection), instructions, checklist, priority,
  review rule, default technician, basis, interval (1–120 days, weeks, months or years), first due date and lead time
  (0–90 days, default 14, shorter than one interval). Plans are numbered `MP-n` per project. No business-day calendars.
- Only owners and facility managers see and manage plans. Technicians see the dates of their own orders only.
- States: `enabled`, `paused`, `retired`. Pausing and retiring need a reason; retiring is final. Nothing is deleted.
  Retiring or replacing the asset retires its plans in the same transaction; nothing moves to the replacement.
- An **edit** (text, checklist, priority, review rule, default technician, lead time) applies to orders created later.
  An order copies the plan when it is created and keeps that copy.
- A **reschedule** (first date, interval) needs a reason and a date from today on, and never repeats a date that
  already has an order. For a completion-based plan it is also the **reset** after a cancelled order.
- **Chosen in CP2: a new plan may start up to 365 days back**, to continue an existing regime (and for the demo). Past
  dates then count as missed: the form's preview lists them as "will be skipped" before saving.
- An order made from a plan has `plan` and `occurrence_date` (both or neither, unique per plan and date, same project
  and asset, never changed). Editing its due date does not move the plan.
- A default technician who leaves the role is cleared from the plan, with an event. The scheduler checks the
  technician again; if they are gone, the order is created unassigned and the event carries a warning.

### Recurrence

- **Fixed calendar:** date n = first date + n × interval, always counted from the first date, clamped to the end of a
  short month (31 Jan monthly: 28 Feb, 31 Mar, 30 Apr; 29 Feb 2028 yearly: 28 Feb 2029, 29 Feb 2032). A date is due for
  an order when `date − lead ≤ today` (UTC). Completing early or late, or cancelling, does not move the calendar.
- **Missed dates:** only the latest past date gets an order; earlier ones are recorded, visibly, as skipped. The next
  date inside the lead time may get its order in the same run. Catch-up is computed, not looped, so a long outage costs
  one run. An older active order is never cancelled by the scheduler.
- **Paused plans** create nothing. Resuming continues at the next date that is not in the past; the dates in between are
  recorded as skipped.
- **After completion:** the first date is explicit; the next one is the accepted work's `performed_on` + interval, set
  in the transaction that accepts it (approval, or a submission without review). Submitted and rejected work do not move
  it. At most one order is outstanding. A cancelled order sets "next date needed" until a manager reschedules.
- A held location does not stop a plan: its orders are created and flagged. Out of service does not pause a plan.

### Scheduler

- `service/scheduler.tick()` is the only writer. The ingestion worker calls it at start and every
  `SERVICE_TICK_SECONDS` (900) between jobs; `manage.py service_tick` calls the same function and reports the reference
  date, plans evaluated, orders created, skipped dates and failures. `--dry-run` rolls back; `--date` is allowed only on
  test and e2e databases. No Celery, broker or cron.
- Plans are read in batches in a fixed order. **Each plan has its own transaction** (membership shared → asset
  `FOR SHARE` → plan `FOR UPDATE`), so one failing plan does not stop the others; failures are logged by type only.
  The unique (plan, date) constraint is the backstop for concurrent runs.
- Scheduler events have no person: `actor` is empty and `operation` is `service_tick`. The last run is stored
  (`SchedulerState`, with its source: `worker`, `command` or `seed`) and shown to managers; it is "late" after three
  intervals without a run.

### Locks

`maintenance_plan` is step 4c in `projects/locks.py`, between the asset (4b) and the request (4d). Review, submission
and cancellation lock the order's plan after the asset and before the order; plan and order numbers share the
numbering lock (4f).

### Location lifecycle

- An asset's location is uncertain when its element was removed, needs an identity review, or was missing from a newer
  ready version (it came back). A returning element does not end the hold. There is no fuzzy matching.
- An identity review is resolved by an owner or manager in the model (as before). A facility manager is told only that
  this has to happen, without the review's details.
- For an element that came back, an owner or facility manager confirms the location on the current ready version:
  `row_version`, a reason, the element present and not under review, all checked again under the model lock. The event
  records the old and new confirmed version. A database rule lets the confirmed version only move forward.
- No 3D action is offered for a removed element, and no service colours are shown on historical versions.

### 3D service colours

- The 3D panel switches between **Construction**, **Service** and **None**, by role: owners all three; managers and
  workers Construction and None; facility managers and technicians Service and None. Other roles have no panel.
- One state per asset, the first that applies: out of service > overdue > in progress (includes blocked and awaiting
  review) > due within 30 days > up to date > no plan (neutral grey, never green). Uncertain locations are listed and
  never coloured; retired assets get nothing. A technician's colours come only from their own unfinished orders.
- Drawing order: selection > AI highlight > layer colour > the model's own colours. A newer answer always wins; a stale
  one never repaints.
- **Chosen in CP2: see-through.** In the Service layer, every element without a colour is drawn faint (on by default,
  switchable), because most equipment is inside the building. "Show in 3D" draws everything but the focused element
  faint and keeps the camera at least 7 m away, until the user selects something else or chooses "Show normally".

## Differences from the CP0 review

| CP0 | CP1 | Why |
|---|---|---|
| `work_order_event` | `service_event` for assets, orders and requests | one history with one set of guards |
| `records/{id}/amendments/` | `service-records/{id}/amendments/` | unambiguous next to other records |
| Single owner may approve their own work | Not allowed | approved decision D7 |
| Accepting any request creates an order | Only defects; questions are answered | CP1 brief |
| Condition alone | Also `condition_on`, `condition_entered_at` | needed for the condition rule |

## Consequences

- A two-person minimum for reviewed work. This is deliberate and can block very small teams.
- Order numbers are sequential, so a technician can guess roughly how many orders exist.
- Free text can contain names or other sensitive details. The application does not check it.
- The migrations can be reversed only while no assets and no members with the new roles exist (CP2: and no plans or
  scheduler events).
- The scheduler runs inside the ingestion worker. If the worker is stopped, no orders are created; managers see the
  scheduler as late.
- Backdated plans make missed dates visible immediately; a manager who enters a wrong first date sees the skipped dates
  in the preview before saving.

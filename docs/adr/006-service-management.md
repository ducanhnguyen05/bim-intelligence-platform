# ADR-006: Service assets, work orders, requests and completion records

- Status: **Proposed for owner review** (2026-12-11, v0.6.0 CP1). Scope and direction were approved before
  ([approved decisions](../service/cp0-approved-decisions.md)); the choices marked "chosen in CP1" were not.
- Code: `backend/service/` (`models.py`, `policy.py`, `services.py`, `read.py`, `api.py`,
  `migrations/0001_initial.py`, `0002_service_triggers.py`, `management/commands/seed_service_demo.py`),
  `backend/projects/access.py`, `projects/locks.py`, `projects/migrations/0007_service_roles.py`; viewer:
  `apps/viewer/src/api/service.ts`, `src/service/`, `src/ui/propertyTabs.ts`
- Tests: `backend/tests/test_service.py`, `test_service_db.py`, `test_service_concurrency.py`,
  `test_service_migrations.py`, `test_service_assistant.py`, `test_service_demo.py`, `test_permissions.py`;
  viewer: `tests/unit/service.test.ts`, `tests/e2e/service.spec.ts`
- API: [backend/README.md](../../backend/README.md#service-management-v060)

## Context

After handover a building is inspected and repaired. The platform needs to know which equipment is maintained, who does
the work, what was found, and who accepted it. The record must still be true years later, when the model has new versions
and people have left. This is corrective work and inspections created by hand. Recurring plans, the 3D service overlay,
manuals and assistant tools belong to later checkpoints.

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
  is marked "location uncertain". This is computed when read, so nothing is lost and work can continue. Confirming the
  location again is CP2.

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
- The migrations can be reversed only while no assets and no members with the new roles exist.

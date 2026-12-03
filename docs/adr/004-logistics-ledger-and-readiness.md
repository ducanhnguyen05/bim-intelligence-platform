# ADR-004: Logistics role, inventory ledger and material readiness

- Status: **Accepted** (2026-12-03, v0.4.0 plan and amendments approved by the project owner)
- Code: `backend/logistics/` (`models.py`, `services.py`, `readiness.py`, `queries.py`, `integrity.py`, `api.py`,
  `migrations/0002_integrity_triggers.py`), `backend/projects/access.py`, `projects/locks.py`,
  `backend/tasks/` (flag, history kind, readiness in task reads)
- Tests: `backend/tests/test_logistics_ledger.py`, `test_logistics_readiness.py`, `test_logistics_api.py`,
  `test_logistics_concurrency.py`, `test_logistics_project_deletion.py`, `test_permissions.py`

## Context

v0.4.0 lets a project track the materials its tasks need:

1. Managers define a task's material requirements.
2. A new **Logistics** role reviews them, records deliveries and receipts, and reserves and issues stock.
3. Managers and the assigned worker see whether a task is **materially ready**.

It is not an ERP or a warehouse system: one stock location per project, one currency, no purchasing, no
forecasting. What it must get right:

- quantities that never drift;
- stock that is never promised twice;
- commercial data (suppliers, references, prices, private notes) that never reaches managers or workers;
- behaviour under concurrent use that matches ADR-003.

## Decision

### Roles and capabilities

A fifth role, `logistics`, joins `owner`, `manager`, `worker` and `viewer`; the check constraint allows it. New
capabilities in `access.CAN`:

| Capability | Owner | Manager | Logistics | Worker | Viewer |
|---|---|---|---|---|---|
| `materials.search`, `inventory.view` (catalog, stock figures) | ✓ | ✓ | ✓ | | |
| `materials.manage`, `inventory.manage` (catalog edits, stock movements) | ✓ | | ✓ | | |
| `inventory.history` (the ledger) | ✓ | | ✓ | | |
| `commercial.view`, `commercial.manage` (suppliers, deliveries, prices) | ✓ | | ✓ | | |
| `requirements.manage` (add, change, cancel; "no materials needed") | ✓ | ✓ | | | |
| `requirements.review` (approve, request changes) | ✓ | | ✓ | | |
| `requirements.view_all` (any task's materials and readiness) | ✓ | ✓ | ✓ | own tasks | |

- **Errors** are as in ADR-003: non-members get 404, members without the capability get 403. A worker asking
  about a task not assigned to them gets 404.
- **Logistics and tasks:** Logistics has no task capability. It sees tasks only through requirement views, as a
  brief: title, status, priority, deadline, assignee username and element. No instructions and no history.
- **Responses per audience** are built from explicit field allowlists in `queries.py`:
  - managers get the catalog (code, name, unit, category), stock figures, requirements, readiness and estimates;
  - workers get their own tasks' requirements, readiness and estimates, without ids, stock or reviewer;
  - owners and Logistics also get suppliers, delivery references, prices, delivery notes, close reasons and the
    ledger with its reasons.
- **Shared vs private text:** the requirement `review_comment` is a shared operational note and appears in task
  history. Delivery notes, close reasons and ledger reasons are private.
- **History:** nothing copies supplier names or prices into task history.

### Schema

All tables carry `project_id`. Quantities are `numeric(14,3)`, prices `numeric(12,2)`, and JSON carries both as
decimal strings. `pcs` quantities are whole numbers. There is no unit conversion.

| Table | Purpose |
|---|---|
| `material` | catalog; code normalized (`[A-Z0-9._/-]{1,64}`, upper case), unique per project; unit fixed once used; archived, never deleted |
| `stock_balance` | one row per material (created by trigger): on hand, reserved, issued; derived |
| `supplier`, `delivery`, `delivery_line` | expected goods; `received_quantity` derived; a line can be closed with a reason |
| `task_material_requirement` | per task and material: required, reserved, issued (derived), status, note, review comment |
| `inventory_txn` | **the append-only ledger**, the source of truth for every stock quantity |
| `task.materials_not_required` | a manager's statement that a task needs no materials |

### The ledger and its derived counters

Stock changes only by inserting a ledger row. An AFTER INSERT trigger applies the row's deltas, in the same
statement, to:

- the stock balance;
- the requirement's reserved and issued quantities;
- the delivery line's received quantity.

| kind | on hand | reserved | issued | reference |
|---|---|---|---|---|
| `opening` (import, material without history) | +q | | | — |
| `receipt` | +q | | | delivery line |
| `correction` (reason) | ±q | | | delivery line only for −q |
| `reserve` | | +q | | requirement |
| `release` | | −q | | requirement |
| `issue` | −q | −q | +q | requirement |
| `return` (reason) | +q | | −q | requirement |

- A CHECK constraint (`inventory_txn_kind_rules`) fixes, for each kind:
  - the sign of each delta;
  - which references must be present and which must be absent;
  - whether a reason is required.
- A BEFORE INSERT trigger checks that:
  - the referenced requirement or line has the same material and project as the row;
  - `pcs` deltas are whole numbers;
  - `opening` is only used for a material without history.
- CHECK constraints on the counters are the last line of defence:
  - `0 ≤ reserved ≤ on_hand`;
  - `reserved + issued ≤ required`;
  - `0 ≤ received ≤ ordered`;
  - a cancelled requirement holds nothing.

**Protection against direct SQL** (verified by raw-SQL tests):

- **Ledger rows cannot be changed.** UPDATE is rejected, except setting `actor_id` to NULL when an account is
  deleted. A mistake is fixed by a new `correction`, `release` or `return` row.
- **Derived counters start at zero** on INSERT and change only from inside the ledger trigger
  (`pg_trigger_depth() >= 2`). A direct UPDATE of a counter is rejected, so counters cannot drift from the ledger.
- **A direct ledger INSERT** goes through the same checks and the same apply trigger.
- **Deletes:** a deferred constraint trigger on every logistics table rejects, at commit, a DELETE whose project
  still exists. Deleting a project (which deletes its rows in the same transaction) keeps working. No API deletes
  logistics rows: materials are archived, requirements cancelled.
- **Immutable references:** project, material, task, delivery and supplier references cannot change. A
  material's unit cannot change once it is used. Cross-project references are refused.

`manage.py verify_inventory [--project ID]` (`logistics/integrity.py`) recomputes:

- every balance, requirement counter and line received quantity from ledger sums;
- each material's balance against the sum of its requirements' reservations and issues.

It also checks references and limits. It exits with status 1 on any difference. The tests call the same check
after their scenarios.

### Stock movement rules

| Movement | Rules |
|---|---|
| Receipt | ≤ the line's remaining quantity (no over-receipt: extra goods are a correction); the line must be open |
| Reserve | only for an **approved** requirement on an **open** task whose element is valid; ≤ missing (required − reserved − issued) and ≤ available (on hand − reserved) |
| Issue | only from an existing reservation, and the requirement must **still be approved** at the moment of issue; open task, valid element |
| Release | ≤ reserved; always allowed |
| Return | ≤ issued, reason required; always allowed |
| Correction | reason required; on hand stays ≥ reserved (release first); with a line, only −q and received stays ≥ 0 |

- Every movement carries `row_version` (of the line or requirement) and a client `request_id`.
  - The row stores `request_hash` (sha256 of kind, references, quantity and reason).
  - The same id with the same payload returns the original row with `replayed: true`. This also covers a
    concurrent double submission: the replay check runs under the locks, before the `row_version` check.
  - The same id with a different payload is refused: `409 request_id_reused`.
- Completing a task consumes nothing. Reservations left on completed tasks are listed for Logistics to release.

### Requirement lifecycle

```
manager adds ──► pending_review ──approve──► approved
                      ▲   └─request changes (comment)─► changes_requested
                      └──── manager changes the quantity ────┘
manager cancels (nothing issued) ──► cancelled (terminal; its reservation is released)
```

- **One active requirement** per task and material (partial unique index). The material of a requirement cannot
  change.
- **Quantity changes** send the requirement back to `pending_review` and clear the review.
  - A lower quantity releases the reservation above it in the same transaction, with a ledger row
    "Requirement lowered from 4 to 3 by maria."
  - A quantity below what was issued is refused (`409 below_issued`): Logistics records a return first.
- **Completed tasks** freeze their requirements: no add, change, reserve or issue. Cancel, release and return stay
  possible. Reopening the task restores everything; requirements and reservations are untouched.
- **Archiving a material** blocks new requirements and delivery lines for it. Existing work continues: receipts
  on existing lines, reservations, issues, returns and corrections.
- **The "no materials needed" flag** and active requirements exclude each other. Adding a requirement clears the
  flag and records this in history. Setting the flag while active requirements exist is refused, by the service
  (`409 has_requirements`) and by a trigger.
- Every lifecycle step writes a `TaskEvent` of kind `materials`: material code, name and unit, quantities,
  statuses, and the review comment.

### Readiness

Readiness is computed in SQL as a queryset annotation (`readiness.annotate`), so task lists can filter and
paginate by it (`?readiness=`, `?at_risk=1`). It is independent of task status. Over the task's requirements that
are not cancelled, the first rule that applies gives the state:

1. no requirements: `not_required` if flagged, else `not_defined`;
2. any requirement not approved: `awaiting_review` (reservations never make it ready);
3. all covered by reserved + issued: `ready`;
4. some coverage: `partial`;
5. otherwise: `not_ready`.

- Only reservations and issued quantities count: not project stock, not incoming deliveries.
- Reservations are exclusive, so two tasks are never ready on the same unit.
- `at_risk` means:
  - the task is open;
  - its state is `not_defined`, `awaiting_review`, `not_ready` or `partial`;
  - its deadline is within `LOGISTICS_RISK_DAYS` (7) days, overdue included.
- `element_issue` (`removed`, `needs_review` or null) is reported **beside** readiness, never folded into it. The
  UI must not say "Ready" alone for an unresolved element.

### Availability estimates

For each requirement on an open task that is still missing something, the response includes `estimate: {source,
date}`. It is recomputed on every read and is never a commitment: only a reservation commits stock.

- **Queue, per material:**
  1. deadline ascending, tasks without a deadline last;
  2. priority high, normal, low;
  3. task creation time;
  4. requirement UUID.
- **Supply:**
  1. available stock (dated today);
  2. open lines expected today or later, by date then line;
  3. overdue lines.
- Supply is handed down the queue, and each unit counts once. A requirement gets the source of the last supply it
  needs:
  - `stock` (today);
  - `incoming` (that line's date);
  - `overdue` (no date: the delivery is late);
  - `none`.
- Requirements still awaiting review take part in the queue: they need material too. Unreceived goods are never
  stock.

### Lock order (extends ADR-003; `projects/locks.py`)

1. membership advisory lock: shared for every logistics mutation, which re-checks the role under it;
2. ModelVersion;
3. IfcModel: FOR SHARE for adding requirements, reserving and issuing;
4. BimObject;
5. material_import (CP2);
6. material rows, by id: FOR NO KEY UPDATE to edit or archive; FOR SHARE to reference (requirement, delivery
   line, correction, opening stock);
7. Task: FOR UPDATE for every TaskEvent writer; FOR SHARE for reserve and issue, so the task stays open;
8. requirement rows;
9. delivery line rows;
10. stock_balance rows;
11. inserts (TaskEvent, inventory_txn).

Counter rows are locked FOR NO KEY UPDATE, so foreign-key checks of concurrent inserts do not wait on them. Every
rule above is re-checked after the locks are taken.

### Code layout and the future AI surface

- **Writes:** `services.py`.
- **Reads:** `queries.py` and `readiness.py`.
- These are plain functions taking the acting user, which check capabilities themselves and do not depend on HTTP.
  `api.py` is a thin layer over them: a `LogisticsError` becomes its `{code, detail}` 4xx response.
- A future assistant will call these functions, never SQL, so it can see only what the user can see.

## Consequences

- Stock figures are exact and auditable: every quantity is a sum of immutable ledger rows. Drift is detectable
  (`verify_inventory`) and prevented at the database level.
- More logic lives in PL/pgSQL triggers than before. Raw-SQL tests and the reconciliation check cover it, and the
  migration is reversible.
- Operations race on the row versions of requirements and lines. Under concurrency, users see `409 stale` and
  reload; the concurrency tests cover:
  - two reservations of the last units;
  - double receipts, by one person and by two;
  - issue vs issue and issue vs release;
  - lowering vs reserving;
  - completing vs reserving;
  - ingestion vs reserving;
  - demotion vs reserving;
  - correction vs reserving.
- **Estimates:** a worker's estimate depends on other tasks' places in the queue. It reveals only a source and a
  date. Estimates are labelled as estimates.
- **Deferred to later checkpoints or releases:**
  - the Excel import (CP2; `opening` rows come only from it);
  - the user interface (CP2);
  - multiple warehouses or currencies;
  - purchasing;
  - batch operations.

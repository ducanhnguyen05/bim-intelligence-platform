# ADR-003: Roles, tasks on BIM objects, task history and concurrency

- Status: **Accepted** (2026-12-03, v0.3.0 plan and amendments approved by the project owner)
- Code: `backend/projects/access.py`, `projects/members.py`, `projects/locks.py`, `backend/tasks/`,
  `backend/bim/review.py`
- Tests: `backend/tests/test_permissions.py`, `test_members.py`, `test_tasks.py`, `test_task_concurrency.py`

## Context

v0.3.0 turns the platform into a construction management tool:

1. An owner shares a project with managers and workers.
2. A manager selects an element in 3D and creates a task for a worker.
3. The worker sees their elements coloured by status and reports progress.
4. The manager follows progress.

[ADR-002](002-data-model-and-identity.md) already sets how tasks must relate to element identity. They point at
`BimObject`. No new work goes to an ambiguous element. Nothing is transferred silently, and highlights must not
mislead. This ADR records the remaining decisions.

## Decision

### Roles and capabilities

A project member has exactly one role: `owner`, `manager`, `worker` or `viewer`. A database check constraint
allows only these values. All authorization goes through `access.require(user, project, capability)`, backed by
one table (`access.CAN`):

| Capability | Owner | Manager | Worker | Viewer |
|---|---|---|---|---|
| read project, models, versions, element data | ✓ | ✓ | ✓ | ✓ |
| `project.edit`, `project.delete` | ✓ | | | |
| `members.manage` (add, change role, remove) | ✓ | | | |
| `members.list` | ✓ | ✓ | | |
| `models.write` (create, rename, upload, retry) | ✓ | ✓ | | |
| `tasks.manage`, `tasks.view_all` | ✓ | ✓ | | |
| `tasks.view_own`, `tasks.update_own_status` | | | ✓ | |
| `identity.confirm` | ✓ | ✓ | | |

Errors:
- Non-members get `404` for everything in a project, so its existence is not revealed.
- Members without the capability get `403`.
- A worker asking for a task that is not currently assigned to them gets `404`.

Every member may leave a project.

### Membership rules

- **Adding members.** Owners add existing users by exact username. The answer says whether the username exists,
  so adding is rate-limited (`THROTTLE_MEMBERS`).
- **Last owner.** A project always keeps at least one owner; demoting or removing the last one is `409`.
- **Workers who leave.** When a worker is removed, leaves, or changes role:
  - their open tasks become unassigned, each with an `assignment` history event that says why;
  - completed tasks keep the assignee for the record.

  If such a completed task is reopened, it is unassigned at that moment.
- **Only workers are assignees.** Owners and managers direct the work; they are not assignees.

### Tasks

`task` columns:
- `bim_object` (the stable anchor), `project`, and `created_on_version`: the current version when the task was
  created;
- title, instructions, assignee, deadline, priority (low, normal, high);
- status, `completed_at`, `row_version`.

PostgreSQL enforces:
- The element belongs to a model of the task's project, and the creation version belongs to that model.
- `project`, `bim_object` and `created_on_version` never change after insert.
- An assignee, whenever set, is a `worker` member of the project.
- `completed_at` is set exactly when the status is `completed`.

Tasks are not deleted in v0.3.0. They go only when their project is deleted.

**Lifecycle.** Statuses: `not_started`, `in_progress`, `blocked`, `completed`.
- Every change between different statuses is allowed, except `completed` → `blocked` (reopen first). The same
  status again is `400 no_change`; a forbidden change is `400 invalid_transition`.
- Entering `blocked` needs a comment that says what blocks the task.
- Reopening a completed task needs a comment that says why.
- Workers may make every transition on their own tasks.

**History.** `task_event` is append-only; a trigger refuses updates. Event kinds:
- `created`
- `edit`: `{field: [old, new]}`
- `assignment`
- `status`: with its comment

Each event keeps the actor's username, so it stays readable after the account is deleted. The only update the
trigger allows is the database setting `actor_id` to `NULL` when that happens. Every mutation writes its event
in the same transaction.

v0.5.0 CP3: an event written while a confirmed assistant proposal runs also stores that proposal's id
(`ai_proposal`, no foreign key, so the history outlives the proposal record). The actor is still the user who
confirmed it; the history shows the event as made via the assistant (ADR-005 §9).

**History privacy.**
- Owners and managers see the full history.
- A worker sees the events from their most recent assignment on. In the assignment event that gave them the
  task, the previous assignee is replaced by `{"redacted": true}`.
- Earlier events are only counted (`earlier_events`).
- A worker who loses a task (reassigned, removed, role changed) gets `404` for it from then on.

### Concurrency

**Optimistic.** Every task change sends the `row_version` the client saw:
- a mismatch is `409 stale`, with the current task, so no update is lost silently;
- a successful change increments `row_version`.

**Pessimistic, one lock order** (`projects/locks.py`). Each transaction takes only the locks it needs, always in
this order:

| # | Lock | Taken by |
|---|---|---|
| 1 | project membership advisory lock | exclusive: membership changes. Shared: task mutations, identity confirmation |
| 2 | `model_version` row | ingestion only |
| 3 | `ifc_model` row | `FOR UPDATE`: ingestion, upload numbering, identity confirmation. `FOR SHARE`: task creation and reassignment |
| 4 | `bim_object` rows | ingestion, identity confirmation |
| 5 | `task` row (`FOR UPDATE`) | edit, reassign, status, unassignment on a membership change |
| 6 | `task_event` inserts | every task mutation |

Under these locks every operation re-checks:
- the caller's role;
- for workers, that the task is still theirs, judged on the locked row;
- the assignee's role;
- that the version is still the model's current one;
- the element's state (removed, needs review).

As a result:

| Race | What happens |
|---|---|
| Task creation vs an ingestion that moves the current version or flags the element | Creation waits for the ingestion and is then refused: `not_current_version` or `element_needs_review` |
| Reassignment, or a worker's status update, vs that worker's removal | The task change waits; it is then refused (`400 assignee_not_worker`) or invisible (`404`) |
| Status update by the previous assignee vs reassignment | `404`, not a `409` that would reveal the task |
| Two owners demoted at once | The second sees the result of the first; one owner is left |
| Confirmation vs a new version | Confirmation waits and is refused (`version_changed`) |

`backend/tests/test_task_concurrency.py` runs each race with real connections. Removing any single lock makes
the corresponding tests fail; this was checked when the tests were written.

### Element identity in task workflows (ADR-002 requirements)

- **No new work on ambiguous or removed elements.** Creating a task, and assigning one to a worker, are refused
  (`409`) while the element needs review or is not in the current version. Unassigning stays allowed.
- **Status reports stay possible.** A worker can still report on a task whose element became doubtful or was
  removed. Every task carries its element's state (`element.status`, `element.needs_review`), so the task is
  visibly marked whenever its element is. The flag is derived from the anchor, not copied onto the task.
- **Administrative vs verified progress.** The summary reports `completion_pct` over all tasks, and
  `verified_completion_pct` excluding tasks on removed elements or elements that need review. It also counts the
  unverified tasks, completed and open. `completion_pct` is `null` when there are no tasks.
- **No misleading highlights.** The overlay colours only elements of the model's current version (a historical
  version answers `available: false`). Elements that need review are listed under `suppressed` without a colour;
  removed elements are listed, not drawn. When several tasks share an element, one colour stands for all of them,
  by precedence: blocked, then in progress, then not started, then completed. An element is shown as completed
  only when all its tasks are.
- **Confirming an identity** (owner or manager) needs:
  - a note of at least 20 characters;
  - the version the reviewer inspected, which must still be current;
  - an element that is present in that version and no longer duplicated there.

  It appends `{code: "reviewed", by, at, version, note, previous_reasons}` to `review_reasons` and clears
  `needs_review`. It never moves tasks: `bim_object_id` cannot change.

## Consequences

- Authorization is one table plus one function; the permission matrix test covers every route × 6 principals
  (including anonymous and non-members), and fails if a route is added without an entry.
- Lock ordering is a rule developers must follow; `projects/locks.py` documents it, and the concurrency tests
  guard the critical paths.
- Workers see the colours and history of their own work only. Owners and managers keep the full audit trail.
- Polling (30 s plus after every change) instead of push means other users' changes can take up to 30 s to show.

## Alternatives considered

- **Per-object permissions (e.g. django-guardian).** Rejected: roles per project are enough, and one capability
  table is easier to test exhaustively.
- **Allowing managers as assignees.** Rejected for v0.3.0 (decision 1). It would blur "who does the work" in the
  worker views.
- **Blocking a worker's removal while they have open tasks.** Rejected (decision 2). Unassigning with a history
  event keeps owners in control and the record complete.
- **Copying `needs_review` onto tasks.** Rejected: two flags could disagree. The task reads its anchor's state.

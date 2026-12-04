"""Row and advisory locks shared by membership, task, identity and logistics operations.

Lock order (ADR-003, extended by ADR-004). Every transaction takes the locks it needs in this order and skips the
ones it does not:

 1. project membership advisory lock: exclusive for membership changes, shared for every task and logistics
    mutation (so a role change or removal serializes with them, and they re-check the role under the lock)
1a. ai_proposal row, FOR UPDATE: confirming or rejecting an assistant proposal (v0.5.0 CP3, ADR-005 §9). One
    decision per proposal; the confirmation then takes the locks of the service it runs (3-11), in this order
 2. ModelVersion row (ingestion only)
 3. IfcModel row: FOR UPDATE for ingestion, upload numbering and identity confirmation; FOR SHARE for task
    creation and reassignment, and for adding requirements, reserving and issuing (element checks)
 4. BimObject rows
 5. material_import row (import confirmation)
 6. material rows, ordered by id: FOR NO KEY UPDATE to edit or archive; FOR SHARE to reference them
 7. Task row: FOR UPDATE for task changes and every operation that writes a TaskEvent; FOR SHARE for reserving
    and issuing (the task must stay open)
 8. task_material_requirement rows, ordered by id
 9. delivery_line rows, ordered by id
10. stock_balance rows, ordered by material id
11. inserts: TaskEvent, inventory_txn (whose trigger updates rows 8-10, already locked)
12. Project row, FOR UPDATE through an UPDATE: the provenance taint at the end of an upload or import (v0.5.0)

All of these must be called inside transaction.atomic(); the locks are released at commit or rollback.
"""

from __future__ import annotations

from django.db import connection

MEMBERSHIP_LOCK_NAMESPACE = 0x1FF  # pg_advisory_xact_lock(namespace, hashtext(project id))


def membership(project_id, *, shared: bool) -> None:
    fn = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    with connection.cursor() as c:
        c.execute(f"SELECT {fn}(%s, hashtext(%s))", [MEMBERSHIP_LOCK_NAMESPACE, str(project_id)])


def model_for_share(model_id):
    """Locks the model row against ingestion (which holds it FOR UPDATE) and returns its current version id."""
    with connection.cursor() as c:
        c.execute("SELECT current_version_id FROM ifc_model WHERE id = %s FOR SHARE", [model_id])
        row = c.fetchone()
    return row[0] if row else None


def task_for_share(task_id) -> str | None:
    """Locks the task row against status changes (FOR UPDATE) and returns its status."""
    with connection.cursor() as c:
        c.execute("SELECT status FROM task WHERE id = %s FOR SHARE", [task_id])
        row = c.fetchone()
    return row[0] if row else None


def materials_for_share(material_ids) -> None:
    """Locks material rows against edits and archiving while they are being referenced."""
    ids = sorted({str(i) for i in material_ids})
    if ids:
        with connection.cursor() as c:
            c.execute("SELECT id FROM material WHERE id = ANY(%s::uuid[]) ORDER BY id FOR SHARE", [ids])

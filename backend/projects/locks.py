"""Row and advisory locks shared by membership, task and identity operations.

Lock order (ADR-003). Every transaction takes the locks it needs in this order and skips the ones it does not:

1. project membership advisory lock: exclusive for membership changes, shared for task mutations
2. ModelVersion row (ingestion only)
3. IfcModel row: FOR UPDATE for ingestion, upload numbering and identity confirmation; FOR SHARE for task
   creation and reassignment
4. BimObject rows
5. Task row
6. TaskEvent inserts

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

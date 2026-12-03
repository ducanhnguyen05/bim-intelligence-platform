"""Inventory reconciliation (ADR-004): every derived counter recomputed from the append-only ledger.

The ledger (inventory_txn) is the source of truth. stock_balance, the reserved/issued quantities of requirements
and the received quantity of delivery lines are maintained from it by a trigger; this module checks, in SQL, that
they still equal the ledger sums, and a few cross-row rules no single CHECK constraint can express. It is used by
`manage.py verify_inventory`, by the integration and concurrency tests after every scenario, and on demo data.
"""

from __future__ import annotations

from django.db import connection

# Each check: (description, SQL returning one row per difference; %(project)s is NULL or a project id).
CHECKS = [
    (
        "material without a stock balance, or in another project than its balance",
        """
        SELECT m.code, m.project_id, b.project_id
        FROM material m LEFT JOIN stock_balance b ON b.material_id = m.id
        WHERE (%(project)s::uuid IS NULL OR m.project_id = %(project)s::uuid)
          AND (b.material_id IS NULL OR b.project_id <> m.project_id)
        """,
    ),
    (
        "stock balance (on hand, reserved, issued) differs from the ledger",
        """
        SELECT m.code, b.on_hand, b.reserved, b.issued,
               coalesce(t.on_hand, 0), coalesce(t.reserved, 0), coalesce(t.issued, 0)
        FROM material m
        JOIN stock_balance b ON b.material_id = m.id
        LEFT JOIN (
            SELECT material_id, sum(on_hand_delta) AS on_hand, sum(reserved_delta) AS reserved,
                   sum(issued_delta) AS issued
            FROM inventory_txn GROUP BY material_id
        ) t ON t.material_id = m.id
        WHERE (%(project)s::uuid IS NULL OR m.project_id = %(project)s::uuid)
          AND (b.on_hand, b.reserved, b.issued)
              IS DISTINCT FROM (coalesce(t.on_hand, 0), coalesce(t.reserved, 0), coalesce(t.issued, 0))
        """,
    ),
    (
        "requirement reserved/issued quantities differ from the ledger",
        """
        SELECT r.id, r.reserved_quantity, r.issued_quantity, coalesce(t.reserved, 0), coalesce(t.issued, 0)
        FROM task_material_requirement r
        LEFT JOIN (
            SELECT requirement_id, sum(reserved_delta) AS reserved, sum(issued_delta) AS issued
            FROM inventory_txn WHERE requirement_id IS NOT NULL GROUP BY requirement_id
        ) t ON t.requirement_id = r.id
        WHERE (%(project)s::uuid IS NULL OR r.project_id = %(project)s::uuid)
          AND (r.reserved_quantity, r.issued_quantity) IS DISTINCT FROM (coalesce(t.reserved, 0), coalesce(t.issued, 0))
        """,
    ),
    (
        "delivery line received quantity differs from the ledger",
        """
        SELECT l.id, l.received_quantity, coalesce(t.received, 0)
        FROM delivery_line l
        LEFT JOIN (
            SELECT delivery_line_id, sum(on_hand_delta) AS received
            FROM inventory_txn WHERE delivery_line_id IS NOT NULL GROUP BY delivery_line_id
        ) t ON t.delivery_line_id = l.id
        WHERE (%(project)s::uuid IS NULL OR l.project_id = %(project)s::uuid)
          AND l.received_quantity IS DISTINCT FROM coalesce(t.received, 0)
        """,
    ),
    (
        "reservations or issues of a material's requirements differ from its stock balance",
        """
        SELECT m.code, b.reserved, b.issued, coalesce(r.reserved, 0), coalesce(r.issued, 0)
        FROM material m
        JOIN stock_balance b ON b.material_id = m.id
        LEFT JOIN (
            SELECT material_id, sum(reserved_quantity) AS reserved, sum(issued_quantity) AS issued
            FROM task_material_requirement GROUP BY material_id
        ) r ON r.material_id = m.id
        WHERE (%(project)s::uuid IS NULL OR m.project_id = %(project)s::uuid)
          AND (b.reserved, b.issued) IS DISTINCT FROM (coalesce(r.reserved, 0), coalesce(r.issued, 0))
        """,
    ),
    (
        "ledger row whose requirement or delivery line is for another material or project",
        """
        SELECT t.id, t.kind
        FROM inventory_txn t
        LEFT JOIN task_material_requirement r ON r.id = t.requirement_id
        LEFT JOIN delivery_line l ON l.id = t.delivery_line_id
        JOIN material m ON m.id = t.material_id
        WHERE (%(project)s::uuid IS NULL OR t.project_id = %(project)s::uuid)
          AND (m.project_id <> t.project_id
               OR (r.id IS NOT NULL AND (r.material_id <> t.material_id OR r.project_id <> t.project_id))
               OR (l.id IS NOT NULL AND (l.material_id <> t.material_id OR l.project_id <> t.project_id)))
        """,
    ),
    (
        "stock balance outside its limits (negative, or more reserved than on hand)",
        """
        SELECT m.code, b.on_hand, b.reserved, b.issued
        FROM stock_balance b JOIN material m ON m.id = b.material_id
        WHERE (%(project)s::uuid IS NULL OR b.project_id = %(project)s::uuid)
          AND (b.on_hand < 0 OR b.reserved < 0 OR b.issued < 0 OR b.reserved > b.on_hand)
        """,
    ),
]


def verify(project_id=None) -> list[str]:
    """Differences between the derived counters and the ledger, as readable lines: [] means consistent."""
    problems = []
    with connection.cursor() as cursor:
        for description, sql in CHECKS:
            cursor.execute(sql, {"project": str(project_id) if project_id else None})
            problems += [f"{description}: {', '.join(str(v) for v in row)}" for row in cursor.fetchall()]
    return problems


def totals(project_id=None) -> dict:
    """How much was checked: materials and ledger rows."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT (SELECT count(*) FROM material
                    WHERE %(project)s::uuid IS NULL OR project_id = %(project)s::uuid),
                   (SELECT count(*) FROM inventory_txn
                    WHERE %(project)s::uuid IS NULL OR project_id = %(project)s::uuid)
            """,
            {"project": str(project_id) if project_id else None},
        )
        materials, rows = cursor.fetchone()
    return {"materials": materials, "ledger_rows": rows}

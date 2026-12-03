"""The inventory ledger and its derived counters (v0.4.0, ADR-004): stock movements, their limits, idempotency, and
the database protections that hold even for direct SQL."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.core.management import CommandError, call_command
from django.db import IntegrityError, connection, transaction

from logistics import quantities, queries, services
from logistics.errors import LogisticsError
from logistics.integrity import verify
from logistics.models import DeliveryLine, InventoryTxn, Material, StockBalance, TaskMaterialRequirement

from .logistics_helpers import (
    SOON,
    balance,
    consistent,
    delivery,
    held,
    material,
    move,
    refused,
    requirement,
    rid,
    row_version,
    supplier,
    task,
)

pytestmark = pytest.mark.django_db


def sql(statement, params=()):
    """Run SQL in a savepoint, so a refused statement leaves the test's transaction usable."""
    with transaction.atomic(), connection.cursor() as c:
        c.execute(statement, params)


def figures(site, m) -> dict:
    return queries.material_detail(site.lena, m.pk)


# --- receipts and deliveries ---------------------------------------------------------------------------------------


def test_a_partial_delivery_adds_what_arrived_to_stock_and_keeps_the_rest_incoming(lx):
    (line,) = delivery(lx, supplier(lx), "PO-1", [(lx.hinge, "30", SOON, "2.40")])
    assert figures(lx, lx.hinge)["incoming"] == "30"
    move(lx, "receipt", "20", line=line)
    line.refresh_from_db()
    assert (balance(lx.hinge), line.received_quantity, line.remaining) == (("24", "0", "0"), 20, 10)
    f = figures(lx, lx.hinge)
    assert (f["on_hand"], f["available"], f["incoming"], f["next_expected"]) == ("24", "24", "10", SOON.isoformat())
    assert refused(move, lx, "receipt", "11", line=line) == "over_receipt"
    move(lx, "receipt", "10", line=line)
    assert queries.line_status(DeliveryLine.objects.get(pk=line.pk)) == "received"
    assert figures(lx, lx.hinge)["incoming"] == "0"
    assert consistent()


def test_closing_a_line_stops_its_remainder_counting_as_incoming(lx):
    (line,) = delivery(lx, supplier(lx), "PO-1", [(lx.hinge, "30", SOON, None)])
    move(lx, "receipt", "5", line=line)
    assert refused(services.update_delivery_line, lx.lena, lx.project, line.pk, 2, close=True) == "required"
    services.update_delivery_line(lx.lena, lx.project, line.pk, 2, close=True, close_reason="Supplier ran out")
    line.refresh_from_db()
    assert (line.remaining, queries.line_status(line), figures(lx, lx.hinge)["incoming"]) == (0, "closed", "0")
    assert refused(move, lx, "receipt", "1", line=line) == "line_closed"
    assert consistent()


def test_a_stale_row_version_stops_a_second_person_recording_the_same_receipt(lx):
    (line,) = delivery(lx, supplier(lx), "PO-1", [(lx.hinge, "30", SOON, None)])
    first = {"kind": "receipt", "quantity": "20", "delivery_line_id": str(line.pk), "row_version": 1}
    services.post_transaction(lx.lena, lx.project, request_id=rid(), **first)
    assert refused(services.post_transaction, lx.owner, lx.project, request_id=rid(), **first) == "stale"
    assert balance(lx.hinge) == ("24", "0", "0")


# --- reservations and issues -------------------------------------------------------------------------------------


def test_reserve_issue_release_and_return_keep_every_counter_equal_to_the_ledger(lx):
    req = requirement(lx, task(lx), lx.hinge, "3")
    move(lx, "reserve", "3", req=req)
    assert (balance(lx.hinge), held(req), figures(lx, lx.hinge)["available"]) == (("4", "3", "0"), ("3", "0"), "1")
    move(lx, "issue", "2", req=req)
    assert (balance(lx.hinge), held(req)) == (("2", "1", "2"), ("1", "2"))
    move(lx, "release", "1", req=req)
    assert (balance(lx.hinge), held(req)) == (("2", "0", "2"), ("0", "2"))
    assert refused(move, lx, "return", "1", req=req) == "reason_required"
    move(lx, "return", "1", req=req, reason="Wrong size")
    assert (balance(lx.hinge), held(req)) == (("3", "0", "1"), ("0", "1"))
    kinds = list(InventoryTxn.objects.filter(material=lx.hinge).order_by("id").values_list("kind", flat=True))
    assert kinds == ["opening", "reserve", "issue", "release", "return"]
    assert consistent()


def test_a_reservation_is_limited_by_available_stock_and_by_what_is_missing(lx):
    first = requirement(lx, task(lx, "Door 1"), lx.hinge, "10")
    second = requirement(lx, task(lx, "Door 2"), lx.hinge, "2")
    with pytest.raises(LogisticsError) as e:
        move(lx, "reserve", "5", req=first)
    assert (e.value.code, e.value.extra) == ("insufficient_stock", {"available": "4"})
    move(lx, "reserve", "4", req=first)
    assert refused(move, lx, "reserve", "1", req=second) == "insufficient_stock"  # not promised twice
    lx_line = delivery(lx, supplier(lx), "PO-1", [(lx.hinge, "20", SOON, None)])[0]
    move(lx, "receipt", "20", line=lx_line)
    assert refused(move, lx, "reserve", "7", req=first) == "over_reservation"  # 6 missing
    move(lx, "reserve", "6", req=first)
    assert balance(lx.hinge) == ("24", "10", "0")
    assert consistent()


def test_issuing_needs_a_reservation_and_a_requirement_that_is_still_approved(lx):
    req = requirement(lx, task(lx), lx.hinge, "3")
    assert refused(move, lx, "issue", "1", req=req) == "not_reserved"
    move(lx, "reserve", "2", req=req)
    services.update_requirement(lx.maria, req.pk, 3, quantity="4")  # back to review, the reservation stays
    assert held(req) == ("2", "0")
    assert refused(move, lx, "issue", "1", req=req) == "not_approved"
    assert refused(move, lx, "reserve", "1", req=req) == "not_approved"
    move(lx, "release", "1", req=req)  # a release is always possible
    r = TaskMaterialRequirement.objects.get(pk=req.pk)
    services.review_requirement(lx.lena, req.pk, r.row_version, "approve")
    move(lx, "issue", "1", req=req)
    assert (balance(lx.hinge), held(req)) == (("3", "0", "1"), ("0", "1"))
    assert consistent()


def test_return_is_limited_to_what_was_issued(lx):
    req = requirement(lx, task(lx), lx.hinge, "2")
    move(lx, "reserve", "2", req=req)
    move(lx, "issue", "2", req=req)
    assert refused(move, lx, "return", "3", req=req, reason="Count") == "over_return"
    assert refused(move, lx, "release", "1", req=req) == "over_release"


# --- corrections ----------------------------------------------------------------------------------------------------


def test_a_correction_needs_a_reason_and_cannot_remove_reserved_stock(lx):
    assert refused(move, lx, "correction", "-1", m=lx.hinge) == "reason_required"
    move(lx, "reserve", "3", req=requirement(lx, task(lx), lx.hinge, "3"))
    with pytest.raises(LogisticsError) as e:
        move(lx, "correction", "-2", m=lx.hinge, reason="Two found damaged")
    assert (e.value.code, e.value.extra) == ("below_reserved", {"on_hand": "4", "reserved": "3"})
    move(lx, "correction", "-1", m=lx.hinge, reason="One found damaged")
    move(lx, "correction", "2", m=lx.hinge, reason="Found in the van")
    assert refused(move, lx, "correction", "0.5", m=lx.hinge, reason="Half") == "invalid_quantity"
    move(lx, "correction", "-0.25", m=lx.cable, reason="Offcut")
    assert (balance(lx.hinge), balance(lx.cable)) == (("5", "3", "0"), ("100.25", "0", "0"))
    assert consistent()


def test_a_correction_on_a_delivery_line_only_takes_back_received_goods(lx):
    (line,) = delivery(lx, supplier(lx), "PO-1", [(lx.hinge, "10", SOON, None)])
    move(lx, "receipt", "5", line=line)
    assert refused(move, lx, "correction", "1", line=line, reason="More") == "invalid_quantity"
    assert refused(move, lx, "correction", "-6", line=line, reason="Less") == "below_received"
    move(lx, "correction", "-2", line=line, reason="Two were counted twice")
    line.refresh_from_db()
    assert (line.received_quantity, line.remaining, balance(lx.hinge)) == (3, 7, ("7", "0", "0"))
    assert consistent()


# --- quantities ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value", ["0", "-1", "1.0001", "1e10", "abc", "", None, True, float("nan"), float("inf"), "NaN", [1], "9" * 41]
)
def test_invalid_quantities_are_refused(value):
    with pytest.raises(LogisticsError) as e:
        quantities.quantity(value, "m")
    assert e.value.status == 400


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [("2.5", "m", "2.5"), (0.1, "m", "0.1"), (3, "pcs", "3"), ("3.000", "pcs", "3"), (" 7 ", "kg", "7")],
)
def test_quantities_are_exact_decimals(value, unit, expected):
    assert quantities.text(quantities.quantity(value, unit)) == expected


def test_pieces_are_whole_numbers():
    assert quantities.quantity("2", "pcs") == Decimal(2)
    with pytest.raises(LogisticsError, match="whole"):
        quantities.quantity("2.5", "pcs")


# --- idempotency -----------------------------------------------------------------------------------------------------


def test_a_repeated_request_is_replayed_and_a_reused_id_with_another_payload_is_refused(lx):
    req = requirement(lx, task(lx), lx.hinge, "3")
    request_id = rid()
    body = {"kind": "reserve", "requirement_id": str(req.pk), "quantity": "2", "request_id": request_id,
            "row_version": row_version(req)}  # fmt: skip
    first, replayed_first = services.post_transaction(lx.lena, lx.project, **body)
    again, replayed_again = services.post_transaction(lx.lena, lx.project, **body)  # a double click
    assert (again.pk, replayed_first, replayed_again) == (first.pk, False, True)
    assert InventoryTxn.objects.filter(request_id=request_id).count() == 1
    changed = body | {"quantity": "1", "row_version": row_version(req)}
    assert refused(services.post_transaction, lx.lena, lx.project, **changed) == "request_id_reused"
    assert held(req) == ("2", "0")
    assert refused(services.post_transaction, lx.lena, lx.project, **(body | {"request_id": None})) == (
        "request_id_required"
    )
    assert consistent()


def test_opening_stock_is_only_for_a_material_without_history(lx):
    assert refused(services.record_opening_stock, lx.owner, lx.project, lx.hinge.pk, "1") == "has_history"
    assert refused(move, lx, "opening", "1", m=lx.hinge) == "invalid_kind"  # never through the API
    with pytest.raises(IntegrityError, match="without stock history"):
        sql(
            "INSERT INTO inventory_txn (project_id, material_id, kind, on_hand_delta, reserved_delta, issued_delta,"
            " reason, actor_name, at, request_hash) VALUES (%s, %s, 'opening', 1, 0, 0, '', 'x', now(), '')",
            [lx.project.pk, lx.hinge.pk],
        )


# --- the catalog ---------------------------------------------------------------------------------------------------


def test_the_unit_cannot_change_once_a_material_is_used(lx):
    assert refused(services.update_material, lx.lena, lx.project, lx.hinge.pk, 1, {"unit": "kg"}) == "unit_in_use"
    with pytest.raises(IntegrityError, match="unit cannot change"):
        sql("UPDATE material SET unit = 'kg' WHERE id = %s", [lx.hinge.pk])
    new = material(lx, "SCREW-01")
    services.update_material(lx.lena, lx.project, new.pk, 1, {"unit": "kg"})
    assert Material.objects.get(pk=new.pk).unit == "kg"


@pytest.mark.parametrize(("code", "result"), [(" hinge-01 ", "duplicate_code"), ("bad code", "invalid_code"),
                                               ("", "invalid_code"), ("X" * 65, "invalid_code")])  # fmt: skip
def test_product_codes_are_normalized_and_unique(lx, code, result):
    assert refused(material, lx, code) == result


def test_an_archived_material_takes_no_new_requirements_or_lines_but_existing_work_continues(lx):
    req = requirement(lx, task(lx, "Door 1"), lx.hinge, "2")
    (line,) = delivery(lx, supplier(lx), "PO-1", [(lx.hinge, "10", SOON, None)])
    services.update_material(lx.lena, lx.project, lx.hinge.pk, 1, {"archived": True})
    assert refused(requirement, lx, task(lx, "Door 2"), lx.hinge, "1") == "material_archived"
    assert refused(delivery, lx, supplier(lx, "Other"), "PO-2", [(lx.hinge, "1", SOON, None)]) == "material_archived"
    move(lx, "receipt", "10", line=line)
    move(lx, "reserve", "2", req=req)
    move(lx, "issue", "2", req=req)
    move(lx, "correction", "-1", m=lx.hinge, reason="Count")
    assert balance(lx.hinge) == ("11", "0", "2")
    assert [m["code"] for m in queries.materials(lx.lena, lx.project, include_archived=True)] == [
        "CABLE-3X1.5", "HINGE-01"
    ]  # fmt: skip
    assert [m["code"] for m in queries.materials(lx.lena, lx.project)] == ["CABLE-3X1.5"]
    assert consistent()


# --- database protections (direct SQL) -----------------------------------------------------------------------------


def test_ledger_rows_cannot_be_changed(lx):
    txn = InventoryTxn.objects.filter(material=lx.hinge).get()
    for statement in (
        "UPDATE inventory_txn SET on_hand_delta = 40 WHERE id = %s",
        "UPDATE inventory_txn SET reason = 'edited' WHERE id = %s",
        "UPDATE inventory_txn SET actor_id = NULL, reason = 'edited' WHERE id = %s",
    ):
        with pytest.raises(IntegrityError, match="cannot be changed"):
            sql(statement, [txn.pk])


def test_derived_counters_cannot_be_written_directly(lx):
    req = requirement(lx, task(lx), lx.hinge, "3")
    (line,) = delivery(lx, supplier(lx), "PO-1", [(lx.hinge, "10", SOON, None)])
    for statement, pk in (
        ("UPDATE stock_balance SET on_hand = 400 WHERE material_id = %s", lx.hinge.pk),
        ("UPDATE stock_balance SET reserved = 1 WHERE material_id = %s", lx.hinge.pk),
        ("UPDATE task_material_requirement SET reserved_quantity = 1 WHERE id = %s", req.pk),
        ("UPDATE task_material_requirement SET issued_quantity = 1 WHERE id = %s", req.pk),
        ("UPDATE delivery_line SET received_quantity = 5 WHERE id = %s", line.pk),
    ):
        with pytest.raises(IntegrityError, match="only through"):
            sql(statement, [pk])
    assert consistent()


def test_a_direct_ledger_insert_goes_through_the_same_checks_and_counters(lx):
    (line,) = delivery(lx, supplier(lx), "PO-1", [(lx.hinge, "10", SOON, None)])
    insert = (
        "INSERT INTO inventory_txn (project_id, material_id, kind, on_hand_delta, reserved_delta, issued_delta,"
        " delivery_line_id, requirement_id, reason, actor_name, at, request_hash)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, '', 'sql', now(), '')"
    )
    sql(insert, [lx.project.pk, lx.hinge.pk, "receipt", 3, 0, 0, line.pk, None])
    line.refresh_from_db()
    assert (balance(lx.hinge), line.received_quantity) == (("7", "0", "0"), 3)
    assert consistent()
    # A receipt line of another material, a reservation without a requirement, over-reservation, fractions:
    with pytest.raises(IntegrityError, match="same material"):
        sql(insert, [lx.project.pk, lx.cable.pk, "receipt", 3, 0, 0, line.pk, None])
    with pytest.raises(IntegrityError, match="inventory_txn_kind_rules"):
        sql(insert, [lx.project.pk, lx.hinge.pk, "reserve", 0, 1, 0, None, None])
    req = requirement(lx, task(lx), lx.hinge, "8")
    with pytest.raises(IntegrityError, match="stock_reserved_within_on_hand"):
        sql(insert, [lx.project.pk, lx.hinge.pk, "reserve", 0, 8, 0, None, req.pk])
    with pytest.raises(IntegrityError, match="whole numbers"):
        sql(insert, [lx.project.pk, lx.hinge.pk, "receipt", "0.5", 0, 0, line.pk, None])
    with pytest.raises(IntegrityError, match="inventory_txn_kind_rules"):  # an issue must move all three counters
        sql(insert, [lx.project.pk, lx.hinge.pk, "issue", -1, 0, 1, None, req.pk])
    assert consistent()


def test_rows_of_another_project_cannot_be_referenced(lx, make_project, bob):
    other = make_project(bob, "Other")
    foreign = services.create_material(bob, other, code="FOREIGN-1", name="Foreign", unit="pcs")
    t = task(lx)
    with pytest.raises(IntegrityError, match="same material and project|must belong"):
        sql(
            "INSERT INTO inventory_txn (project_id, material_id, kind, on_hand_delta, reserved_delta, issued_delta,"
            " reason, actor_name, at, request_hash) VALUES (%s, %s, 'correction', 1, 0, 0, 'x', 'sql', now(), '')",
            [lx.project.pk, foreign.pk],
        )
    with pytest.raises(IntegrityError, match="must belong to its project"):
        sql(
            "INSERT INTO task_material_requirement (id, project_id, task_id, material_id, required_quantity,"
            " reserved_quantity, issued_quantity, status, note, review_comment, row_version, created_at, updated_at)"
            " VALUES (gen_random_uuid(), %s, %s, %s, 1, 0, 0, 'pending_review', '', '', 1, now(), now())",
            [lx.project.pk, t.pk, foreign.pk],
        )
    assert refused(requirement, lx, t, foreign, "1") == "material_not_found"


def test_counters_start_at_zero_even_when_inserted_directly(lx):
    t = task(lx)
    (line,) = delivery(lx, supplier(lx), "PO-1", [(lx.hinge, "10", SOON, None)])
    with pytest.raises(IntegrityError, match="starts with nothing"):
        sql(
            "INSERT INTO task_material_requirement (id, project_id, task_id, material_id, required_quantity,"
            " reserved_quantity, issued_quantity, status, note, review_comment, row_version, created_at, updated_at)"
            " VALUES (gen_random_uuid(), %s, %s, %s, 5, 5, 0, 'approved', '', '', 1, now(), now())",
            [lx.project.pk, t.pk, lx.hinge.pk],
        )
    with pytest.raises(IntegrityError, match="nothing is received yet"):
        sql(
            "INSERT INTO delivery_line (id, project_id, delivery_id, material_id, ordered_quantity, received_quantity,"
            " expected_date, close_reason, row_version, created_at, updated_at)"
            " VALUES (gen_random_uuid(), %s, %s, %s, 5, 5, now(), '', 1, now(), now())",
            [lx.project.pk, line.delivery_id, lx.cable.pk],
        )


def test_logistics_rows_cannot_be_deleted_while_their_project_exists(lx):
    req = requirement(lx, task(lx), lx.hinge, "1")
    for statement, pk in (
        ("DELETE FROM inventory_txn WHERE material_id = %s", lx.hinge.pk),
        ("DELETE FROM task_material_requirement WHERE id = %s", req.pk),
    ):
        with (
            pytest.raises(IntegrityError, match="only together with their project"),
            transaction.atomic(),
            connection.cursor() as c,
        ):
            c.execute("SET CONSTRAINTS ALL IMMEDIATE")  # the guard is deferred to commit
            c.execute(statement, [pk])
    assert consistent()


def test_deleting_an_account_keeps_its_ledger_rows(lx):
    move(lx, "reserve", "1", req=requirement(lx, task(lx), lx.hinge, "1"))
    lx.lena.delete()
    rows = InventoryTxn.objects.filter(kind="reserve")
    assert [(t.actor_id, t.actor_name) for t in rows] == [(None, "lena")]
    assert consistent()


# --- reconciliation -------------------------------------------------------------------------------------------------


def test_verify_inventory_reports_counters_that_differ_from_the_ledger(lx, capsys):
    call_command("verify_inventory")
    assert "Inventory consistent: 2 materials, 2 ledger rows." in capsys.readouterr().out
    with connection.cursor() as c:  # simulate drift by switching the guards off (rolled back with the test)
        c.execute("SET CONSTRAINTS ALL IMMEDIATE")  # no pending deferred checks: ALTER TABLE needs that
        c.execute("ALTER TABLE stock_balance DISABLE TRIGGER USER")
        c.execute("UPDATE stock_balance SET on_hand = on_hand + 1 WHERE material_id = %s", [lx.hinge.pk])
        c.execute("ALTER TABLE stock_balance ENABLE TRIGGER USER")
    problems = verify(lx.project.pk)
    assert len(problems) == 1 and "HINGE-01" in problems[0] and "differs from the ledger" in problems[0]
    with pytest.raises(CommandError, match="1 inventory difference"):
        call_command("verify_inventory", "--project", str(lx.project.pk))
    assert StockBalance.objects.get(pk=lx.hinge.pk).on_hand == 5

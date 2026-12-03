"""Concurrent stock movements and requirement changes (v0.4.0, ADR-004 lock order), on real parallel connections.

As in test_task_concurrency: the first operation stops inside its transaction after taking its locks, the second
starts on its own connection and must block, then the first finishes and the second decides on the committed state.
Every test ends with the reconciliation check: counters equal the ledger.
"""

from __future__ import annotations

import pytest

from bim import ingest as ingest_module
from bim.ingest import ingest
from bim.models import BimObject
from logistics import services
from logistics.models import InventoryTxn, StockBalance, TaskMaterialRequirement
from projects import members
from tasks import services as task_services

from .ifc_edits import WALL_EAST, WALL_SOUTH, demo_bytes
from .logistics_helpers import (
    SOON,
    balance,
    consistent,
    delivery,
    held,
    move,
    requirement,
    rid,
    row_version,
    supplier,
    task,
)
from .test_review_findings import reassigned_wall_south, upload
from .test_task_concurrency import code, race

pytestmark = pytest.mark.django_db(transaction=True)


def reserve(site, req, quantity, rv=None, request_id=None):
    return lambda: services.post_transaction(
        site.lena, site.project, kind="reserve", requirement_id=str(req.pk), quantity=quantity,
        row_version=rv if rv is not None else row_version(req), request_id=request_id or rid(),
    )  # fmt: skip


def test_two_reservations_of_the_last_units_one_wins(lx, monkeypatch):
    a = requirement(lx, task(lx, "Door 1"), lx.hinge, "4")
    b = requirement(lx, task(lx, "Door 2", global_id=WALL_EAST), lx.hinge, "4")
    r1, r2 = race(monkeypatch, services, "insert_txn", reserve(lx, a, "3"), reserve(lx, b, "3"))
    assert (code(r1), code(r2)) == ("ok", "insufficient_stock")
    assert (balance(lx.hinge), held(a), held(b)) == (("4", "3", "0"), ("3", "0"), ("0", "0"))
    assert consistent()


def test_a_double_submitted_receipt_is_recorded_once(lx, monkeypatch):
    (line,) = delivery(lx, supplier(lx), "PO-1", [(lx.hinge, "30", SOON, None)])
    request_id = rid()

    def receive():
        return services.post_transaction(
            lx.lena, lx.project, kind="receipt", delivery_line_id=str(line.pk), quantity="20", row_version=1,
            request_id=request_id,
        )  # fmt: skip

    r1, r2 = race(monkeypatch, services, "insert_txn", receive, receive)
    assert (code(r1), code(r2)) == ("ok", "ok")
    assert (r1["value"][1], r2["value"][1], r1["value"][0].pk == r2["value"][0].pk) == (False, True, True)
    assert InventoryTxn.objects.filter(kind="receipt").count() == 1
    assert balance(lx.hinge) == ("24", "0", "0")
    assert consistent()


def test_two_people_recording_the_same_receipt_one_gets_stale(lx, monkeypatch):
    (line,) = delivery(lx, supplier(lx), "PO-1", [(lx.hinge, "30", SOON, None)])

    def receive(user):
        return lambda: services.post_transaction(
            user, lx.project, kind="receipt", delivery_line_id=str(line.pk), quantity="20", row_version=1,
            request_id=rid(),
        )  # fmt: skip

    r1, r2 = race(monkeypatch, services, "insert_txn", receive(lx.lena), receive(lx.owner))
    assert (code(r1), code(r2)) == ("ok", "stale")
    assert balance(lx.hinge) == ("24", "0", "0")
    assert consistent()


@pytest.mark.parametrize(("second_kind", "second_code"), [("issue", "stale"), ("release", "stale")])
def test_an_issue_and_a_second_movement_on_the_same_reservation(lx, monkeypatch, second_kind, second_code):
    req = requirement(lx, task(lx), lx.hinge, "2")
    move(lx, "reserve", "2", req=req)
    rv = row_version(req)

    def movement(kind):
        return lambda: services.post_transaction(
            lx.lena, lx.project, kind=kind, requirement_id=str(req.pk), quantity="2", row_version=rv,
            request_id=rid(),
        )  # fmt: skip

    r1, r2 = race(monkeypatch, services, "insert_txn", movement("issue"), movement(second_kind))
    assert (code(r1), code(r2)) == ("ok", second_code)
    assert (balance(lx.hinge), held(req)) == (("2", "0", "2"), ("0", "2"))
    assert consistent()


def test_a_reservation_waits_for_a_lowered_requirement_and_is_refused(lx, monkeypatch):
    req = requirement(lx, task(lx), lx.hinge, "4")
    move(lx, "reserve", "3", req=req)
    rv = row_version(req)
    r1, r2 = race(
        monkeypatch, services, "insert_txn",
        lambda: services.update_requirement(lx.maria, req.pk, rv, quantity="2"),  # releases 1
        reserve(lx, req, "1", rv=rv),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "stale")
    r = TaskMaterialRequirement.objects.get(pk=req.pk)
    assert (r.status, held(req), balance(lx.hinge)) == ("pending_review", ("2", "0"), ("4", "2", "0"))
    assert consistent()


def test_a_reservation_waits_for_the_task_being_completed(lx, monkeypatch):
    t = task(lx)
    req = requirement(lx, t, lx.hinge, "2")
    r1, r2 = race(
        monkeypatch, task_services, "event",
        lambda: task_services.change_status(lx.wendy, t.pk, 1, "completed"),
        reserve(lx, req, "2"),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "task_completed")
    assert balance(lx.hinge) == ("4", "0", "0")
    assert consistent()


def test_a_reservation_waits_for_an_ingestion_that_flags_the_element(lx, monkeypatch):
    req = requirement(lx, task(lx), lx.hinge, "2")
    older = upload(lx.model, lx.owner, reassigned_wall_south(lx.tmp))  # duplicates Wall South
    ingest(upload(lx.model, lx.owner, demo_bytes() + b"\n").pk)  # the current version
    BimObject.objects.filter(global_id=WALL_SOUTH).update(needs_review=False)
    r1, r2 = race(monkeypatch, ingest_module, "duplicated_global_ids", lambda: ingest(older.pk), reserve(lx, req, "2"))
    assert (code(r1), code(r2)) == ("ok", "element_needs_review")
    assert balance(lx.hinge) == ("4", "0", "0")
    assert consistent()


def test_a_reservation_waits_for_the_demotion_of_its_logistics_member(lx, monkeypatch):
    req = requirement(lx, task(lx), lx.hinge, "2")
    r1, r2 = race(
        monkeypatch, members, "_member",
        lambda: members.change_role(lx.owner, lx.project, lx.lena.pk, "viewer"),
        reserve(lx, req, "2"),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "PermissionDenied")
    assert not InventoryTxn.objects.filter(kind="reserve").exists()
    assert consistent()


def test_a_correction_waits_for_a_reservation_of_the_same_stock(lx, monkeypatch):
    req = requirement(lx, task(lx), lx.hinge, "3")
    r1, r2 = race(
        monkeypatch, services, "insert_txn",
        reserve(lx, req, "3"),
        lambda: services.post_transaction(lx.lena, lx.project, kind="correction", material_id=str(lx.hinge.pk),
                                          quantity="-2", reason="Damaged", request_id=rid()),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "below_reserved")
    assert StockBalance.objects.get(pk=lx.hinge.pk).reserved == 3
    assert consistent()


# --- Excel import confirmation -----------------------------------------------------------------------------------


def import_preview(site, data):
    from logistics import importer

    return importer.create_preview(site.lena, site.project, data, "stock.xlsx")


def confirming(site, imp):
    from logistics import importer

    return lambda: importer.confirm(site.lena, imp.pk, imp.digest)


def test_two_confirmations_of_one_preview_apply_it_once(lx, monkeypatch):
    from logistics import importer

    from .test_logistics_import import valid_workbook

    imp = import_preview(lx, valid_workbook())
    r1, r2 = race(monkeypatch, importer, "_apply_materials", confirming(lx, imp), confirming(lx, imp))
    assert (code(r1), code(r2)) == ("ok", "already_applied")
    assert InventoryTxn.objects.filter(kind="opening", source_import=imp).count() == 2
    assert consistent()


def test_two_previews_of_one_file_confirmed_at_once_apply_it_once(lx, monkeypatch):
    from logistics import importer
    from logistics.models import Material

    from .test_logistics_import import valid_workbook

    data = valid_workbook()
    first, second = import_preview(lx, data), import_preview(lx, data)
    r1, r2 = race(monkeypatch, importer, "_apply_opening", confirming(lx, first), confirming(lx, second))
    assert (code(r1), code(r2)) == ("ok", "already_imported")
    assert Material.objects.filter(code="HINGE-100").count() == 1
    assert balance(Material.objects.get(code="HINGE-100")) == ("40", "0", "0")
    assert consistent()


def test_an_opening_stock_import_waits_for_a_stock_correction_and_is_refused(lx, monkeypatch):
    from .logistics_helpers import material
    from .test_logistics_import import workbook

    m = material(lx, "FRESH-1")
    imp = import_preview(lx, workbook(opening=[["FRESH-1", 10]]))
    r1, r2 = race(
        monkeypatch, services, "insert_txn",
        lambda: services.post_transaction(lx.lena, lx.project, kind="correction", material_id=str(m.pk),
                                          quantity="2", reason="Found on site", request_id=rid()),
        confirming(lx, imp),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "preview_outdated")
    assert balance(m) == ("2", "0", "0")
    assert consistent()


def test_a_stock_correction_waits_for_an_opening_stock_import(lx, monkeypatch):
    from logistics import importer

    from .logistics_helpers import material
    from .test_logistics_import import workbook

    m = material(lx, "FRESH-1")
    imp = import_preview(lx, workbook(opening=[["FRESH-1", 10]]))
    r1, r2 = race(
        monkeypatch, importer, "_apply_opening",
        confirming(lx, imp),
        lambda: services.post_transaction(lx.lena, lx.project, kind="correction", material_id=str(m.pk),
                                          quantity="-3", reason="Damaged", request_id=rid()),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "ok")
    assert balance(m) == ("7", "0", "0")
    assert list(InventoryTxn.objects.filter(material=m).order_by("id").values_list("kind", flat=True)) == [
        "opening", "correction"
    ]  # fmt: skip
    assert consistent()


def test_a_confirmation_waits_for_an_edit_of_its_material_and_is_refused(lx, monkeypatch):
    from .test_logistics_import import workbook

    imp = import_preview(lx, workbook(materials=[["HINGE-01", "Door hinge", "pcs", "Hardware"]]))
    r1, r2 = race(
        monkeypatch, services, "check_row_version",
        lambda: services.update_material(lx.lena, lx.project, lx.hinge.pk, 1, {"category": "Doors"}),
        confirming(lx, imp),
    )  # fmt: skip
    assert (code(r1), code(r2)) == ("ok", "preview_outdated")
    lx.hinge.refresh_from_db()
    assert lx.hinge.category == "Doors"

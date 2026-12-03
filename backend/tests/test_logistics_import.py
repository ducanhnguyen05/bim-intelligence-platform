"""Excel import (v0.4.0, ADR-004): untrusted-file safety, validation, preview, confirmation, template round trip."""

from __future__ import annotations

import io
import re
import zipfile
from datetime import date, timedelta

import openpyxl
import pytest
from django.core.cache import cache
from django.utils import timezone

from logistics import importer, queries
from logistics.errors import LogisticsError
from logistics.models import Delivery, DeliveryLine, InventoryTxn, Material, MaterialImport, Supplier

from .logistics_helpers import SOON, balance, client, consistent, material, move, refused
from .test_review_findings import raw_request, session_for

pytestmark = pytest.mark.django_db

MATERIALS = ["ProductCode", "MaterialName", "Unit", "Category", "Description", "Manufacturer", "ManufacturerCode"]
OPENING = ["ProductCode", "Quantity"]
DELIVERIES = ["DeliveryReference", "Supplier", "ProductCode", "OrderedQuantity", "ExpectedArrival", "UnitPrice",
              "Currency"]  # fmt: skip


@pytest.fixture(autouse=True)
def fresh_throttle_counters():
    cache.clear()
    yield
    cache.clear()


def workbook(materials=None, opening=None, deliveries=None, *, headers=None, extra=None) -> bytes:
    """An .xlsx with the given data sheets (lists of rows; None leaves a sheet out)."""
    wb = openpyxl.Workbook()
    wb.active.title = "README"
    wb.active.append(["Notes are ignored"])
    headers = headers or {}
    for title, header, rows in (("Materials", MATERIALS, materials), ("OpeningStock", OPENING, opening),
                                ("Deliveries", DELIVERIES, deliveries)):  # fmt: skip
        if rows is None:
            continue
        ws = wb.create_sheet(title)
        ws.append(headers.get(title, header))
        for row in rows:
            ws.append(row)
    if extra:
        extra(wb)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def valid_workbook() -> bytes:
    return workbook(
        materials=[["hinge-100", "Door hinge 100 mm", "pcs", "Door hardware"],
                   ["CABLE-3X2.5", "Cable 3x2.5", "m", "Electrical", "", "Draka", "D-325"]],
        opening=[["HINGE-100", 40], ["CABLE-3X2.5", 120.5]],
        deliveries=[["PO-1001", "Acme Hardware Ltd", "HINGE-100", 20, SOON, 2.4, "EUR"],
                    ["PO-1001", "acme hardware ltd", "CABLE-3X2.5", "50.25", SOON.isoformat(), None, None]],
    )  # fmt: skip


def preview(site, data, user=None, name="stock.xlsx") -> MaterialImport:
    return importer.create_preview(user or site.lena, site.project, data, name)


def confirm(site, imp, user=None, digest=None):
    return importer.confirm(user or site.lena, imp.pk, digest if digest is not None else imp.digest)


def errors_of(imp) -> list[tuple]:
    return [(e["sheet"], e["row"], e["column"]) for e in imp.errors]


# --- the happy path ------------------------------------------------------------------------------------------------


def test_a_valid_workbook_is_previewed_then_applied_exactly(lx):
    imp = preview(lx, valid_workbook())
    assert (imp.status, imp.errors) == ("preview", [])
    assert imp.summary == {"materials_new": 2, "materials_updated": 0, "materials_unchanged": 0, "opening_stock": 2,
                           "deliveries": 1, "delivery_lines": 2, "suppliers_new": 1, "errors": 0,
                           "warnings": 0}  # fmt: skip
    assert not Material.objects.filter(code="HINGE-100").exists()  # nothing changes before confirmation
    confirm(lx, imp)
    imp.refresh_from_db()
    assert (imp.status, imp.applied_by) == ("applied", lx.lena)
    hinge, cable = Material.objects.get(code="HINGE-100"), Material.objects.get(code="CABLE-3X2.5")
    assert (hinge.unit, hinge.category, cable.manufacturer, cable.manufacturer_code) == ("pcs", "Door hardware",
                                                                                          "Draka", "D-325")  # fmt: skip
    assert (balance(hinge), balance(cable)) == (("40", "0", "0"), ("120.5", "0", "0"))
    assert set(InventoryTxn.objects.filter(source_import=imp).values_list("kind", flat=True)) == {"opening"}
    d = Delivery.objects.get(reference="PO-1001")
    assert (d.supplier.name, d.source_import_id) == ("Acme Hardware Ltd", imp.pk)
    lines = {ln.material.code: ln for ln in DeliveryLine.objects.filter(delivery=d).select_related("material")}
    assert (str(lines["HINGE-100"].unit_price), lines["CABLE-3X2.5"].ordered_quantity) == ("2.40", 50.25)
    assert lines["HINGE-100"].expected_date == SOON and lines["HINGE-100"].received_quantity == 0  # never received
    assert consistent()


def test_existing_materials_are_updated_and_existing_suppliers_reused(lx):
    from logistics import services

    services.create_supplier(lx.lena, lx.project, "Acme Hardware Ltd")
    imp = preview(lx, workbook(
        materials=[["HINGE-01", "Door hinge, steel", "pcs", "", "Zinc plated"]],
        deliveries=[["PO-9", "ACME HARDWARE LTD", "HINGE-01", 5, SOON]],
    ))  # fmt: skip
    (m,) = imp.rows["materials"]
    assert (m["action"], m["changes"]) == ("update", {"name": ["Door hinge", "Door hinge, steel"],
                                                      "description": ["", "Zinc plated"]})  # fmt: skip
    assert imp.summary["suppliers_new"] == 0
    confirm(lx, imp)
    lx.hinge.refresh_from_db()
    assert (lx.hinge.name, lx.hinge.description, lx.hinge.row_version) == ("Door hinge, steel", "Zinc plated", 2)
    assert Supplier.objects.count() == 1


def test_the_template_round_trips(lx):
    data = client(lx.lena).get(f"/api/projects/{lx.project.pk}/imports/template/")
    assert data.status_code == 200 and data["Content-Type"] == importer.XLSX
    wb = openpyxl.load_workbook(io.BytesIO(data.content))
    assert wb.sheetnames == ["README", "Materials", "OpeningStock", "Deliveries"]
    assert [c.value for c in wb["Deliveries"][1]] == DELIVERIES
    assert wb["Materials"]["A1"].font.b and not wb["Materials"]["D1"].font.b  # required columns are bold
    wb["Materials"].append(["SOCKET-2", "Double socket", "pcs"])
    wb["OpeningStock"].append(["SOCKET-2", 12])
    wb["Deliveries"].append(["PO-77", "Electro Oy", "SOCKET-2", 30, SOON])
    out = io.BytesIO()
    wb.save(out)
    imp = preview(lx, out.getvalue())
    assert (imp.status, imp.errors, imp.warnings) == ("preview", [], [])
    confirm(lx, imp)
    assert balance(Material.objects.get(code="SOCKET-2")) == ("12", "0", "0")


# --- validation ----------------------------------------------------------------------------------------------------


def test_every_row_error_is_reported_with_its_sheet_row_and_column(lx):
    material(lx, "OLD-1")
    from logistics import services

    services.update_material(lx.lena, lx.project, Material.objects.get(code="OLD-1").pk, 1, {"archived": True})
    imp = preview(lx, workbook(
        materials=[
            ["BAD CODE", "x", "pcs"],  # 2
            ["NEW-1", "", "pcs"],  # 3: name missing
            ["NEW-2", "x", "gallons"],  # 4: unit
            ["NEW-3", "x", "pcs"],
            ["new-3", "x", "pcs"],  # 6: duplicate
            ["HINGE-01", "Hinge", "kg"],  # 7: unit cannot change
            ["OLD-1", "x", "pcs"],  # 8: archived
        ],
        opening=[
            ["HINGE-01", 5],  # 2: has history
            ["NEW-3", 2.5],  # 3: fractional pieces
            ["NOPE-1", 1],  # 4: unknown
            ["NEW-3", 1],  # 5: duplicate
            ["CABLE-3X1.5", "0.0001"],  # 6: too many decimals
            [None, 3],  # 7: code missing
        ],
        deliveries=[
            ["PO-1", "Acme", "NEW-3", 1, date.today() + timedelta(days=900)],  # 2: date too far
            ["PO-1", "Other", "NEW-3", 1, SOON],  # 3: supplier differs + duplicate line
            ["PO-2", "Acme", "NEW-3", 1, SOON, -1, "USD"],  # 4: price, currency
            ["PO-3", "Acme", "NEW-3", 1, "tomorrow"],  # 5: date
        ],
    ))  # fmt: skip
    assert imp.status == "rejected"
    assert set(errors_of(imp)) >= {
        ("Materials", 2, "ProductCode"), ("Materials", 3, "MaterialName"), ("Materials", 4, "Unit"),
        ("Materials", 6, "ProductCode"), ("Materials", 7, "Unit"), ("Materials", 8, "ProductCode"),
        ("OpeningStock", 2, "ProductCode"), ("OpeningStock", 3, "Quantity"), ("OpeningStock", 4, "ProductCode"),
        ("OpeningStock", 5, "ProductCode"), ("OpeningStock", 6, "Quantity"), ("OpeningStock", 7, "ProductCode"),
        ("Deliveries", 2, "ExpectedArrival"), ("Deliveries", 3, "Supplier"), ("Deliveries", 3, "ProductCode"),
        ("Deliveries", 4, "UnitPrice"), ("Deliveries", 4, "Currency"), ("Deliveries", 5, "ExpectedArrival"),
    }  # fmt: skip
    messages = {(e["sheet"], e["row"]): e["message"] for e in imp.errors}
    assert "stock history" in messages[("OpeningStock", 2)]
    assert messages[("Materials", 3)] == "this field is required."
    assert refused(confirm, lx, imp) == "not_confirmable"  # any error blocks the whole file
    assert not Material.objects.filter(code="NEW-3").exists()


def test_headers_are_matched_loosely_and_missing_or_unknown_columns_are_reported(lx):
    imp = preview(lx, workbook(
        materials=[["X-1", "x"]],
        headers={"Materials": ["product code", "material_name", "Colour"]},
    ))  # fmt: skip
    assert ("Materials", 1, "Unit") in errors_of(imp)
    assert [(w["column"], w["message"]) for w in imp.warnings] == [("Colour", "Unknown column, ignored.")]


def test_past_delivery_dates_are_accepted_with_a_warning(lx):
    imp = preview(lx, workbook(deliveries=[["PO-5", "Acme", "HINGE-01", 1, date.today() - timedelta(days=3)]]))
    assert (imp.status, [w["column"] for w in imp.warnings]) == ("preview", ["ExpectedArrival"])


def test_row_limits_per_sheet_and_in_total(lx, settings, monkeypatch):
    settings.IMPORT_MAX_ROWS = 3
    imp = preview(lx, workbook(materials=[[f"M-{i}", "x", "pcs"] for i in range(4)]))
    assert any("At most 3 data rows per sheet" in e["message"] for e in imp.errors)
    monkeypatch.setattr(importer, "MAX_ROWS_TOTAL", 4)
    imp = preview(lx, workbook(materials=[[f"M-{i}", "x", "pcs"] for i in range(3)],
                               opening=[[f"M-{i}", 1] for i in range(2)]))  # fmt: skip
    assert any("At most 4 data rows in all sheets" in e["message"] for e in imp.errors)


def test_the_error_list_is_bounded(lx, monkeypatch):
    monkeypatch.setattr(importer, "MAX_ERRORS", 5)
    imp = preview(lx, workbook(materials=[[f"BAD {i}", "", "x"] for i in range(10)]))
    assert (len(imp.errors), imp.summary["errors"]) == (5, 30)


# --- untrusted files ------------------------------------------------------------------------------------------------


def zip_of(entries: dict[str, bytes], *, encrypted=()) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if name in encrypted:
                info.flag_bits |= 0x1
            zf.writestr(info, data)
    return out.getvalue()


def with_entries(data: bytes, replace: dict[str, bytes] | None = None, add: dict[str, bytes] | None = None) -> bytes:
    src = zipfile.ZipFile(io.BytesIO(data))
    entries = {i.filename: src.read(i) for i in src.infolist()}
    entries.update(replace or {})
    entries.update(add or {})
    return zip_of(entries)


def sheet_name_of(data: bytes, title: str) -> str:
    wb = openpyxl.load_workbook(io.BytesIO(data))
    return f"xl/worksheets/sheet{wb.sheetnames.index(title) + 1}.xml"


BILLION_LAUGHS = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
<!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">]>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1">
<c r="A1" t="inlineStr"><is><t>&lol3;</t></is></c></row></sheetData></worksheet>"""


def hostile_files() -> list:
    base = workbook(materials=[["A-1", "x", "pcs"]])
    sheet = sheet_name_of(base, "Materials")
    return [
        ("not a zip", b"PK\x03\x04 but not really a workbook" * 10, "invalid_workbook"),
        ("plain text", b"ProductCode,MaterialName\nA,b\n", "invalid_workbook"),
        ("zip without a workbook", zip_of({"hello.txt": b"hi"}), "invalid_workbook"),
        ("macro", with_entries(base, add={"xl/vbaProject.bin": b"\x00" * 100}), "invalid_workbook"),
        ("macro content type", with_entries(base, replace={"[Content_Types].xml": zipfile.ZipFile(
            io.BytesIO(base)).read("[Content_Types].xml").replace(b"sheet.main+xml", b"sheet.macroEnabled.main+xml")}),
         "invalid_workbook"),
        ("external link", with_entries(base, add={"xl/externalLinks/externalLink1.xml": b"<externalLink/>"}),
         "invalid_workbook"),
        ("zip bomb", with_entries(base, add={"xl/media/zeros.bin": b"\x00" * (10 * 1024 * 1024)}),
         "invalid_workbook"),
        ("too many parts", with_entries(base, add={f"xl/media/p{i}.txt": b"x" for i in range(100)}),
         "invalid_workbook"),
        ("encrypted entry", zip_of({"[Content_Types].xml": b"x", "xl/workbook.xml": b"x"},
                                   encrypted={"xl/workbook.xml"}), "invalid_workbook"),
        ("entity expansion", with_entries(base, replace={sheet: BILLION_LAUGHS}), "invalid_workbook"),
        ("broken xml", with_entries(base, replace={sheet: b"<worksheet><sheetData><row"}), "invalid_workbook"),
        ("no data sheet", workbook(), "invalid_workbook"),
        ("oversized", b"\x00" * (importer.MAX_BYTES + 1), "too_large"),
    ]  # fmt: skip


@pytest.mark.parametrize("case", range(13))
def test_hostile_or_malformed_files_are_refused_with_a_controlled_error(lx, case):
    name, data, code = hostile_files()[case]
    with pytest.raises(LogisticsError) as e:
        preview(lx, data)
    assert (e.value.code, e.value.status in (400, 413)) == (code, True), name
    assert "Traceback" not in e.value.detail and "Error" not in e.value.detail
    assert not MaterialImport.objects.exists()


def test_formulas_are_refused(lx):
    def add_formula(wb):
        wb["OpeningStock"]["B2"] = "=2*20"

    imp = preview(lx, workbook(opening=[["HINGE-01", 1]], extra=add_formula))
    assert ("OpeningStock", 2, None) in errors_of(imp) and imp.status == "rejected"


def test_rows_beyond_a_stale_sheet_dimension_are_read(lx):
    """A sheet's <dimension> is a hint written by whatever saved the file; a stale one must not hide rows."""
    base = workbook(materials=[["DIM-1", "Bracket", "pcs"], ["DIM-2", "Plate", "pcs"]])
    sheet = sheet_name_of(base, "Materials")
    xml = zipfile.ZipFile(io.BytesIO(base)).read(sheet)
    stale = re.sub(rb'<dimension ref="A1:([A-Z]+)3"', rb'<dimension ref="A1:\g<1>1"', xml)
    assert stale != xml
    imp = preview(lx, with_entries(base, replace={sheet: stale}))
    assert imp.summary["materials_new"] == 2, imp.errors


def test_openpyxl_parses_with_defusedxml():
    assert openpyxl.DEFUSEDXML is True


# --- confirmation ----------------------------------------------------------------------------------------------------


def test_confirmation_applies_the_stored_preview_only(lx):
    imp = preview(lx, valid_workbook())
    assert refused(confirm, lx, imp, digest="0" * 64) == "preview_changed"
    assert refused(confirm, lx, imp, digest="") == "preview_changed"
    r = client(lx.lena).post(f"/api/imports/{imp.pk}/confirm/", {"digest": imp.digest, "rows": {"opening": [
        {"row": 2, "code": "HINGE-100", "quantity": "999999"}]}}, content_type="application/json")  # fmt: skip
    assert r.status_code == 200 and r.json()["status"] == "applied"
    assert balance(Material.objects.get(code="HINGE-100")) == ("40", "0", "0")  # client rows are ignored
    assert refused(confirm, lx, imp) == "already_applied"
    assert InventoryTxn.objects.filter(kind="opening", source_import=imp).count() == 2


def test_the_same_file_is_applied_only_once(lx):
    data = valid_workbook()
    first, second = preview(lx, data), preview(lx, data)  # two previews of one file
    confirm(lx, first)
    with pytest.raises(LogisticsError) as e:
        preview(lx, data)
    assert (e.value.code, e.value.extra) == ("already_imported", {"import_id": str(first.pk)})
    assert refused(confirm, lx, second) in ("preview_outdated", "already_imported")
    assert Material.objects.filter(code="HINGE-100").count() == 1
    assert consistent()


@pytest.mark.parametrize("change", ["material_created", "material_edited", "stock_recorded", "reference_taken",
                                    "material_archived", "supplier_created"])  # fmt: skip
def test_a_preview_is_refused_when_the_data_changed_meanwhile(lx, change):
    from logistics import services

    imp = preview(lx, workbook(
        materials=[["HINGE-01", "Door hinge", "pcs", "Hardware"], ["NEW-9", "New", "pcs"]],
        deliveries=[["PO-1", "Acme", "HINGE-01", 4, SOON]],
    ))  # fmt: skip
    assert imp.status == "preview", imp.errors
    if change == "material_created":
        material(lx, "NEW-9")
    elif change == "material_edited":
        services.update_material(lx.lena, lx.project, lx.hinge.pk, 1, {"name": "Renamed"})
    elif change == "stock_recorded":
        move(lx, "correction", "1", m=lx.hinge, reason="Count")  # does not affect this file: no opening rows
    elif change == "reference_taken":
        s = services.create_supplier(lx.lena, lx.project, "Other")
        services.create_delivery(lx.lena, lx.project, supplier_id=str(s.pk), reference="PO-1",
                                 lines=[{"material_id": str(lx.cable.pk), "ordered_quantity": 1,
                                         "expected_date": SOON.isoformat()}])  # fmt: skip
    elif change == "material_archived":
        services.update_material(lx.lena, lx.project, lx.hinge.pk, 1, {"archived": True})
    elif change == "supplier_created":
        services.create_supplier(lx.lena, lx.project, "ACME")
    if change == "stock_recorded":
        confirm(lx, imp)  # unrelated stock changes do not outdate the preview
        return
    with pytest.raises(LogisticsError) as e:
        confirm(lx, imp)
    assert e.value.code == "preview_outdated"
    imp.refresh_from_db()
    assert imp.status == "preview" and not Delivery.objects.filter(source_import=imp).exists()


def test_opening_stock_is_refused_once_the_material_has_history(lx):
    m = material(lx, "FRESH-1")
    imp = preview(lx, workbook(opening=[["FRESH-1", 10]]))
    move(lx, "correction", "2", m=m, reason="Found on site")
    with pytest.raises(LogisticsError) as e:
        confirm(lx, imp)
    assert e.value.code == "preview_outdated" and "stock history" in e.value.extra["errors"][0]["message"]
    assert balance(m) == ("2", "0", "0")


def test_an_expired_preview_cannot_be_applied(lx):
    imp = preview(lx, valid_workbook())
    MaterialImport.objects.filter(pk=imp.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
    assert queries.import_detail(lx.lena, imp.pk)["status"] == "expired"
    assert refused(confirm, lx, imp) == "preview_expired"
    imp.refresh_from_db()
    assert imp.status == "expired" and not Material.objects.filter(code="HINGE-100").exists()


def test_a_failure_while_applying_rolls_everything_back(lx, monkeypatch):
    imp = preview(lx, valid_workbook())

    def fail(*args, **kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(importer, "_apply_opening", fail)  # after materials, suppliers and deliveries
    with pytest.raises(RuntimeError):
        confirm(lx, imp)
    imp.refresh_from_db()
    assert imp.status == "preview"
    assert not Material.objects.filter(code__in=["HINGE-100", "CABLE-3X2.5"]).exists()
    assert not Supplier.objects.exists() and not Delivery.objects.exists()
    monkeypatch.undo()
    confirm(lx, imp)  # still applicable afterwards
    assert consistent()


def test_applied_imports_are_final_in_the_database(lx):
    from django.db import IntegrityError, connection, transaction

    imp = preview(lx, valid_workbook())
    confirm(lx, imp)
    for statement in ("UPDATE material_import SET status = 'preview', applied_at = NULL WHERE id = %s",
                      "UPDATE material_import SET rows = '{}' WHERE id = %s"):  # fmt: skip
        with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as c:
            c.execute(statement, [imp.pk])


# --- HTTP -----------------------------------------------------------------------------------------------------------


def upload(site, data, user=None, content_type=importer.XLSX, name="stock%20list.xlsx"):
    return client(user or site.lena).generic(
        "POST", f"/api/projects/{site.project.pk}/imports/", data, content_type=content_type,
        HTTP_X_FILE_NAME=name,
    )  # fmt: skip


def test_the_import_workflow_over_http(lx):
    r = upload(lx, valid_workbook())
    assert r.status_code == 201, r.json()
    body = r.json()
    assert (body["file_name"], body["status"], body["summary"]["materials_new"]) == ("stock list.xlsx", "preview", 2)
    assert body["rows"]["deliveries"][0]["supplier"] == "Acme Hardware Ltd"
    c = client(lx.lena)
    done = c.post(f"/api/imports/{body['id']}/confirm/", {"digest": body["digest"]}, content_type="application/json")
    assert (done.status_code, done.json()["status"], done.json()["applied_by"]) == (200, "applied", "lena")
    history = c.get(f"/api/projects/{lx.project.pk}/imports/").json()
    assert [(i["file_name"], i["status"]) for i in history["results"]] == [("stock list.xlsx", "applied")]
    again = upload(lx, valid_workbook())
    assert (again.status_code, again.json()["code"]) == (409, "already_imported")
    bad = upload(lx, b"not a workbook")
    assert (bad.status_code, bad.json()["code"]) == (400, "invalid_workbook")
    assert upload(lx, valid_workbook(), content_type="application/json").status_code == 415


@pytest.mark.parametrize(("who", "status"), [("maria", 403), ("wendy", 403), ("carol", 403), ("stranger", 404),
                                             ("anonymous", 401)])  # fmt: skip
def test_unauthorized_imports_are_refused_before_the_body_is_read(lx, bob, who, status):
    user = {"maria": lx.maria, "wendy": lx.wendy, "carol": lx.carol, "stranger": bob, "anonymous": None}[who]
    cookies = session_for(user)
    body = valid_workbook()
    response, consumed = raw_request(f"/api/projects/{lx.project.pk}/imports/", body, importer.XLSX, cookies,
                                     {"X-CSRFToken": cookies["csrftoken"]})  # fmt: skip
    assert (response.status_code, consumed) == (status, 0)
    assert not MaterialImport.objects.exists()


@pytest.mark.parametrize(("content_type", "length", "status"), [("text/csv", "auto", 415), (importer.XLSX, None, 411),
                                                                (importer.XLSX, 2_000_000, 413)])  # fmt: skip
def test_refused_uploads_read_nothing(lx, content_type, length, status):
    cookies = session_for(lx.lena)
    response, consumed = raw_request(f"/api/projects/{lx.project.pk}/imports/", valid_workbook(), content_type,
                                     cookies, {"X-CSRFToken": cookies["csrftoken"]}, length)  # fmt: skip
    assert (response.status_code, consumed) == (status, 0)


def test_import_data_is_never_shown_to_managers_or_workers(lx):
    imp = preview(lx, valid_workbook())
    for user in (lx.maria, lx.wendy):
        c = client(user)
        for url in (f"/api/imports/{imp.pk}/", f"/api/projects/{lx.project.pk}/imports/",
                    f"/api/projects/{lx.project.pk}/imports/template/"):  # fmt: skip
            r = c.get(url)
            assert r.status_code == 403 and "Acme" not in r.content.decode(), url
        r = c.post(f"/api/imports/{imp.pk}/confirm/", {"digest": imp.digest}, content_type="application/json")
        assert r.status_code == 403

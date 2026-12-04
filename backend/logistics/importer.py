"""Excel import of materials, opening stock and planned deliveries (v0.4.0, ADR-004).

Workflow: upload -> preview -> confirm.

1. The workbook (at most 1 MiB) is checked as a ZIP container before any XML is parsed: entry count, total
   uncompressed size, compression ratio, encryption, macros and external links.
2. openpyxl reads it in read-only mode with defusedxml (entity-expansion safe). No formula is evaluated: a formula
   cell in a data sheet is an error. Reading stops at the row and column limits.
3. Every row is validated, first on its own, then against the project's current data. The normalized rows, with
   the plan derived from them (which materials are created or updated, which suppliers are new), are stored as a
   preview with a digest. The workbook itself is not stored.
4. Confirmation names the preview and the digest the client was shown. The client never sends rows. Under locks,
   the stored rows are validated again and the plan derived again; if anything differs from the preview (a code
   created meanwhile, stock recorded meanwhile, a field edited meanwhile), nothing is applied and the answer is
   409 preview_outdated. Otherwise every row is applied in one transaction, or none is.

Receipts are never imported: physical receipt is always an explicit action in the app. Opening stock is accepted
only for materials without any stock history, so importing a file twice can never double stock; the same file
(by SHA-256) is applied at most once per project.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import zipfile
from datetime import date, datetime, timedelta
from functools import partial

import openpyxl
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models.functions import Lower
from django.http import Http404
from django.utils import timezone

from projects import access, locks, provenance
from projects.models import Project

from . import quantities, services
from .errors import LogisticsError
from .models import CODE_PATTERN, Delivery, DeliveryLine, InventoryTxn, Material, MaterialImport, Supplier, Unit

log = logging.getLogger(__name__)

MAX_BYTES = 1024 * 1024  # the API's request body limit (config.middleware) and nginx's default
MAX_ZIP_ENTRIES = 100
MAX_UNCOMPRESSED = 16 * 1024 * 1024
MAX_RATIO = 100  # per entry, for entries above RATIO_FLOOR (tiny XML parts compress well and are harmless)
RATIO_FLOOR = 64 * 1024
MAX_COLUMNS = 30
MAX_ROWS_TOTAL = 5000
MAX_SCANNED_ROWS = 20000  # rows looked at per sheet, empty ones included
MAX_ERRORS = 500
PREVIEW_TTL = timedelta(hours=24)
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

Status = MaterialImport.Status


def max_rows_per_sheet() -> int:
    return settings.IMPORT_MAX_ROWS


# Sheet -> column key (headers are matched case-insensitively, ignoring spaces and underscores) -> (field, required)
SHEETS = {
    "materials": (
        "Materials",
        {
            "productcode": ("code", True),
            "materialname": ("name", True),
            "unit": ("unit", True),
            "category": ("category", False),
            "description": ("description", False),
            "manufacturer": ("manufacturer", False),
            "manufacturercode": ("manufacturer_code", False),
        },
    ),
    "openingstock": ("OpeningStock", {"productcode": ("code", True), "quantity": ("quantity", True)}),
    "deliveries": (
        "Deliveries",
        {
            "deliveryreference": ("reference", True),
            "supplier": ("supplier", True),
            "productcode": ("code", True),
            "orderedquantity": ("ordered", True),
            "expectedarrival": ("expected_date", True),
            "unitprice": ("unit_price", False),
            "currency": ("currency", False),
        },
    ),
}
HEADERS = {  # field -> header as written in the template
    "code": "ProductCode",
    "name": "MaterialName",
    "unit": "Unit",
    "category": "Category",
    "description": "Description",
    "manufacturer": "Manufacturer",
    "manufacturer_code": "ManufacturerCode",
    "quantity": "Quantity",
    "reference": "DeliveryReference",
    "supplier": "Supplier",
    "ordered": "OrderedQuantity",
    "expected_date": "ExpectedArrival",
    "unit_price": "UnitPrice",
    "currency": "Currency",
}
TEXT_LIMITS = {**services.MATERIAL_TEXT, "code": 64, "reference": 64, "supplier": 200, "currency": 3}


def key(name) -> str:
    return re.sub(r"[\s_]+", "", str(name or "")).lower()


def invalid(detail: str) -> LogisticsError:
    return LogisticsError(400, "invalid_workbook", detail)


class Report:
    """Errors and warnings with their location: {sheet, row, column, message}."""

    def __init__(self):
        self.errors: list[dict] = []
        self.warnings: list[dict] = []
        self.error_count = 0

    def error(self, sheet, row, column, message):
        self.error_count += 1
        if len(self.errors) < MAX_ERRORS:
            self.errors.append({"sheet": sheet, "row": row, "column": column, "message": message})

    def warn(self, sheet, row, column, message):
        if len(self.warnings) < MAX_ERRORS:
            self.warnings.append({"sheet": sheet, "row": row, "column": column, "message": message})


# --- 1. the container ----------------------------------------------------------------------------------------------


def check_container(data: bytes) -> None:
    """Refuse anything that is not a plain .xlsx of bounded size, before any XML is parsed."""
    if len(data) > MAX_BYTES:
        raise LogisticsError(413, "too_large", "The workbook is larger than 1 MB.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        infos = zf.infolist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError, EOFError) as exc:
        raise invalid("This is not an Excel workbook (.xlsx).") from exc
    if len(infos) > MAX_ZIP_ENTRIES:
        raise invalid(f"The workbook has more than {MAX_ZIP_ENTRIES} parts.")
    total = 0
    names = set()
    for info in infos:
        name = info.filename.lower()
        names.add(name)
        if info.flag_bits & 0x1:
            raise invalid("Encrypted workbooks are not accepted.")
        if "vbaproject" in name or name.endswith(".xlsm"):
            raise invalid("Workbooks with macros are not accepted.")
        if name.startswith("xl/externallinks/"):
            raise invalid("Workbooks with external links are not accepted.")
        total += info.file_size
        if info.file_size > RATIO_FLOOR and info.file_size > MAX_RATIO * max(info.compress_size, 1):
            raise invalid("The workbook is compressed suspiciously well; it is not accepted.")
    if total > MAX_UNCOMPRESSED:
        raise invalid("The workbook is too large once uncompressed.")
    if "[content_types].xml" not in names or "xl/workbook.xml" not in names:
        raise invalid("This is not an Excel workbook (.xlsx).")
    content_types = zf.read(next(i for i in infos if i.filename.lower() == "[content_types].xml"))
    if b"macroEnabled" in content_types or b"vbaProject" in content_types:
        raise invalid("Workbooks with macros are not accepted.")


# --- 2. reading --------------------------------------------------------------------------------------------------


def read_workbook(data: bytes, report: Report) -> dict[str, list[tuple[int, dict]]]:
    """{sheet key: [(row number, {field: raw value})]} for the data sheets present."""
    check_container(data)
    if not openpyxl.DEFUSEDXML:  # openpyxl uses defusedxml when it is installed; never parse without it
        raise LogisticsError(503, "import_unavailable", "Excel import is not available on this server.")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False,
                                    keep_vba=False)  # fmt: skip
    except Exception as exc:  # noqa: BLE001 - any parser failure is a malformed workbook
        log.info("workbook rejected by the parser: %s", type(exc).__name__)
        raise invalid("The workbook could not be read. Save it again as .xlsx from Excel.") from exc
    sheets: dict[str, list] = {}
    try:
        for ws in wb.worksheets:
            k = key(ws.title)
            if k not in SHEETS:
                continue
            if k in sheets:
                report.error(ws.title, None, None, "This sheet appears twice.")
                continue
            # The <dimension> a sheet declares is a hint from whatever saved it; a stale one would hide rows.
            # Read to the end instead (MAX_SCANNED_ROWS still bounds the work).
            ws.reset_dimensions()
            sheets[k] = read_sheet(ws, k, report)
    except LogisticsError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.info("workbook rejected while reading: %s", type(exc).__name__)
        raise invalid("The workbook could not be read. Save it again as .xlsx from Excel.") from exc
    finally:
        wb.close()
    if not sheets:
        raise invalid("No Materials, OpeningStock or Deliveries sheet was found. Start from the template.")
    total = sum(len(rows) for rows in sheets.values())
    if total > MAX_ROWS_TOTAL:
        report.error(None, None, None, f"At most {MAX_ROWS_TOTAL} data rows in all sheets together ({total}).")
    return sheets


def read_sheet(ws, k: str, report: Report) -> list[tuple[int, dict]]:
    title, columns = SHEETS[k]
    limit = max_rows_per_sheet()
    header: dict[int, str] | None = None
    rows = []
    scanned = 0
    for cells in ws.iter_rows(max_col=MAX_COLUMNS):
        scanned += 1
        if scanned > MAX_SCANNED_ROWS:
            report.error(title, None, None, f"The sheet has more than {MAX_SCANNED_ROWS} rows, empty ones included.")
            break
        number = next((c.row for c in cells if getattr(c, "row", None)), None)
        values = []
        for c in cells:
            if getattr(c, "data_type", None) == "f":
                report.error(title, c.row, None, "Formulas are not accepted: enter values only.")
                values.append(None)
            else:
                values.append(c.value)
        if number is None or all(v is None or (isinstance(v, str) and not v.strip()) for v in values):
            continue
        if header is None:
            header = {}
            seen = set()
            for i, v in enumerate(values):
                if v is None:
                    continue
                col = key(v)
                if col in columns and col not in seen:
                    header[i] = columns[col][0]
                    seen.add(col)
                elif col in columns:
                    report.error(title, number, str(v), "This column appears twice.")
                else:
                    report.warn(title, number, str(v), "Unknown column, ignored.")
            for col, (field, required) in columns.items():
                if required and col not in seen:
                    report.error(title, number, HEADERS[field], "Required column is missing.")
            continue
        if len(rows) >= limit:
            report.error(title, number, None, f"At most {limit} data rows per sheet.")
            break
        rows.append((number, {field: values[i] for i, field in header.items() if i < len(values)}))
    return rows


# --- 3. validation -------------------------------------------------------------------------------------------------


def _text(value, field, required=False) -> str:
    if isinstance(value, (bool, datetime, date)):
        raise LogisticsError(400, "invalid_text", "Must be text.")
    if isinstance(value, int):
        value = str(value)
    elif isinstance(value, float):
        value = str(int(value)) if value.is_integer() else repr(value)
    return services.clean_text(value, HEADERS[field], TEXT_LIMITS[field], required=required)


def _date(value, field) -> date:
    if isinstance(value, datetime):
        value = value.date()
    elif isinstance(value, str):
        value = value.strip()
    return services.parse_date(value, HEADERS[field])


def _cell(report: Report, sheet: str, row: int, field: str, fn, *args):
    """fn(*args), or None after recording the error at this cell."""
    try:
        return fn(*args)
    except LogisticsError as e:
        message = re.sub(r"^[\w\[\].]+: ", "", e.detail)  # the column is reported separately
        report.error(sheet, row, HEADERS[field], message)
        return None


def parse_rows(sheets: dict, report: Report) -> dict:
    """Each row on its own: formats, required values, limits, duplicates inside the file."""
    out = {"materials": [], "opening": [], "deliveries": []}
    title = "Materials"
    seen = {}
    for row, raw in sheets.get("materials", []):
        code = _cell(report, title, row, "code", _code, raw.get("code"))
        name = _cell(report, title, row, "name", _text, raw.get("name"), "name", True)
        unit = _cell(report, title, row, "unit", _unit, raw.get("unit"))
        item = {"row": row, "code": code, "name": name, "unit": unit}
        for field in ("category", "description", "manufacturer", "manufacturer_code"):
            if raw.get(field) not in (None, ""):  # an empty optional cell keeps the current value
                item[field] = _cell(report, title, row, field, _text, raw.get(field), field)
        if code in seen:
            report.error(title, row, "ProductCode", f"{code} is already on row {seen[code]}.")
        elif code:
            seen[code] = row
        out["materials"].append(item)

    title = "OpeningStock"
    seen = {}
    for row, raw in sheets.get("openingstock", []):
        code = _cell(report, title, row, "code", _code, raw.get("code"))
        q = _cell(report, title, row, "quantity", partial(quantities.quantity, raw.get("quantity"), field="Quantity"))
        if code in seen:
            report.error(title, row, "ProductCode", f"{code} is already on row {seen[code]}.")
        elif code:
            seen[code] = row
        out["opening"].append({"row": row, "code": code, "quantity": quantities.text(q)})

    title = "Deliveries"
    by_ref: dict[str, dict] = {}
    for row, raw in sheets.get("deliveries", []):
        ref = _cell(report, title, row, "reference", _text, raw.get("reference"), "reference", True)
        supplier = _cell(report, title, row, "supplier", _text, raw.get("supplier"), "supplier", True)
        code = _cell(report, title, row, "code", _code, raw.get("code"))
        ordered = _cell(
            report, title, row, "ordered", partial(quantities.quantity, raw.get("ordered"), field="OrderedQuantity")
        )
        when = _cell(report, title, row, "expected_date", _date, raw.get("expected_date"), "expected_date")
        price = _cell(
            report, title, row, "unit_price", partial(quantities.price, raw.get("unit_price"), field="UnitPrice")
        )
        currency = _cell(report, title, row, "currency", _text, raw.get("currency"), "currency")
        if currency and currency.upper() != settings.LOGISTICS_CURRENCY:
            report.error(title, row, "Currency", f"Only {settings.LOGISTICS_CURRENCY} is supported.")
        if when and when < timezone.localdate():
            report.warn(title, row, "ExpectedArrival", "The date has passed: the line will show as overdue.")
        if not ref:
            continue
        group = by_ref.setdefault(ref, {"reference": ref, "supplier": supplier, "lines": []})
        if supplier and group["supplier"] and supplier.lower() != group["supplier"].lower():
            report.error(title, row, "Supplier", f"Delivery {ref} already has supplier {group['supplier']}.")
        if code and any(line["code"] == code for line in group["lines"]):
            report.error(title, row, "ProductCode", f"{code} is already on delivery {ref}.")
        if len(group["lines"]) >= services.MAX_LINES:
            report.error(title, row, None, f"At most {services.MAX_LINES} lines per delivery.")
        group["lines"].append({"row": row, "code": code, "ordered": quantities.text(ordered),
                               "expected_date": when.isoformat() if when else None,
                               "unit_price": quantities.money(price)})  # fmt: skip
    out["deliveries"] = list(by_ref.values())
    return out


def _text_or_none(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else value


def _code(value) -> str:
    value = _text_or_none(value)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise LogisticsError(400, "required", "Required.")
    return services.normalize_code(value)


def _unit(value) -> str:
    unit = value.strip().lower() if isinstance(value, str) else value
    if unit not in Unit.values:
        raise LogisticsError(400, "invalid_unit", f"One of {', '.join(Unit.values)}.")
    return unit


def plan(project: Project, rows: dict, report: Report) -> dict:
    """Validate the rows against the project's current data and decide what applying them does. Deterministic:
    the same rows on the same data give the same plan (compared at confirmation)."""
    codes = {r["code"] for r in rows["materials"] + rows["opening"] if r["code"]}
    codes |= {line["code"] for d in rows["deliveries"] for line in d["lines"] if line["code"]}
    existing = {m.code: m for m in Material.objects.filter(project=project, code__in=codes)}
    with_history = set(
        InventoryTxn.objects.filter(material__in=existing.values()).values_list("material__code", flat=True)
    )
    in_file = {r["code"]: r for r in rows["materials"] if r["code"]}

    def unit_of(code):
        if code in existing:
            return existing[code].unit
        return in_file[code]["unit"] if code in in_file else None

    def usable(sheet, row, code) -> bool:
        if not code:
            return False
        if code in existing and existing[code].archived_at is not None:
            report.error(sheet, row, "ProductCode", f"{code} is archived; restore it in the app first.")
            return False
        if code not in existing and code not in in_file:
            report.error(sheet, row, "ProductCode", f"{code} is not in the catalog or the Materials sheet.")
            return False
        return True

    def whole(sheet, row, column, code, value):
        if value and unit_of(code) == Unit.PCS and "." in value:
            report.error(sheet, row, column, "Pieces are counted in whole numbers.")

    materials = []
    for r in rows["materials"]:
        item = {k: v for k, v in r.items() if k != "row"}
        m = existing.get(r["code"])
        if m is None:
            item["action"] = "create"
        elif m.archived_at is not None:
            report.error("Materials", r["row"], "ProductCode", f"{m.code} is archived; restore it in the app first.")
            item["action"] = "none"
        else:
            if r["unit"] and r["unit"] != m.unit:
                report.error("Materials", r["row"], "Unit", f"{m.code} is counted in {m.unit}; the unit cannot change.")
            changes = {f: [getattr(m, f), r[f]] for f in tuple(services.MATERIAL_TEXT) if f in r
                       and r[f] is not None and r[f] != getattr(m, f)}  # fmt: skip
            item["action"] = "update" if changes else "none"
            item["changes"] = changes
            item["row_version"] = m.row_version
        materials.append({"row": r["row"], **item})

    opening = []
    for r in rows["opening"]:
        if usable("OpeningStock", r["row"], r["code"]):
            if r["code"] in with_history:
                report.error("OpeningStock", r["row"], "ProductCode", f"{r['code']} already has stock history: "
                             "record a stock correction in the app instead.")  # fmt: skip
            whole("OpeningStock", r["row"], "Quantity", r["code"], r["quantity"])
        opening.append(r)

    references = [d["reference"] for d in rows["deliveries"]]
    taken = set(Delivery.objects.filter(project=project, reference__in=references).values_list("reference", flat=True))
    names = {d["supplier"].lower() for d in rows["deliveries"] if d["supplier"]}
    known = {n.lower(): n for n in Supplier.objects.annotate(lname=Lower("name"))
             .filter(project=project, lname__in=names).values_list("name", flat=True)}  # fmt: skip
    deliveries = []
    for d in rows["deliveries"]:
        if d["reference"] in taken:
            first = d["lines"][0]["row"] if d["lines"] else None
            report.error("Deliveries", first, "DeliveryReference", f"Delivery {d['reference']} already exists.")
        for line in d["lines"]:
            if usable("Deliveries", line["row"], line["code"]):
                whole("Deliveries", line["row"], "OrderedQuantity", line["code"], line["ordered"])
        supplier = d["supplier"] or ""
        deliveries.append({**d, "supplier": known.get(supplier.lower(), supplier),
                           "new_supplier": supplier.lower() not in known})  # fmt: skip
    return {"materials": materials, "opening": opening, "deliveries": deliveries}


def summary_of(p: dict, report: Report) -> dict:
    return {
        "materials_new": sum(1 for m in p["materials"] if m["action"] == "create"),
        "materials_updated": sum(1 for m in p["materials"] if m["action"] == "update"),
        "materials_unchanged": sum(1 for m in p["materials"] if m["action"] == "none"),
        "opening_stock": len(p["opening"]),
        "deliveries": len(p["deliveries"]),
        "delivery_lines": sum(len(d["lines"]) for d in p["deliveries"]),
        "suppliers_new": len({d["supplier"].lower() for d in p["deliveries"] if d["new_supplier"] and d["supplier"]}),
        "errors": report.error_count,
        "warnings": len(report.warnings),
    }


def digest_of(rows: dict) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# --- 4. preview and confirmation --------------------------------------------------------------------------------


def create_preview(user, project: Project, data: bytes, file_name: str) -> MaterialImport:
    """Validate an uploaded workbook and store the preview (or the rejected result with its errors)."""
    access.require(user, project, "imports.manage")
    sha = hashlib.sha256(data).hexdigest()
    earlier = MaterialImport.objects.filter(project=project, file_sha256=sha, status=Status.APPLIED).first()
    if earlier is not None:
        raise LogisticsError(409, "already_imported", "This file was already imported.", import_id=str(earlier.pk))
    report = Report()
    sheets = read_workbook(data, report)
    with transaction.atomic():
        locks.membership(project.pk, shared=True)
        access.require(user, project, "imports.manage")
        rows = plan(project, parse_rows(sheets, report), report)
        return MaterialImport.objects.create(
            project=project, file_name=file_name, file_sha256=sha, size_bytes=len(data),
            status=Status.REJECTED if report.error_count else Status.PREVIEW, rows=rows, digest=digest_of(rows),
            errors=report.errors, warnings=report.warnings, summary=summary_of(rows, report), created_by=user,
            created_by_name=user.username, expires_at=timezone.now() + PREVIEW_TTL,
        )  # fmt: skip


def confirm(user, import_id, digest) -> MaterialImport:
    """Apply a preview: exactly its stored rows, all or nothing, if the data has not changed since the preview."""
    imp0 = (
        MaterialImport.objects.select_related("project")
        .filter(pk=import_id, project__in=access.visible_projects(user))
        .first()
        if services.is_uuid(import_id)
        else None
    )
    if imp0 is None:
        raise Http404
    project = imp0.project
    expired = False
    with transaction.atomic():
        locks.membership(project.pk, shared=True)
        access.require(user, project, "imports.manage")
        imp = MaterialImport.objects.select_for_update().get(pk=imp0.pk)
        if imp.status == Status.APPLIED:
            raise LogisticsError(409, "already_applied", "This import was already applied.")
        if imp.status != Status.PREVIEW:
            raise LogisticsError(409, "not_confirmable", f"This import is {imp.status} and cannot be applied.")
        if not isinstance(digest, str) or digest != imp.digest:
            raise LogisticsError(409, "preview_changed", "This is not the preview you were shown. Reload it.")
        if timezone.now() > imp.expires_at:
            imp.status = Status.EXPIRED
            imp.save(update_fields=["status"])
            expired = True
        else:
            _apply(user, project, imp)
    if expired:
        raise LogisticsError(409, "preview_expired", "This preview has expired. Upload the file again.")
    return imp


def _apply(user, project: Project, imp: MaterialImport) -> None:
    rows = imp.rows
    codes = {r["code"] for r in rows["materials"] + rows["opening"]}
    codes |= {line["code"] for d in rows["deliveries"] for line in d["lines"]}
    # Lock order (projects/locks.py): import row (5, above), then material rows (6) by id, then balances (10).
    list(Material.objects.select_for_update(no_key=True).filter(project=project, code__in=codes).order_by("id"))
    report = Report()
    again = plan(project, _without_plan(rows), report)
    if report.error_count or again != rows:
        raise LogisticsError(409, "preview_outdated", "The project's data changed since the preview. Upload the file "
                             "again to see the current result.", errors=report.errors)  # fmt: skip
    imp.status, imp.applied_by, imp.applied_at = Status.APPLIED, user, timezone.now()
    try:
        with transaction.atomic():
            imp.save(update_fields=["status", "applied_by", "applied_at"])
    except IntegrityError as exc:  # another preview of the same file was applied meanwhile
        raise LogisticsError(409, "already_imported", "This file was already imported.") from exc
    try:
        with transaction.atomic():
            materials = _apply_materials(user, project, rows["materials"])
            _apply_deliveries(user, project, imp, rows["deliveries"], materials)
            _apply_opening(user, project, imp, rows["opening"], materials)
            provenance.taint(project.pk)  # new data: a synthetic demo project becomes private (ADR-005)
    except IntegrityError as exc:  # the checks above run under locks; this is a safety net
        log.warning("import %s refused by a constraint: %s", imp.pk, exc)
        raise LogisticsError(409, "preview_outdated", "The project's data changed while applying the import. "
                             "Nothing was changed. Upload the file again.") from exc  # fmt: skip


def _without_plan(rows: dict) -> dict:
    """The parsed rows a plan was derived from (the plan's own keys removed)."""
    materials = [{k: v for k, v in m.items() if k not in ("action", "changes", "row_version")}
                 for m in rows["materials"]]  # fmt: skip
    deliveries = [{k: v for k, v in d.items() if k != "new_supplier"} for d in rows["deliveries"]]
    return {"materials": materials, "opening": rows["opening"], "deliveries": deliveries}


def _apply_materials(user, project, items) -> dict[str, Material]:
    by_code = {m.code: m for m in Material.objects.filter(project=project, code__in=[i["code"] for i in items])}
    for item in items:
        fields = {f: item[f] for f in tuple(services.MATERIAL_TEXT) if f in item and item[f] is not None}
        if item["action"] == "create":
            by_code[item["code"]] = Material.objects.create(
                project=project, code=item["code"], unit=item["unit"], created_by=user, **fields
            )
        elif item["action"] == "update":
            m = by_code[item["code"]]
            for f, (_, new) in item["changes"].items():
                setattr(m, f, new)
            m.row_version += 1
            m.save(update_fields=[*item["changes"], "row_version", "updated_at"])
    return by_code


def _material(project, materials, code) -> Material:
    if code not in materials:
        materials[code] = Material.objects.get(project=project, code=code)
    return materials[code]


def _apply_deliveries(user, project, imp, deliveries, materials) -> None:
    suppliers = {}
    for d in deliveries:
        name = d["supplier"]
        if name.lower() not in suppliers:
            s = Supplier.objects.annotate(lname=Lower("name")).filter(project=project, lname=name.lower()).first()
            suppliers[name.lower()] = s or Supplier.objects.create(project=project, name=name, created_by=user)
        delivery = Delivery.objects.create(project=project, supplier=suppliers[name.lower()], reference=d["reference"],
                                           source_import=imp, created_by=user)  # fmt: skip
        DeliveryLine.objects.bulk_create(
            DeliveryLine(
                project=project,
                delivery=delivery,
                material=_material(project, materials, line["code"]),
                ordered_quantity=line["ordered"],
                expected_date=date.fromisoformat(line["expected_date"]),
                unit_price=line["unit_price"],
            )  # fmt: skip
            for line in d["lines"]
        )


def _apply_opening(user, project, imp, opening, materials) -> None:
    items = sorted(opening, key=lambda r: str(_material(project, materials, r["code"]).pk))
    for r in items:
        m = _material(project, materials, r["code"])
        services.lock_balance(m.pk)
        services.insert_txn(user, project, m, InventoryTxn.Kind.OPENING, on_hand=quantities.quantity(r["quantity"]),
                            reason=f"Opening stock from {imp.file_name}", source_import=imp)  # fmt: skip


def effective_status(imp: MaterialImport) -> str:
    if imp.status == Status.PREVIEW and timezone.now() > imp.expires_at:
        return Status.EXPIRED
    return imp.status


# Code pattern re-exported for the template's instructions.
CODE_RULE = CODE_PATTERN

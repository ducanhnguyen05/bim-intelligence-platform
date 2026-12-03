"""The Excel import template (v0.4.0, ADR-004), generated in code so it always matches the importer."""

from __future__ import annotations

import io

from django.conf import settings
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from .importer import HEADERS, SHEETS, max_rows_per_sheet
from .models import Unit

REQUIRED = Font(bold=True)
OPTIONAL = Font(italic=True, color="555555")
HEADER_FILL = PatternFill("solid", fgColor="E8EEF4")


def readme_lines() -> list[str]:
    return [
        "Logistics import template",
        "",
        "Fill in any of the three sheets: Materials, OpeningStock, Deliveries. Leave the others empty.",
        "Bold columns are required; italic columns are optional. Keep the header row; column order does not matter.",
        "Enter values only: formulas, macros and links to other workbooks are refused.",
        f"At most {max_rows_per_sheet()} rows per sheet, 5000 rows in total, 1 MB per file.",
        "",
        "Materials: the catalog. ProductCode is stored in upper case (A-Z, 0-9 and . _ / -, at most 64).",
        f"  Unit is one of: {', '.join(Unit.values)}. Pieces (pcs) are whole numbers; other units allow 3 decimals.",
        "  An existing code updates the material's name and the optional fields you fill in; an empty optional",
        "  cell keeps the current value. A unit can never change.",
        "OpeningStock: the first stock count of a material without any stock history.",
        "  Later changes are recorded in the app as stock corrections, so importing again never doubles stock.",
        "Deliveries: planned deliveries, one row per product. Rows with the same DeliveryReference form one",
        "  delivery and must name the same Supplier (an unknown supplier is created). ExpectedArrival is a date",
        f"  within two years. UnitPrice excludes VAT; Currency is empty or {settings.LOGISTICS_CURRENCY}.",
        "  Receipts are never imported: record what arrives in the app.",
        "",
        "After uploading you see a preview: what will be created or updated, and every error with its sheet,",
        "row and column. Nothing changes until you confirm. Any error blocks the whole file: fix it and upload",
        "again. The same file can be applied only once.",
        "",
        "Example rows:",
        "  Materials: HINGE-100 | Door hinge 100 mm | pcs | Door hardware",
        "  OpeningStock: HINGE-100 | 40",
        "  Deliveries: PO-2027-001 | Example Supplier | HINGE-100 | 20 | 2027-01-15 | 2.40 | "
        + settings.LOGISTICS_CURRENCY,
    ]


def build() -> bytes:
    wb = Workbook()
    readme = wb.active
    readme.title = "README"
    for line in readme_lines():
        readme.append([line])
    readme["A1"].font = Font(bold=True, size=14)
    readme.column_dimensions["A"].width = 110
    for title, columns in SHEETS.values():
        ws = wb.create_sheet(title)
        fields = [(field, required) for field, required in columns.values()]
        ws.append([HEADERS[f] for f, _ in fields])
        for i, (field, required) in enumerate(fields, start=1):
            cell = ws.cell(row=1, column=i)
            cell.font = REQUIRED if required else OPTIONAL
            cell.fill = HEADER_FILL
            ws.column_dimensions[cell.column_letter].width = max(14, len(HEADERS[field]) + 4)
            if field == "unit":
                dv = DataValidation(type="list", formula1='"' + ",".join(Unit.values) + '"', allow_blank=False)
                dv.add(f"{cell.column_letter}2:{cell.column_letter}{max_rows_per_sheet() + 1}")
                ws.add_data_validation(dv)
        ws.freeze_panes = "A2"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()

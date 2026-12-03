"""Synthetic logistics data for the Riverside Clinic demo (seed_demo). All of it goes through the product's own
paths: the catalog, opening stock and deliveries through an Excel import (preview, then confirmation), and every
requirement, review, receipt, reservation and issue through the same services as the API.

The state it leaves, relative to the day of seeding:
- hinges: 30 ordered, 20 received (a partial delivery; the rest is late);
- sockets and back boxes: ordered, overdue, nothing received: "Install socket outlet 1-01" is not ready;
- one ceiling light in stock and six on order: G-01 has it reserved (ready), G-02 waits for the delivery;
- window 1-01: reserved (ready); the distribution board and the corridor cable: issued to their tasks;
- cable tray, first floor: 30 of 45 m reserved (partly ready), nothing planned for the rest;
- a cable request for the circuit tests awaiting Logistics review;
- "Hang door G-01" has no requirements yet: the walkthrough defines them live, and the door handles it will need
  are on a delivery expected in a few days (no handle in stock).
"""

from __future__ import annotations

import io
import uuid
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone
from openpyxl import Workbook

from tasks.models import Task

from . import importer, quantities, services
from .models import DeliveryLine, Material, TaskMaterialRequirement

SUPPLIER_A = "Demo Supplier A – Building hardware"
SUPPLIER_B = "Demo Supplier B – Electrical"
FILE_NAME = "riverside-clinic-materials.xlsx"

# code, name, unit, category, manufacturer
MATERIALS = [
    ("DOOR-EI30", "Fire door leaf EI 30, 900 mm", "pcs", "Doors", "Demo Doors"),
    ("FRAME-EI30", "Steel door frame EI 30", "pcs", "Doors", "Demo Doors"),
    ("HINGE-EI30", "Certified fire door hinge", "pcs", "Door hardware", "Demo Hardware"),
    ("HANDLE-01", "Lever handle set", "pcs", "Door hardware", "Demo Hardware"),
    ("WIN-1200", "Window 1200 x 1200, triple glazed", "pcs", "Windows", "Demo Windows"),
    ("BACKBOX-01", "Flush back box", "pcs", "Electrical", "Demo Electric"),
    ("SOCKET-2G", "Double socket outlet", "pcs", "Electrical", "Demo Electric"),
    ("LIGHT-CL1", "LED ceiling light", "pcs", "Lighting", "Demo Lighting"),
    ("DB-MAIN", "Main distribution board", "pcs", "Electrical", "Demo Electric"),
    ("TRAY-100", "Cable tray 100 mm", "m", "Cable support", "Demo Electric"),
    ("CABLE-3X1.5", "Installation cable 3 x 1.5 mm²", "m", "Cables", "Demo Electric"),
]
OPENING = [("DOOR-EI30", 2), ("FRAME-EI30", 2), ("WIN-1200", 3), ("LIGHT-CL1", 1), ("DB-MAIN", 1),
           ("TRAY-100", 30), ("CABLE-3X1.5", 500)]  # fmt: skip
# reference, supplier, code, ordered, expected in days from today, unit price
DELIVERIES = [
    ("DEL-A-1001", SUPPLIER_A, "HINGE-EI30", 30, -4, "14.50"),
    ("DEL-A-1002", SUPPLIER_A, "HANDLE-01", 4, 3, "32.00"),
    ("DEL-B-2001", SUPPLIER_B, "SOCKET-2G", 10, -3, "6.80"),
    ("DEL-B-2001", SUPPLIER_B, "BACKBOX-01", 20, -3, "0.90"),
    ("DEL-B-2002", SUPPLIER_B, "LIGHT-CL1", 6, 4, "48.00"),
]
# task title, material, quantity, what Logistics does: "pending" (no review), "approve", "reserve" (approve +
# reserve what is available, up to the quantity), "issue" (approve + reserve + issue)
REQUIREMENTS = [
    ("Install main distribution board", "DB-MAIN", 1, "issue"),
    ("Pull cables along the corridor tray, ground floor", "CABLE-3X1.5", 120, "issue"),
    ("Install window 1-01", "WIN-1200", 1, "reserve"),
    ("Mount ceiling light G-01", "LIGHT-CL1", 1, "reserve"),
    ("Mount ceiling light G-02", "LIGHT-CL1", 1, "reserve"),
    ("Install socket outlet 1-01", "SOCKET-2G", 1, "approve"),
    ("Install socket outlet 1-01", "BACKBOX-01", 2, "approve"),
    ("Install cable tray, first floor corridor", "TRAY-100", 45, "reserve"),
    ("Commission and test circuits", "CABLE-3X1.5", 20, "pending"),
]


def workbook() -> bytes:
    today = timezone.localdate()
    wb = Workbook()
    ws = wb.active
    ws.title = "Materials"
    ws.append(["ProductCode", "MaterialName", "Unit", "Category", "Manufacturer"])
    for row in MATERIALS:
        ws.append(list(row))
    ws = wb.create_sheet("OpeningStock")
    ws.append(["ProductCode", "Quantity"])
    for row in OPENING:
        ws.append(list(row))
    ws = wb.create_sheet("Deliveries")
    ws.append(["DeliveryReference", "Supplier", "ProductCode", "OrderedQuantity", "ExpectedArrival", "UnitPrice"])
    for ref, supplier, code, ordered, days, price in DELIVERIES:
        ws.append([ref, supplier, code, ordered, today + timedelta(days=days), float(price)])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _move(user, project, kind, quantity, **refs):
    q = quantities.text(Decimal(quantity))
    return services.post_transaction(user, project, kind=kind, quantity=q, request_id=str(uuid.uuid4()), **refs)


def _requirement(pk) -> TaskMaterialRequirement:
    return TaskMaterialRequirement.objects.select_related("material__balance").get(pk=pk)


def seed(project, manager, logistics) -> None:
    """Import the catalog and deliveries, receive part of the hinges, then the requirements and their handling.
    Runs while every demo task is still open (status changes come afterwards)."""
    imp = importer.create_preview(logistics, project, workbook(), FILE_NAME)
    if imp.status != imp.Status.PREVIEW:
        raise RuntimeError(f"the demo workbook was rejected: {imp.errors}")
    importer.confirm(logistics, imp.pk, imp.digest)

    hinges = DeliveryLine.objects.get(project=project, material__code="HINGE-EI30")
    _move(logistics, project, "receipt", 20, delivery_line_id=str(hinges.pk), row_version=hinges.row_version)

    tasks = {t.title: t for t in Task.objects.filter(project=project)}
    materials = {m.code: m for m in Material.objects.filter(project=project)}
    for title, code, quantity, handling in REQUIREMENTS:
        req = services.add_requirement(manager, tasks[title].pk, material_id=str(materials[code].pk),
                                       quantity=str(quantity))  # fmt: skip
        if handling == "pending":
            continue
        req = services.review_requirement(logistics, req.pk, req.row_version, "approve")
        if handling == "approve":
            continue
        req = _requirement(req.pk)
        available = req.material.balance.on_hand - req.material.balance.reserved
        take = min(req.required_quantity, available)
        if take > 0:
            _move(logistics, project, "reserve", take, requirement_id=str(req.pk), row_version=req.row_version)
        if handling == "issue":
            req = _requirement(req.pk)
            _move(logistics, project, "issue", req.reserved_quantity, requirement_id=str(req.pk),
                  row_version=req.row_version)  # fmt: skip

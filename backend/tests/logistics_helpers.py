"""Building blocks for logistics tests. Rows are made through the services, so they are consistent with the ledger,
and every scenario can end with integrity.verify() == []."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
from django.test import Client

from logistics import services
from logistics.errors import LogisticsError
from logistics.integrity import verify
from logistics.models import DeliveryLine, StockBalance, TaskMaterialRequirement
from logistics.quantities import text
from projects.models import ProjectMembership
from tasks import services as task_services

from .ifc_edits import WALL_SOUTH

SOON = date.today() + timedelta(days=10)


def rid() -> str:
    return str(uuid.uuid4())


def client(user) -> Client:
    c = Client()
    c.force_login(user)
    return c


def add_logistics(site, make_user, username="lena"):
    user = make_user(username)
    ProjectMembership.objects.create(project=site.project, user=user, role=ProjectMembership.Role.LOGISTICS)
    site.lena = user
    return user


def material(site, code, unit="pcs", name=None, **fields):
    return services.create_material(site.owner, site.project, code=code, name=name or code.title(), unit=unit,
                                    **fields)  # fmt: skip


def opening(site, m, quantity):
    return services.record_opening_stock(site.owner, site.project, m.pk, quantity)


def task(site, title="Hang door", global_id=WALL_SOUTH, assignee=None, **fields):
    return task_services.create_task(
        site.maria, site.project, version_id=site.v1.pk, global_id=global_id, title=title,
        assignee_id=(assignee or site.wendy).pk, **fields,
    )  # fmt: skip


def requirement(site, t, m, quantity, approve=True) -> TaskMaterialRequirement:
    r = services.add_requirement(site.maria, t.pk, material_id=str(m.pk), quantity=quantity)
    if approve:
        r = services.review_requirement(site.lena, r.pk, r.row_version, "approve")
    return r


def supplier(site, name="Acme Hardware Ltd"):
    return services.create_supplier(site.lena, site.project, name)


def delivery(site, s, reference, lines, note=""):
    """lines: [(material, ordered, expected date, unit price or None)]"""
    d = services.create_delivery(
        site.lena, site.project, supplier_id=str(s.pk), reference=reference, note=note,
        lines=[{"material_id": str(m.pk), "ordered_quantity": q, "expected_date": when.isoformat(),
                "unit_price": price} for m, q, when, price in lines],
    )  # fmt: skip
    return list(DeliveryLine.objects.filter(delivery=d).order_by("expected_date", "id"))


def row_version(obj) -> int:
    return type(obj).objects.values_list("row_version", flat=True).get(pk=obj.pk)


def move(site, kind, quantity, *, req=None, line=None, m=None, reason="", by=None, request_id=None):
    """One stock movement through the service, with the target's current row_version."""
    rv = row_version(req) if req is not None else row_version(line) if line is not None else None
    txn, _ = services.post_transaction(
        by or site.lena, site.project, kind=kind, quantity=quantity, request_id=request_id or rid(),
        requirement_id=req and str(req.pk), delivery_line_id=line and str(line.pk), material_id=m and str(m.pk),
        row_version=rv, reason=reason,
    )  # fmt: skip
    return txn


def balance(m) -> tuple[str, str, str]:
    """(on hand, reserved, issued) as decimal text."""
    b = StockBalance.objects.get(material=m)
    return text(b.on_hand), text(b.reserved), text(b.issued)


def held(req) -> tuple[str, str]:
    """(reserved, issued) of a requirement."""
    r = TaskMaterialRequirement.objects.get(pk=req.pk)
    return text(r.reserved_quantity), text(r.issued_quantity)


def consistent() -> bool:
    problems = verify()
    assert problems == [], problems
    return True


def refused(fn, *args, **kwargs) -> str:
    """The code of the LogisticsError that fn raises."""
    with pytest.raises(LogisticsError) as e:
        fn(*args, **kwargs)
    return e.value.code


def stocked_site(site, make_user):
    """site + a logistics member (lena) and two materials with opening stock: 4 hinges (pcs), 100.5 m of cable."""
    add_logistics(site, make_user)
    site.hinge = material(site, "HINGE-01", name="Door hinge")
    site.cable = material(site, "CABLE-3X1.5", unit="m", name="Cable 3x1.5")
    opening(site, site.hinge, "4")
    opening(site, site.cable, "100.5")
    return site

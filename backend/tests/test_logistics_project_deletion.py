"""Deleting a project still deletes its logistics rows, which the delete guard otherwise refuses (ADR-004). The
guard runs at commit, so this needs real commits."""

import pytest

from logistics.integrity import verify
from logistics.models import Delivery, InventoryTxn, Material, StockBalance, Supplier, TaskMaterialRequirement

from .logistics_helpers import SOON, client, delivery, move, requirement, supplier, task

pytestmark = pytest.mark.django_db(transaction=True)


def test_deleting_a_project_deletes_its_logistics_records(lx):
    req = requirement(lx, task(lx), lx.hinge, "2")
    move(lx, "reserve", "2", req=req)
    (line,) = delivery(lx, supplier(lx), "PO-1", [(lx.hinge, "5", SOON, "1.00")])
    move(lx, "receipt", "5", line=line)
    r = client(lx.owner).delete(f"/api/projects/{lx.project.pk}/")
    assert r.status_code == 204
    for model in (Material, StockBalance, Supplier, Delivery, TaskMaterialRequirement, InventoryTxn):
        assert not model.objects.exists(), model
    assert verify() == []

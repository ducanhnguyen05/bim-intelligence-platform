"""Shared fixture for the service tests: the demo house with a facility manager, a second one to review, two
technicians, and an asset on the south wall."""

from __future__ import annotations

import itertools
import uuid
from datetime import date, timedelta
from types import SimpleNamespace

from django.test import Client

from projects.models import ProjectMembership
from service import services
from service.models import ServiceAsset, WorkOrder

from .ifc_edits import WALL_SOUTH

DONE = {"work_done": "Tightened the fixings.", "condition": "good", "results": {}}
CHECKLIST = [
    {"text": "Fixings tight", "mandatory": True},
    {"text": "Surface clean", "mandatory": False},
]
PASSED = {1: {"result": "ok", "note": ""}}


def today() -> date:
    return date.today()


def days_ago(n: int) -> date:
    return today() - timedelta(days=n)


class ServiceSite(SimpleNamespace):
    """site + fiona and frank (facility managers), tess and theo (technicians), and short ways to act."""

    def register(self, gid=WALL_SOUTH, code="W-1", name="South wall", user=None, **fields) -> ServiceAsset:
        version = self.model.versions.get(number=self.version_number)
        return services.register_asset(
            user or self.fiona, self.project, version_id=version.pk, global_id=gid, code=code, name=name, **fields
        )

    def order(self, asset=None, *, kind="inspection", assignee="tess", user=None, **fields) -> WorkOrder:
        return services.create_order(
            user or self.fiona, self.project, asset_id=(asset or self.asset).pk, kind=kind,
            assignee_id=getattr(self, assignee).pk if assignee else None, **{"title": "Check"} | fields,
        )  # fmt: skip

    def start(self, w, user=None, **kw) -> WorkOrder:
        return services.change_status(user or w.assignee, w.pk, w.row_version, "in_progress", **kw)

    def submit(self, w, user=None, performed_on=None, **kw):
        return services.submit(
            user or w.assignee, w.pk, w.row_version, performed_on=performed_on or today(), **DONE | kw
        )

    def submitted(self, w=None, **kw):
        """(order, record) of work started and submitted by its technician."""
        return self.submit(self.start(w or self.order()), **kw)

    def review(self, w, user=None, decision="approved", note=""):
        return services.review(user or self.fiona, w.pk, w.row_version, decision, note)

    def request(self, w, user=None, kind="defect", description="Cracked corner", priority="high", request_id=None):
        return services.create_request(
            user or self.tess, self.project, request_id=request_id or uuid.uuid4(), work_order_id=w.pk, kind=kind,
            description=description, priority=priority,
        )  # fmt: skip

    def client(self, who) -> Client:
        c = Client()
        c.force_login(getattr(self, who) if isinstance(who, str) else who)
        return c

    def get(self, who, path):
        return self.client(who).get(path)

    def post(self, who, path, body):
        return self.client(who).post(path, body, content_type="application/json")

    def patch(self, who, path, body):
        return self.client(who).patch(path, body, content_type="application/json")


def service_site(site, make_user) -> ServiceSite:
    people = {}
    for name, role in (("fiona", "facility_manager"), ("frank", "facility_manager"), ("tess", "technician"),
                       ("theo", "technician")):  # fmt: skip
        people[name] = make_user(name)
        ProjectMembership.objects.create(project=site.project, user=people[name], role=role)
    sv = ServiceSite(**vars(site), **people, version_number=1, codes=itertools.count(1))
    sv.asset = sv.register()
    return sv

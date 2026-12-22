"""Optional demonstration data for v0.6.0 CP2: "Harbour Workshop (demo)", an integrated construction, logistics and
service project on the synthetic Harbour Workshop model (tools/fixtures/make_harbour_workshop.py).

It creates its own project and accounts (harbour.*) and never reads or changes any other project or account. Like the
other seeds it refuses unless ALLOW_DEMO_DATA=true is set for this run, and everything goes through the same services
as the API, so the history is real history: three model versions, registered equipment, construction tasks, materials
with a delivery and a stock count, and maintenance plans in every state the due list shows. The assistant stays
disabled in the new project.

Accounts get random passwords; --credentials-file writes them to a new private file instead of the terminal. Running it
again changes nothing. --remove deletes exactly what it created: the project, then its accounts; it refuses once
service documents were added (seed_harbour_documents), because documents are never deleted.
"""

from __future__ import annotations

import os
import secrets
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import ProtectedError
from django.utils import timezone

from bim.ingest import ingest
from config.env import env_bool
from logistics import services as logistics
from logistics.integrity import verify
from projects import members, provenance
from projects.models import IfcModel, ModelVersion, Project
from projects.services import add_version, create_project
from service import plans, scheduler, services
from service.models import MaintenancePlan, ServiceAsset, WorkOrder
from tasks import services as tasks
from tasks.models import Task

DEMO = Path(settings.BASE_DIR) / "demo"
MODEL_FILES = [DEMO / f"harbour-workshop-{v}.ifc" for v in ("v1", "v2", "v3")]
PROJECT = "Harbour Workshop (demo)"
DESCRIPTION = "Synthetic demonstration data for construction, logistics and recurring maintenance (no real building, "
DESCRIPTION += "equipment, product or client)."
ACCOUNTS = [  # role, username, who
    ("owner", "harbour.owner", "Owner: team, identity reviews, second reviewer"),
    ("facility_manager", "harbour.facility", "Facility manager: equipment, plans, orders, review"),
    ("technician", "harbour.technician-a", "Service technician A"),
    ("technician", "harbour.technician-b", "Service technician B"),
    ("manager", "harbour.site-manager", "Construction manager: tasks, identity reviews; no service data"),
    ("worker", "harbour.worker", "Construction worker: own tasks; no service data"),
    ("logistics", "harbour.logistics", "Logistics: materials, deliveries, stock; no service data"),
    ("viewer", "harbour.viewer", "Viewer: model only"),
]
MAKER = "Synthetic Equipment Co. (demo)"
# code, element GlobalId key (= code), name, fields
ASSETS = [
    ("AHU-01", "Air handling unit", {"criticality": "high", "model_number": "AHU-DEMO-3200"}),
    ("FLT-01", "Supply air filter", {"model_number": "F7-DEMO-592"}),
    ("P-01", "Heating circulation pump", {"criticality": "high", "model_number": "CIRC-DEMO-40"}),
    ("DB-01", "Distribution board", {"criticality": "high", "model_number": "DB-DEMO-24"}),
    ("EL-01", "Emergency exit light, roller door", {"criticality": "high", "model_number": "EXIT-DEMO-3H"}),
    ("EL-02", "Emergency exit light, fire door", {"criticality": "high", "model_number": "EXIT-DEMO-3H"}),
    ("SD-01", "Smoke detector, workshop", {"criticality": "high", "model_number": "SMOKE-DEMO-OPT"}),
    ("SD-02", "Smoke detector, store", {"criticality": "high", "model_number": "SMOKE-DEMO-OPT"}),
    ("FD-01", "Fire door to the store", {"criticality": "high", "model_number": "FIRE-DOOR-DEMO-EI60"}),
    ("WIN-G-02", "Workshop window, middle", {"model_number": "WIN-DEMO-2016"}),
    ("WIN-G-01", "Workshop window, west", {"model_number": "WIN-DEMO-2016"}),
]
TESTS = [{"text": "Lamp lights on mains failure", "mandatory": True},
         {"text": "Battery lasts the rated time", "mandatory": True},
         {"text": "Sign is clean and readable", "mandatory": False}]  # fmt: skip
DOOR = [{"text": "Door closes and latches by itself", "mandatory": True},
        {"text": "Seals and intumescent strips intact", "mandatory": True},
        {"text": "Hinges and closer secure", "mandatory": True}]  # fmt: skip


def guid(key: str) -> str:
    """The element's GlobalId, as the generator gives it (keeps the seed independent of the generator's imports)."""
    import ifcopenshell.guid

    ns = uuid.UUID("6b0f5a52-8d3e-4c1a-9f57-3e2d1c0b0a99")
    return ifcopenshell.guid.compress(uuid.uuid5(ns, f"harbour-workshop/{key}").hex)


class Command(BaseCommand):
    help = "Create the Harbour Workshop demonstration project (requires ALLOW_DEMO_DATA=true)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--credentials-file", help="Write the accounts to this new file (mode 600), not the terminal."
        )
        parser.add_argument("--remove", action="store_true", help="Delete the Harbour demo project and its accounts.")

    def handle(self, *args, credentials_file=None, remove=False, **options):
        if not env_bool("ALLOW_DEMO_DATA", False):
            raise CommandError("Refusing to touch demo data: set ALLOW_DEMO_DATA=true for this command only.")
        if credentials_file and os.path.lexists(credentials_file):
            raise CommandError(f"Refusing to overwrite {credentials_file}: give a path that does not exist yet.")
        if remove:
            return self.remove()
        names = [u for _, u, _ in ACCOUNTS]
        if get_user_model().objects.filter(username__in=names).exists() or self.projects().exists():
            self.stdout.write("The Harbour demo already exists; nothing changed. --remove deletes it.")
            return
        missing = [p.name for p in MODEL_FILES if not p.is_file()]
        if missing:
            raise CommandError(f"Missing {', '.join(missing)}: run tools/fixtures/make_harbour_workshop.py.")
        passwords = {u: secrets.token_urlsafe(12) for u in names}
        fd = None
        if credentials_file:  # before any data exists, so that a bad path cannot lose the passwords
            fd = os.open(credentials_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with provenance.trusted_seed():
                counts = self.create(passwords)
        except BaseException:
            if fd is not None:
                os.close(fd)
                os.unlink(credentials_file)
            raise
        self.report(passwords, fd, credentials_file, counts)

    @staticmethod
    def projects():
        """The projects this command created: by name, marker and creator together, never by name alone."""
        return Project.objects.filter(
            name=PROJECT, created_by__username="harbour.owner", data_provenance=Project.Provenance.SYNTHETIC_DEMO
        )

    def remove(self):
        User = get_user_model()
        users = User.objects.filter(username__in=[u for _, u, _ in ACCOUNTS])
        ours = list(self.projects().values_list("pk", flat=True))
        if Project.objects.exclude(pk__in=ours).filter(memberships__user__in=users).exists():
            raise CommandError(
                "Nothing removed: a harbour.* account is also a member of another project, or the demo project was "
                "renamed or is no longer marked synthetic (something was uploaded to it). Check it by hand."
            )
        try:
            with transaction.atomic():
                for p in Project.objects.filter(pk__in=ours):
                    p.delete()
                accounts = users.count()
                users.delete()
        except ProtectedError:
            raise CommandError(
                "Nothing removed: the demo project has service documents (seed_harbour_documents), which are kept "
                "with their history and never deleted (CP3-D10)."
            ) from None
        self.stdout.write(
            f"Removed {len(ours)} project(s) and {accounts} account(s). Their stored files are cleaned up by gc_files."
        )

    # --- creation -------------------------------------------------------------------------------------------------

    def create(self, passwords: dict[str, str]) -> dict:
        User = get_user_model()
        with transaction.atomic():
            u = {name: User.objects.create_user(username=name, password=passwords[name]) for _, name, _ in ACCOUNTS}
            project = create_project(u["harbour.owner"], PROJECT, DESCRIPTION, synthetic_demo=True)
            for role, username, _ in ACCOUNTS[1:]:
                members.add_member(u["harbour.owner"], project, username, role)
            model = IfcModel.objects.create(
                project=project, name="Workshop architecture and MEP", created_by=u["harbour.site-manager"]
            )
        v1 = self.version(model, u["harbour.site-manager"], MODEL_FILES[0])
        with transaction.atomic():
            assets = self.register(project, v1, u["harbour.facility"])
            self.construction(project, v1, u)
        self.plans_and_work(project, assets, u)
        for path in MODEL_FILES[1:]:  # SD-02 goes missing and returns, EL-02 changes class
            self.version(model, u["harbour.site-manager"], path)
        if problems := verify(project.pk):
            raise CommandError("Demo inventory inconsistent: " + "; ".join(problems))
        return {
            "assets": len(assets),
            "plans": MaintenancePlan.objects.filter(project=project).count(),
            "orders": WorkOrder.objects.filter(project=project).count(),
            "tasks": Task.objects.filter(project=project).count(),
        }

    @staticmethod
    def version(model, user, path: Path) -> ModelVersion:
        version, _ = add_version(model, user, [path.read_bytes()], path.name)
        version = ingest(version.pk)  # synchronous: the next steps need the extracted elements
        if version.status not in ModelVersion.USABLE:
            raise CommandError(f"{path.name} could not be processed ({version.status}). Use --remove, then retry.")
        return version

    @staticmethod
    def register(project, version, fm) -> dict:
        return {
            code: services.register_asset(
                fm,
                project,
                version_id=version.pk,
                global_id=guid(code),
                code=code,
                name=name,
                **{"responsible_id": fm.pk, "manufacturer": MAKER} | fields,
            )  # fmt: skip
            for code, name, fields in ASSETS
        }

    @staticmethod
    def construction(project, version, u) -> None:
        """Construction work on the same building, and the materials it needs (no service data involved)."""
        today = timezone.localdate()
        boss, worker, lg = u["harbour.site-manager"], u["harbour.worker"], u["harbour.logistics"]
        made = {}
        for key, title, days, status in (
            ("S-R", "Repair the roof flashing above the plant deck", 12, "in_progress"),
            ("W-G-05", "Repaint the fire wall with intumescent paint", 20, "not_started"),
            ("C-1S", "Fit a forklift guard to column C1S", -2, "blocked"),
            ("W-G-01", "Reseal the south facade panel joints", 30, "completed"),
        ):
            t = tasks.create_task(boss, project, version_id=version.pk, global_id=guid(key), title=title,
                                  assignee_id=worker.pk, deadline=today + timedelta(days=days))  # fmt: skip
            made[key] = (t, status)
        materials = {
            code: logistics.create_material(lg, project, code=code, name=name, unit=unit)
            for code, name, unit in (
                ("SEAL-PU", "Polyurethane joint sealant", "pcs"),
                ("PAINT-EI", "Intumescent paint, 10 kg pail", "kg"),
                ("GUARD-COL", "Column guard, steel", "pcs"),
            )  # fmt: skip
        }
        logistics.record_opening_stock(lg, project, materials["SEAL-PU"].pk, "24")
        logistics.record_opening_stock(lg, project, materials["PAINT-EI"].pk, "10")
        supplier = logistics.create_supplier(lg, project, "Harbour Building Supplies (synthetic)")
        delivery = logistics.create_delivery(lg, project, supplier_id=str(supplier.pk), reference="HW-PO-001", lines=[
            {"material_id": str(materials["PAINT-EI"].pk), "ordered_quantity": "20",
             "expected_date": (today + timedelta(days=5)).isoformat()},
            {"material_id": str(materials["GUARD-COL"].pk), "ordered_quantity": "2",
             "expected_date": (today + timedelta(days=9)).isoformat()},
        ])  # fmt: skip
        line = delivery.lines.get(material=materials["PAINT-EI"])
        move = lambda kind, qty, **kw: logistics.post_transaction(  # noqa: E731
            lg, project, kind=kind, quantity=str(qty), request_id=str(uuid.uuid4()), **kw
        )
        move("receipt", 12, delivery_line_id=str(line.pk), row_version=line.row_version)
        for key, code, qty in (("W-G-05", "PAINT-EI", 18), ("W-G-01", "SEAL-PU", 6), ("C-1S", "GUARD-COL", 1)):
            req = logistics.add_requirement(boss, made[key][0].pk, material_id=str(materials[code].pk),
                                            quantity=str(qty))  # fmt: skip
            req = logistics.review_requirement(lg, req.pk, req.row_version, "approve")
            if code == "SEAL-PU":
                move("reserve", qty, requirement_id=str(req.pk), row_version=req.row_version)
                req.refresh_from_db()
                move("issue", qty, requirement_id=str(req.pk), row_version=req.row_version)
            elif code == "PAINT-EI":
                move("reserve", 12, requirement_id=str(req.pk), row_version=req.row_version)
        # the stock count found one sealant fewer than the books: an explained correction
        move("correction", -1, material_id=str(materials["SEAL-PU"].pk), reason="Stock count: one tube damaged.")
        for t, status in made.values():
            steps = {"in_progress": ["in_progress"], "blocked": ["in_progress", "blocked"],
                     "completed": ["in_progress", "completed"]}.get(status, [])  # fmt: skip
            for s in steps:
                t = tasks.change_status(worker, t.pk, Task.objects.get(pk=t.pk).row_version, s,
                                        "Waiting for the guard delivery." if s == "blocked" else "")  # fmt: skip

    @staticmethod
    def plans_and_work(project, assets, u) -> None:
        """Plans in every state of the due list, the scheduler's first run, and the work that followed."""
        today = timezone.localdate()
        day = lambda n: today + timedelta(days=n)  # noqa: E731
        fm, owner = u["harbour.facility"], u["harbour.owner"]
        tech_a, tech_b = u["harbour.technician-a"], u["harbour.technician-b"]

        def plan(code, title, kind, basis, unit, count, first, who=None, **kw) -> MaintenancePlan:
            with transaction.atomic():
                return plans.create_plan(fm, assets[code].pk, kind=kind, title=title, basis=basis, interval_unit=unit,
                                         interval_count=count, first_due=first,
                                         default_assignee_id=who.pk if who else None, **kw)[0]  # fmt: skip

        p = {
            "ahu": plan("AHU-01", "Quarterly AHU service", "preventive", "calendar", "month", 3, day(-80), tech_a,
                        instructions="Belts, bearings, drain pan and coils. Record the fan current."),
            "filter": plan("FLT-01", "Filter change", "preventive", "completion", "month", 6, day(-20), tech_a,
                           review_required=False),
            "el1": plan("EL-01", "Monthly emergency light test", "inspection", "calendar", "month", 1, day(-100),
                        tech_b, checklist=TESTS),
            "el2": plan("EL-02", "Monthly emergency light test", "inspection", "calendar", "month", 1, day(12),
                        tech_b, checklist=TESTS),
            "sd1": plan("SD-01", "Yearly smoke detector test", "inspection", "calendar", "year", 1, day(200), tech_b),
            "sd2": plan("SD-02", "Yearly smoke detector test", "inspection", "calendar", "year", 1, day(25), tech_b),
            "pump": plan("P-01", "Pump inspection", "inspection", "completion", "month", 3, day(-5), tech_a),
            "bearing": plan("P-01", "Pump bearing check", "preventive", "completion", "month", 12, day(3), tech_a),
            "db": plan("DB-01", "Thermographic inspection", "inspection", "calendar", "year", 1, day(8)),
            "door": plan("FD-01", "Fire door inspection", "inspection", "calendar", "month", 6, day(6), tech_b,
                         checklist=DOOR, priority="high"),
            "window": plan("WIN-G-02", "Window seal check", "preventive", "calendar", "year", 1, day(60), tech_a),
            "west": plan("WIN-G-01", "Window seal check", "preventive", "calendar", "year", 1, day(300), tech_a),
        }  # fmt: skip
        with transaction.atomic():
            plans.set_state(fm, p["window"].pk, 1, "paused", "Facade renovation; the windows are checked afterwards.")
        result = scheduler.tick(today, source="seed")
        if result["failures"]:
            raise CommandError(f"The scheduler failed on {len(result['failures'])} plan(s).")

        def order(key) -> WorkOrder:
            return WorkOrder.objects.filter(plan=p[key]).order_by("occurrence_date").first()  # the oldest first

        def step(who, key, status, comment=""):
            w = order(key)
            services.change_status(who, w.pk, w.row_version, status, comment)

        def submit(who, key, performed_on, work, condition="good", results=None, **extra):
            w = order(key)
            done = results or {i["id"]: {"result": "ok", "note": ""} for i in w.checklist}
            services.submit(who, w.pk, w.row_version, performed_on=performed_on, work_done=work, condition=condition,
                            results=done, **extra)  # fmt: skip

        # awaiting review: the AHU service, and a defect the technician reported on the way
        step(tech_a, "ahu", "in_progress")
        services.create_request(tech_a, project, request_id=uuid.uuid4(), work_order_id=order("ahu").pk,
                                kind="defect", description="The fan belt is worn on one side.",
                                priority="normal")  # fmt: skip
        submit(tech_a, "ahu", day(-1), "Serviced the unit. Fan current 4.1 A.", "fair",
               defects="Fan belt worn on one side.", parts_text="none", minutes=95)  # fmt: skip
        # accepted without review: the filter plan moves on from the work's date
        step(tech_a, "filter", "in_progress")
        submit(tech_a, "filter", day(-3), "Changed the F7 filter; pressure drop back to 95 Pa.", parts_text="1 filter")
        # blocked: the pump inspection waits for a part
        step(tech_a, "pump", "in_progress")
        step(tech_a, "pump", "blocked", "Waiting for a new flange gasket.")
        # in progress: the fire door, ahead of its date
        step(tech_b, "door", "in_progress")
        # out of service: the workshop smoke detector is covered while the fire wall is painted
        sd1 = ServiceAsset.objects.get(pk=assets["SD-01"].pk)
        services.update_asset(fm, sd1.pk, sd1.row_version, {"status": "out_of_service"})
        # reset needed: a cancelled order of a completion-based plan
        w = order("bearing")
        services.change_status(fm, w.pk, w.row_version, "cancelled", "The pump is replaced under warranty first.")
        # retired: the west window was replaced by a fixed pane; its plan stops with it
        a = assets["WIN-G-01"]
        services.retire_asset(fm, a.pk, a.row_version if a.row_version else 1, "Replaced by a fixed pane.")
        assert owner  # the owner's part is the identity review of EL-02 and second reviews, done in the walkthrough

    def report(self, passwords, fd, path, counts) -> None:
        self.stdout.write(
            f"Harbour demo created: project “{PROJECT}”, 3 model versions, {counts['assets']} assets, "
            f"{counts['plans']} plans, {counts['orders']} work orders, {counts['tasks']} construction tasks."
        )
        lines = ["Harbour demo accounts (synthetic; the passwords are shown only now):"]
        lines += [f"  {role:<17} {u:<22} {passwords[u]:<18} {who}" for role, u, who in ACCOUNTS]
        if fd is None:
            self.stdout.write("\n".join(lines))
            return
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        self.stdout.write(f"The accounts and their passwords were written to {path} (mode 600) and are not shown here.")

"""Optional demonstration data for service management: a separate synthetic project on the demo building.

It creates its own project and its own accounts (service.*) and never reads or changes the project or the accounts of
`seed_demo`. Like that command it refuses unless ALLOW_DEMO_DATA=true is set for this run, and everything goes through
the same services as the API, so the history is real history. The assistant stays disabled in the new project.

Accounts get random passwords. Use --credentials-file to write them to a private file instead of the terminal.
Running it again changes nothing. --remove deletes exactly what it created: the project, then its accounts.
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
from django.utils import timezone

from bim.ingest import ingest
from bim.models import ElementSnapshot
from config.env import env_bool
from projects import members, provenance
from projects.models import IfcModel, ModelVersion, Project
from projects.services import add_version, create_project
from service import services
from service.models import CompletionRecord, ServiceAsset, WorkOrder

IFC_FILE = Path(settings.BASE_DIR) / "demo" / "demo-building.ifc"
PROJECT = "Riverside Clinic service (demo)"
DESCRIPTION = "Synthetic demonstration data for service management (no real building, equipment or client)."
ACCOUNTS = [  # role, username, who
    ("owner", "service.owner", "Owner: team, and second reviewer"),
    ("facility_manager", "service.manager", "Facility manager: assets, orders, requests, review"),
    ("technician", "service.technician-a", "Service technician A"),
    ("technician", "service.technician-b", "Service technician B"),
    ("manager", "service.site-manager", "Construction manager: no service data"),
    ("worker", "service.worker", "Construction worker: no service data"),
    ("logistics", "service.logistics", "Logistics: no service data"),
    ("viewer", "service.viewer", "Viewer: model only"),
]
# code, element, other fields. "Door 1-01" and the other doors stay unregistered, to try the registration.
ASSETS = [
    ("DOOR-G01", "Door G-01", {"criticality": "high", "manufacturer": "Example Doors", "model_number": "EI30-900",
                               "serial_number": "SYN-0001"}),
    ("DOOR-G02", "Door G-02", {"manufacturer": "Example Doors", "model_number": "T-900"}),
    ("WIN-G01", "Window G-01", {"manufacturer": "Example Windows", "model_number": "W-1200"}),
    ("MDB-01", "Main distribution board", {"criticality": "high", "manufacturer": "Example Electric",
                                           "model_number": "MDB-250", "serial_number": "SYN-0002"}),
    ("AIR-101", "Supply air diffuser 1-01", {"manufacturer": "Example Air", "model_number": "D-160"}),
    ("WB-G01", "Washbasin G-01", {}),
]  # fmt: skip
DOOR_CHECKS = [
    {"text": "Hinges are tight", "mandatory": True},
    {"text": "The door closes by itself", "mandatory": True},
    {"text": "Seals are undamaged", "mandatory": True},
    {"text": "Paint is intact", "mandatory": False},
]


class Command(BaseCommand):
    help = "Create the separate service demonstration project (requires ALLOW_DEMO_DATA=true)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--credentials-file", help="Write the accounts to this new file (mode 600), not the terminal."
        )
        parser.add_argument("--remove", action="store_true", help="Delete the service demo project and its accounts.")

    def handle(self, *args, credentials_file=None, remove=False, **options):
        if not env_bool("ALLOW_DEMO_DATA", False):
            raise CommandError("Refusing to touch demo data: set ALLOW_DEMO_DATA=true for this command only.")
        if credentials_file and os.path.lexists(credentials_file):
            raise CommandError(f"Refusing to overwrite {credentials_file}: give a path that does not exist yet.")
        if remove:
            return self.remove()
        names = [u for _, u, _ in ACCOUNTS]
        if get_user_model().objects.filter(username__in=names).exists() or self.projects().exists():
            self.stdout.write("The service demo already exists; nothing changed. --remove deletes it.")
            return
        passwords = {u: secrets.token_urlsafe(12) for u in names}
        fd = None
        if credentials_file:  # before any data exists, so that a bad path cannot lose the passwords
            fd = os.open(credentials_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with provenance.trusted_seed():
                self.create(passwords)
        except BaseException:
            if fd is not None:
                os.close(fd)
                os.unlink(credentials_file)
            raise
        self.report(passwords, fd, credentials_file)

    @staticmethod
    def projects():
        """The projects this command created: by name, marker and creator together, never by name alone."""
        return Project.objects.filter(
            name=PROJECT, created_by__username="service.owner", data_provenance=Project.Provenance.SYNTHETIC_DEMO
        )

    def remove(self):
        User = get_user_model()
        users = User.objects.filter(username__in=[u for _, u, _ in ACCOUNTS])
        ours = list(self.projects().values_list("pk", flat=True))
        elsewhere = Project.objects.exclude(pk__in=ours).filter(memberships__user__in=users).distinct()
        if elsewhere.exists():
            raise CommandError(
                "Nothing removed: a service.* account is also a member of another project, or the demo project was "
                "renamed or is no longer marked synthetic (something was uploaded to it). Check it by hand."
            )
        with transaction.atomic():
            removed = len(ours)
            for p in Project.objects.filter(pk__in=ours):
                p.delete()
            accounts = users.count()
            users.delete()
        self.stdout.write(
            f"Removed {removed} project(s) and {accounts} account(s). Their stored files are cleaned up by gc_files."
        )

    def create(self, passwords: dict[str, str]) -> None:
        User = get_user_model()
        with transaction.atomic():
            users = {u: User.objects.create_user(username=u, password=passwords[u]) for _, u, _ in ACCOUNTS}
            owner, fm = users["service.owner"], users["service.manager"]
            project = create_project(owner, PROJECT, DESCRIPTION, synthetic_demo=True)
            for role, username, _ in ACCOUNTS[1:]:
                members.add_member(owner, project, username, role)
            model = IfcModel.objects.create(project=project, name="Architecture and MEP", created_by=owner)
        version, _ = add_version(model, owner, [IFC_FILE.read_bytes()], IFC_FILE.name)
        version = ingest(version.pk)  # synchronous: the assets need the extracted elements
        if version.status not in ModelVersion.USABLE:
            raise CommandError(f"The demo model could not be processed ({version.status}). Use --remove, then retry.")
        with transaction.atomic():
            self.service_work(project, version, owner, fm, users["service.technician-a"], users["service.technician-b"])

    def service_work(self, project, version, owner, fm, tech_a, tech_b) -> None:
        today = timezone.localdate()
        day = lambda n: today + timedelta(days=n)  # noqa: E731
        assets = {}
        for code, element, fields in ASSETS:
            snap = ElementSnapshot.objects.get(version=version, name=element)
            assets[code] = services.register_asset(
                fm, project, version_id=version.pk, global_id=snap.global_id, code=code, name=element,
                **({"responsible_id": fm.pk} | fields),
            )  # fmt: skip

        def order(code, kind, title, who=None, **fields) -> WorkOrder:
            return services.create_order(
                fm,
                project,
                asset_id=assets[code].pk,
                kind=kind,
                title=title,
                assignee_id=who.pk if who else None,
                **fields,
            )

        def now(w) -> WorkOrder:
            return WorkOrder.objects.get(pk=w.pk)

        def move(w, who, *steps) -> None:
            for status, comment in steps:
                services.change_status(who, w.pk, now(w).row_version, status, comment)

        def submit(w, who, when, work, condition, results=None, **text) -> None:
            services.submit(
                who, w.pk, now(w).row_version, performed_on=when, work_done=work, condition=condition,
                results=results or {}, **({"defects": "", "parts_text": "", "minutes": None, "follow_up": ""} | text),
            )  # fmt: skip

        def report(w, who, kind, text, priority="normal"):
            return services.create_request(
                who,
                project,
                request_id=uuid.uuid4(),
                work_order_id=w.pk,
                kind=kind,
                description=text,
                priority=priority,
            )[0]

        start = ("in_progress", "")
        ok, approve, reject = (
            {"result": "ok", "note": ""},
            CompletionRecord.Review.APPROVED,
            CompletionRecord.Review.REJECTED,
        )

        # 1. The complete story of one door: inspection, sent back once, the defect accepted, the repair approved, and
        # a correction added afterwards.
        w1 = order("DOOR-G01", "inspection", "Yearly fire door inspection", tech_a, due_date=day(-6), priority="high",
                   checklist=DOOR_CHECKS, instructions="Use the checklist and measure the gap.")  # fmt: skip
        move(w1, tech_a, start)
        defect = report(w1, tech_a, "defect", "The upper hinge is loose and the door drags on the floor.", "high")
        loose = {1: {"result": "not_ok", "note": "Upper hinge loose"}, 2: ok, 3: ok}
        submit(w1, tech_a, day(-9), "Inspected the door.", "fair", loose, defects="Upper hinge loose.", minutes=20)
        services.review(fm, w1.pk, now(w1).row_version, reject, "Please measure the gap at the bottom too.")
        submit(w1, tech_a, day(-8), "Inspected the door. The gap at the bottom is 3 mm, not 6 mm.", "poor", loose,
               defects="Upper hinge loose, the door drags.", minutes=35, follow_up="Refasten the hinge.")  # fmt: skip
        services.review(owner, w1.pk, now(w1).row_version, approve, "")
        services.decide(fm, defect.pk, defect.row_version, "accept", "Thank you, we will repair it.", {
            "title": "Refasten the upper hinge", "assignee_id": tech_b.pk, "due_date": day(-3)})  # fmt: skip
        w2 = WorkOrder.objects.get(request=defect)
        move(w2, tech_b, start, ("blocked", "Waiting for longer screws."), start)
        submit(w2, tech_b, day(-5), "Replaced the hinge screws and adjusted the door.", "good",
               parts_text="4 screws 5 x 60 mm", minutes=45)  # fmt: skip
        _, record = services.review(fm, w2.pk, now(w2).row_version, approve, "Checked on site.")
        services.amend(fm, record.pk, "The screws were 5 x 70 mm, not 5 x 60 mm.", "Wrong size written down.")

        # 2. Work waiting for something: a review, a start, a technician, a part.
        w3 = order(
            "MDB-01", "inspection", "Thermal check of the distribution board", tech_b, due_date=day(1), priority="high"
        )
        move(w3, tech_b, start)
        submit(w3, tech_b, today, "Checked all terminals under load; no hot spots.", "good", minutes=60)
        w4 = order("AIR-101", "corrective", "Diffuser rattles in room 1-01", tech_a, due_date=day(-1))
        move(w4, tech_a, start, ("blocked", "The room is in use until Friday."))
        question = report(w4, tech_a, "clarification", "May I close the supply duct during office hours?")
        services.decide(fm, question.pk, question.row_version, "clarify", "How long would it be closed?")
        order("DOOR-G01", "preventive", "Grease the hinges and the closer", tech_a, due_date=day(14))
        order("WIN-G01", "inspection", "Check the window seals", due_date=day(21), priority="low")
        w7 = order(
            "DOOR-G02",
            "inspection",
            "Check the door after the complaint",
            tech_b,
            due_date=day(3),
            checklist=DOOR_CHECKS[:2],
        )
        move(w7, tech_b, start)
        report(w7, tech_b, "defect", "The lock cylinder turns heavily; the key gets stuck.")
        services.update_asset(fm, assets["WB-G01"].pk, 1, {"status": ServiceAsset.Status.OUT_OF_SERVICE.value})

    def report(self, passwords, fd, path) -> None:
        self.stdout.write(
            f"Service demo created: project “{PROJECT}”, {len(ASSETS)} assets, 7 work orders, 3 requests."
        )
        lines = ["Service demo accounts (synthetic; the passwords are shown only now):"]
        lines += [f"  {role:<17} {u:<22} {passwords[u]:<18} {who}" for role, u, who in ACCOUNTS]
        if fd is None:
            self.stdout.write("\n".join(lines))
            return
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        self.stdout.write(f"The accounts and their passwords were written to {path} (mode 600) and are not shown here.")

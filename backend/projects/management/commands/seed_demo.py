"""Optional demonstration data: a synthetic building, a project team, installation tasks and their materials.

Never runs on its own: it refuses unless ALLOW_DEMO_DATA=true is set for this command (the Compose `seed`
service in the `demo` profile does this; the default deployment never does). Everything goes through the
same services as the API: uploads, ingestion, membership rules, task creation and status changes with
their history, and for logistics an Excel import, requirements, reviews and stock movements (logistics/demo.py).

Accounts get random passwords, printed once. Re-running changes nothing unless --reset-passwords is given.
"""

from __future__ import annotations

import os
import secrets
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
from logistics import demo as logistics_demo
from logistics.integrity import verify
from projects import members, provenance
from projects.models import IfcModel, ModelVersion
from projects.services import add_version, create_project
from tasks import services as tasks
from tasks.models import Task

IFC_FILE = Path(settings.BASE_DIR) / "demo" / "demo-building.ifc"
PROJECT = "Riverside Clinic (demo)"
ACCOUNTS = [  # role, username, who
    ("owner", "demo.owner", "Owner: shares the project with the team"),
    ("manager", "demo.manager", "Site manager: creates and follows the tasks"),
    ("worker", "demo.electrician", "Worker: electrical installation"),
    ("worker", "demo.installer", "Worker: windows, doors, ventilation, plumbing"),
    ("logistics", "demo.logistics", "Logistics: materials, stock, deliveries"),
]

# element name, title, instructions, assignee (index into ACCOUNTS, or None), deadline in days from today,
# priority, then the status changes made by the assignee: (status, comment).
TASKS = [
    (
        "Main distribution board",
        "Install main distribution board",
        "Mount on the north wall, 400 mm above floor. Label all outgoing circuits.",
        2,
        -12,
        "high",
        [("in_progress", ""), ("completed", "Installed and labelled.")],
    ),
    (
        "Main distribution board",
        "Commission and test circuits",
        "Insulation resistance and RCD tests; record the results in the test sheet.",
        2,
        4,
        "high",
        [("in_progress", "Ground floor circuits tested, first floor next.")],
    ),
    (
        "Cable tray G",
        "Pull cables along the corridor tray, ground floor",
        "",
        2,
        -6,
        "normal",
        [("in_progress", ""), ("completed", "")],
    ),
    (
        "Cable tray 1",
        "Install cable tray, first floor corridor",
        "Fixings every 1.5 m.",
        2,
        6,
        "normal",
        [("in_progress", "")],
    ),
    ("Ceiling light G-01", "Mount ceiling light G-01", "", 2, 3, "normal", [("in_progress", "")]),
    ("Ceiling light G-02", "Mount ceiling light G-02", "", 2, 3, "normal", []),
    (
        "Socket outlet 1-01",
        "Install socket outlet 1-01",
        "Double socket, 300 mm above floor.",
        2,
        -1,
        "high",
        [("blocked", "Back boxes are missing in the partition; waiting for the drywall team.")],
    ),
    ("Light switch 1-01", "Fit two-gang light switch 1-01", "", 2, 12, "low", []),
    (
        "Window G-01",
        "Install window G-01",
        "Check the sill level before fixing.",
        3,
        -9,
        "normal",
        [("in_progress", ""), ("completed", "Installed and sealed.")],
    ),
    ("Window G-02", "Install window G-02", "", 3, -8, "normal", [("in_progress", ""), ("completed", "")]),
    (
        "Window 1-01",
        "Install window 1-01",
        "Scaffolding on the south side until Friday.",
        3,
        2,
        "high",
        [("in_progress", "")],
    ),
    ("Door G-01", "Hang door G-01", "Fire door EI 30: use the certified hinges.", 3, -2, "normal", []),
    (
        "Supply air diffuser 1-01",
        "Mount supply air diffuser 1-01",
        "",
        3,
        4,
        "normal",
        [("blocked", "The duct connection is not ready yet.")],
    ),
    ("Washbasin G-01", "Install washbasin G-01", "", 3, 14, "low", []),
    (
        "Corridor wall 1",
        "Fire-stop cable penetrations, corridor wall 1",
        "Assign once the cable tray is complete.",
        None,
        9,
        "high",
        [],
    ),
]


class Command(BaseCommand):
    help = "Create optional demonstration data (requires ALLOW_DEMO_DATA=true). Never part of a normal start."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset-passwords", action="store_true", help="Give the existing demo accounts new random passwords."
        )
        parser.add_argument(
            "--credentials-file",
            help="Write the account table (with the passwords) to this new file, mode 600, instead of printing it. "
            "Nothing secret is printed then: use this whenever the output is logged or filtered.",
        )

    def handle(self, *args, reset_passwords, credentials_file=None, **options):
        self.credentials_file = credentials_file
        if credentials_file and os.path.lexists(credentials_file):
            raise CommandError(f"Refusing to overwrite {credentials_file}: give a path that does not exist yet.")
        if not env_bool("ALLOW_DEMO_DATA", False):
            raise CommandError(
                "Refusing to create demo accounts: set ALLOW_DEMO_DATA=true for this command only "
                "(docker compose --profile demo run --rm seed)."
            )
        User = get_user_model()
        existing = User.objects.filter(username__in=[a[1] for a in ACCOUNTS])
        if existing.exists():
            if not reset_passwords:
                self.stdout.write("Demo data already exists; nothing changed. Use --reset-passwords for new passwords.")
                return
            passwords = {}
            for user in existing:
                passwords[user.username] = self.new_password()
                user.set_password(passwords[user.username])
                user.save(update_fields=["password"])
            self.report(passwords, "Demo passwords reset.")
            return
        # The synthetic upload and import below keep the project "synthetic_demo" (ADR-005). The assistant stays
        # disabled until an operator enables it: manage.py ai_policy --project "<name>" --mode local
        with provenance.trusted_seed():
            passwords = self.create()
        self.report(
            passwords,
            f"Demo data created: project “{PROJECT}”, 1 model, {len(TASKS)} tasks, "
            f"{len(logistics_demo.MATERIALS)} materials.",
        )

    @staticmethod
    def new_password() -> str:
        return secrets.token_urlsafe(12)

    def create(self) -> dict[str, str]:
        User = get_user_model()
        passwords = {username: self.new_password() for _, username, _ in ACCOUNTS}
        with transaction.atomic():
            users = [User.objects.create_user(username=u, password=passwords[u]) for _, u, _ in ACCOUNTS]
            owner, manager = users[0], users[1]
            project = create_project(
                owner, PROJECT, "Synthetic demonstration data (no real building or client).", synthetic_demo=True
            )
            for role, username, _ in ACCOUNTS[1:]:
                members.add_member(owner, project, username, role)
            model = IfcModel.objects.create(project=project, name="Architecture and MEP", created_by=manager)

        data = IFC_FILE.read_bytes()
        version, _ = add_version(model, manager, [data], IFC_FILE.name)
        version = ingest(version.pk)  # synchronous: the tasks need the extracted elements
        if version.status not in ModelVersion.USABLE:
            raise CommandError(f"The demo model could not be processed: {version.status} {version.error}")

        today = timezone.localdate()
        created = []
        for name, title, instructions, who, days, priority, changes in TASKS:
            snap = ElementSnapshot.objects.get(version=version, name=name)
            assignee = users[who] if who is not None else None
            task = tasks.create_task(
                manager,
                project,
                version_id=version.pk,
                global_id=snap.global_id,
                title=title,
                instructions=instructions,
                assignee_id=assignee.pk if assignee else None,
                deadline=today + timedelta(days=days),
                priority=priority,
            )
            created.append((task.pk, assignee, changes))
        # Materials while every task is still open; then the work the team reported.
        logistics_demo.seed(project, manager, users[4])
        for task_id, assignee, changes in created:
            for status, comment in changes:
                task = Task.objects.get(pk=task_id)
                tasks.change_status(assignee, task.pk, task.row_version, status, comment)
        assert Task.objects.filter(project=project).count() == len(TASKS)
        if problems := verify(project.pk):
            raise CommandError("Demo inventory inconsistent: " + "; ".join(problems))
        return passwords

    def report(self, passwords: dict[str, str], headline: str) -> None:
        lines = ["Demo accounts (synthetic; the passwords are shown only now):",
                 f"  {'ROLE':<9} {'USERNAME':<18} {'PASSWORD':<18} WHO"]  # fmt: skip
        for role, username, who in ACCOUNTS:
            if username in passwords:
                lines.append(f"  {role:<9} {username:<18} {passwords[username]:<18} {who}")
        self.stdout.write(headline)
        if not self.credentials_file:
            self.stdout.write("\n".join(lines))
            return
        # The file is created here (O_EXCL), readable by its owner only, before any secret is written to it.
        fd = os.open(self.credentials_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        users = ", ".join(u for _, u, _ in ACCOUNTS if u in passwords)
        self.stdout.write(f"Demo accounts: {users}. Their passwords were written to {self.credentials_file} "
                          "(mode 600) and are not shown here.")  # fmt: skip

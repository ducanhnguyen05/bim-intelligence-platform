"""The optional demonstration data: refused unless explicitly allowed, complete, and safe to re-run."""

import io
import re

import pytest
from django.contrib.auth import authenticate, get_user_model
from django.core.management import CommandError, call_command
from django.utils import timezone

from projects.management.commands.seed_demo import ACCOUNTS, PROJECT, TASKS
from projects.models import Project, ProjectMembership
from tasks.models import Task, TaskEvent

pytestmark = pytest.mark.django_db


@pytest.fixture
def storage(tmp_path, settings):
    settings.STORAGE_ROOT = tmp_path / "storage"


def run(*args) -> str:
    out = io.StringIO()
    call_command("seed_demo", *args, stdout=out)
    return out.getvalue()


def passwords(output: str) -> dict[str, str]:
    return dict(re.findall(r"^  (?:owner|manager|logistics|worker)\s+(\S+)\s+(\S+)", output, re.MULTILINE))


def test_refused_without_explicit_permission(monkeypatch, storage):
    monkeypatch.delenv("ALLOW_DEMO_DATA", raising=False)
    with pytest.raises(CommandError, match="ALLOW_DEMO_DATA"):
        run()
    monkeypatch.setenv("ALLOW_DEMO_DATA", "false")
    with pytest.raises(CommandError):
        run()
    assert not get_user_model().objects.filter(username__startswith="demo.").exists()


def test_creates_the_team_model_and_tasks(monkeypatch, storage):
    monkeypatch.setenv("ALLOW_DEMO_DATA", "true")
    output = run()
    creds = passwords(output)
    assert set(creds) == {a[1] for a in ACCOUNTS}
    for username, password in creds.items():
        assert authenticate(username=username, password=password) is not None

    project = Project.objects.get(name=PROJECT)
    roles = dict(ProjectMembership.objects.filter(project=project).values_list("user__username", "role"))
    assert roles == {username: role for role, username, _ in ACCOUNTS}
    model = project.ifc_models.get()
    assert model.current_version.status == "ready"
    assert model.current_version.snapshots.count() >= 58

    tasks = Task.objects.filter(project=project)
    assert tasks.count() == len(TASKS)
    assert set(tasks.values_list("status", flat=True)) == {"not_started", "in_progress", "blocked", "completed"}
    assert set(tasks.values_list("priority", flat=True)) == {"low", "normal", "high"}
    assert tasks.filter(assignee__isnull=True).count() == 1
    assignees = set(tasks.exclude(assignee=None).values_list("assignee__username", flat=True))
    assert assignees == {"demo.electrician", "demo.installer"}
    # Overdue and upcoming deadlines; an element with several tasks; history written by the workers.
    today = timezone.localdate()
    assert tasks.exclude(status="completed").filter(deadline__lt=today).exists()
    assert tasks.filter(deadline__gt=today).exists()
    assert tasks.values("bim_object").distinct().count() < tasks.count()
    assert TaskEvent.objects.filter(task__project=project, kind="status", actor__username="demo.electrician").exists()
    assert TaskEvent.objects.filter(task__project=project, kind="status", comment__contains="drywall").exists()

    # Re-running changes nothing; --reset-passwords gives new ones.
    assert "nothing changed" in run()
    assert Task.objects.filter(project__name=PROJECT).count() == len(TASKS)
    fresh = passwords(run("--reset-passwords"))
    assert set(fresh) == set(creds)
    assert all(fresh[u] != creds[u] for u in creds)
    assert authenticate(username="demo.manager", password=fresh["demo.manager"]) is not None
    assert authenticate(username="demo.manager", password=creds["demo.manager"]) is None


def test_credentials_file_keeps_passwords_out_of_the_output(monkeypatch, storage, tmp_path):
    """Regression (v0.5.0 CP1): a script filtered seed_demo's printed table with a pattern that missed its column
    layout, and three demo passwords reached a console log. With --credentials-file nothing secret is printed at
    all, so no filter is needed: the table goes to a new file readable by its owner only."""
    monkeypatch.setenv("ALLOW_DEMO_DATA", "true")
    created = tmp_path / "created.txt"
    output = run("--credentials-file", str(created))
    creds = passwords(created.read_text())
    assert set(creds) == {a[1] for a in ACCOUNTS}
    assert (created.stat().st_mode & 0o777) == 0o600
    assert not any(p in output for p in creds.values()) and "PASSWORD" not in output
    assert str(created) in output and "demo.manager" in output

    reset = tmp_path / "reset.txt"
    output = run("--reset-passwords", "--credentials-file", str(reset))
    fresh = passwords(reset.read_text())
    assert (reset.stat().st_mode & 0o777) == 0o600
    assert not any(p in output for p in [*creds.values(), *fresh.values()])
    assert authenticate(username="demo.manager", password=fresh["demo.manager"]) is not None

    # An existing file is never overwritten or widened, and nothing changes then.
    with pytest.raises(CommandError, match="Refusing to overwrite"):
        run("--reset-passwords", "--credentials-file", str(reset))
    assert authenticate(username="demo.manager", password=fresh["demo.manager"]) is not None


def test_logistics_demo_state(monkeypatch, storage):
    """The materials part of the demo: imported through the import service, every readiness state the walkthrough
    shows, and an inventory that reconciles with its ledger."""
    from logistics import readiness
    from logistics.demo import FILE_NAME, MATERIALS
    from logistics.integrity import verify
    from logistics.models import Delivery, DeliveryLine, Material, MaterialImport

    monkeypatch.setenv("ALLOW_DEMO_DATA", "true")
    run()
    project = Project.objects.get(name=PROJECT)
    assert verify(project.pk) == []
    imp = MaterialImport.objects.get(project=project)
    assert (imp.file_name, imp.status, imp.applied_by.username) == (FILE_NAME, "applied", "demo.logistics")
    assert Material.objects.filter(project=project).count() == len(MATERIALS)
    assert Delivery.objects.filter(project=project, source_import=imp).count() == 4

    states = dict(readiness.annotate(Task.objects.filter(project=project)).values_list("title", "readiness_state"))
    assert states["Hang door G-01"] == "not_defined"  # defined live in the walkthrough
    assert states["Install window 1-01"] == "ready"
    assert states["Mount ceiling light G-01"] == "ready"
    assert states["Mount ceiling light G-02"] == "not_ready"
    assert states["Install socket outlet 1-01"] == "not_ready"
    assert states["Install cable tray, first floor corridor"] == "partial"
    assert states["Commission and test circuits"] == "awaiting_review"
    assert states["Install main distribution board"] == "ready"  # issued, then completed

    hinges = DeliveryLine.objects.get(project=project, material__code="HINGE-EI30")
    assert (hinges.ordered_quantity, hinges.received_quantity) == (30, 20)
    handle = Material.objects.select_related("balance").get(project=project, code="HANDLE-01")
    assert handle.balance.on_hand == 0  # the door handle comes with the delivery expected in a few days
    # The competing ceiling lights: the one in stock is G-01's; G-02 is estimated from the incoming delivery.
    g02 = Task.objects.get(project=project, title="Mount ceiling light G-02").material_requirements.get()
    estimate = readiness.estimates(project.pk, [g02.material_id])[g02.pk]
    assert estimate["source"] == "incoming"
    # The completed tasks went through their materials before completion.
    assert TaskEvent.objects.filter(task__project=project, kind="materials", actor__username="demo.logistics").exists()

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
    return dict(re.findall(r"^  (?:owner|manager|worker)\s+(\S+)\s+(\S+)", output, re.MULTILINE))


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

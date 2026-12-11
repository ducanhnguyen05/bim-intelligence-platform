"""The service demo seed: separate from the original demo, refused by default, private credentials, safe removal."""

import stat

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command

from projects.models import Project, ProjectMembership
from projects.services import create_project
from service.management.commands.seed_service_demo import ACCOUNTS, PROJECT
from service.models import CompletionRecord, RecordAmendment, ServiceAsset, ServiceRequest, WorkOrder

pytestmark = pytest.mark.django_db
User = get_user_model()


@pytest.fixture(autouse=True)
def storage(tmp_path, settings):
    settings.STORAGE_ROOT = tmp_path / "storage"


@pytest.fixture
def allowed(monkeypatch):
    monkeypatch.setenv("ALLOW_DEMO_DATA", "true")


def test_it_refuses_unless_allowed(monkeypatch, capsys):
    monkeypatch.delenv("ALLOW_DEMO_DATA", raising=False)
    for args in ([], ["--remove"]):
        with pytest.raises(CommandError, match="ALLOW_DEMO_DATA"):
            call_command("seed_service_demo", *args)
    assert not User.objects.exists() and not Project.objects.exists()


def test_seed_repeat_and_remove(allowed, capsys, tmp_path):
    bystander = User.objects.create_user("bystander")
    other = create_project(bystander, PROJECT, "The same name, but somebody else's")
    path = tmp_path / "accounts.txt"
    call_command("seed_service_demo", "--credentials-file", str(path))
    out = capsys.readouterr().out
    text = path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    for _, username, _ in ACCOUNTS:
        password = next(line.split()[2] for line in text.splitlines() if f" {username} " in line)
        assert User.objects.get(username=username).check_password(password) and password not in out

    project = Project.objects.get(created_by__username="service.owner")
    assert (project.data_provenance, project.ai_mode) == ("synthetic_demo", "disabled")
    assert set(project.memberships.values_list("role", flat=True)) == set(ProjectMembership.Role.values)
    assert ServiceAsset.objects.filter(project=project).count() == 6
    # One order in every state a reviewer wants to see, and one request of each open kind.
    assert sorted(WorkOrder.objects.values_list("status", flat=True)) == [
        "awaiting_review", "blocked", "completed", "completed", "in_progress", "open", "open",
    ]  # fmt: skip
    assert sorted(ServiceRequest.objects.values_list("status", flat=True)) == [
        "accepted", "needs_clarification", "submitted",
    ]  # fmt: skip
    assert CompletionRecord.objects.filter(review="rejected").count() == 1 and RecordAmendment.objects.count() == 1

    call_command("seed_service_demo")
    assert "already exists" in capsys.readouterr().out and Project.objects.count() == 2

    call_command("seed_service_demo", "--remove")
    assert "Removed 1 project(s) and 8 account(s)" in capsys.readouterr().out
    assert list(Project.objects.all()) == [other] and list(User.objects.all()) == [bystander]
    assert not ServiceAsset.objects.exists()


def test_it_never_overwrites_a_file_and_never_removes_a_shared_account(allowed, capsys, tmp_path):
    path = tmp_path / "taken.txt"
    path.write_text("keep")
    with pytest.raises(CommandError, match="Refusing to overwrite"):
        call_command("seed_service_demo", "--credentials-file", str(path))
    assert path.read_text() == "keep" and not User.objects.exists()

    create_project(User.objects.create_user("service.owner"), "Real work")
    with pytest.raises(CommandError, match="Nothing removed"):
        call_command("seed_service_demo", "--remove")
    assert Project.objects.filter(name="Real work").exists()

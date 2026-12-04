"""Project AI policy (ADR-005): private by default, disabled by default, one-way taint, operator-only changes."""

from __future__ import annotations

import io

import pytest
from django.core.management import CommandError, call_command
from django.db import DatabaseError, IntegrityError, transaction
from django.test import Client

from assistant import policy, providers
from assistant.providers.fake import FAKE_LABEL, DemoProvider
from logistics import importer
from projects import provenance
from projects.models import Project
from projects.services import add_version, create_project

from .ifc_edits import demo_bytes
from .test_logistics_import import workbook

pytestmark = pytest.mark.django_db


@pytest.fixture
def synthetic(alice, tmp_path, settings):
    settings.STORAGE_ROOT = tmp_path / "storage"
    with provenance.trusted_seed():
        p = create_project(alice, "Synthetic", synthetic_demo=True)
    Project.objects.filter(pk=p.pk).update(ai_mode=Project.AiMode.LOCAL)
    p.refresh_from_db()
    return p


def test_new_projects_are_private_and_the_assistant_is_off(alice):
    p = create_project(alice, "Customer site")
    assert (p.data_provenance, p.ai_mode) == ("private", "disabled")


def test_only_the_trusted_seed_can_create_a_synthetic_project(alice):
    with pytest.raises(RuntimeError, match="Only the demo seed"):
        create_project(alice, "Pretend demo", synthetic_demo=True)
    assert not Project.objects.filter(name="Pretend demo").exists()


def test_the_api_neither_shows_nor_accepts_the_policy_fields(alice):
    client = Client()
    client.force_login(alice)
    r = client.post("/api/projects/", {"name": "X", "ai_mode": "local", "data_provenance": "synthetic_demo"},
                    content_type="application/json")  # fmt: skip
    assert r.status_code == 201
    assert "ai_mode" not in r.json() and "data_provenance" not in r.json()
    pid = r.json()["id"]
    client.patch(f"/api/projects/{pid}/", {"ai_mode": "local"}, content_type="application/json")
    p = Project.objects.get(pk=pid)
    assert (p.data_provenance, p.ai_mode) == ("private", "disabled")


def test_an_upload_taints_a_synthetic_project(synthetic, alice):
    model = synthetic.ifc_models.create(name="Arch", created_by=alice)
    add_version(model, alice, [demo_bytes()], "house.ifc")
    synthetic.refresh_from_db()
    assert (synthetic.data_provenance, synthetic.ai_mode) == ("private", "disabled")


def test_an_excel_import_taints_a_synthetic_project(synthetic, alice):
    preview = importer.create_preview(alice, synthetic, workbook(materials=[["M-1", "Thing", "pcs"]]), "m.xlsx")
    importer.confirm(alice, preview.pk, preview.digest)
    synthetic.refresh_from_db()
    assert (synthetic.data_provenance, synthetic.ai_mode) == ("private", "disabled")


def test_the_trusted_seed_does_not_taint(synthetic, alice):
    model = synthetic.ifc_models.create(name="Arch", created_by=alice)
    with provenance.trusted_seed():
        add_version(model, alice, [demo_bytes()], "house.ifc")
    synthetic.refresh_from_db()
    assert synthetic.data_provenance == "synthetic_demo"


def test_the_database_refuses_to_make_a_private_project_synthetic(alice):
    p = create_project(alice, "Customer site")
    with pytest.raises(DatabaseError), transaction.atomic():
        Project.objects.filter(pk=p.pk).update(data_provenance=Project.Provenance.SYNTHETIC_DEMO)
    with pytest.raises(IntegrityError), transaction.atomic():
        Project.objects.filter(pk=p.pk).update(ai_mode="hosted")
    with pytest.raises(IntegrityError), transaction.atomic():
        Project.objects.filter(pk=p.pk).update(data_provenance="public")


def run_policy(*args) -> str:
    out = io.StringIO()
    call_command("ai_policy", *args, stdout=out)
    return out.getvalue()


def test_ai_policy_needs_explicit_approval_for_private_projects(alice, synthetic):
    private = create_project(alice, "Customer site")
    with pytest.raises(CommandError, match="--approve-private-local"):
        run_policy("--project", "Customer site", "--mode", "local")
    private.refresh_from_db()
    assert private.ai_mode == "disabled"
    assert "ai_mode: local" in run_policy("--project", str(private.pk), "--mode", "local", "--approve-private-local")
    assert "ai_mode: disabled" in run_policy("--project", "Customer site", "--mode", "disabled")
    Project.objects.filter(pk=synthetic.pk).update(ai_mode="disabled")
    assert "ai_mode: local" in run_policy("--project", "Synthetic", "--mode", "local")  # synthetic: no approval needed
    assert "data_provenance: synthetic_demo" in run_policy("--project", "Synthetic")


def test_ai_policy_refuses_unknown_and_ambiguous_projects(alice):
    create_project(alice, "Twin")
    create_project(alice, "Twin")
    with pytest.raises(CommandError, match="More than one"):
        run_policy("--project", "Twin")
    with pytest.raises(CommandError, match="No project"):
        run_policy("--project", "Nothing")


def test_every_switch_must_allow_the_assistant(synthetic, settings):
    settings.AI_ENABLED, settings.AI_PROVIDER = True, "fake"
    assert policy.decide(synthetic).enabled
    settings.AI_ENABLED = False
    assert not policy.decide(synthetic).enabled
    settings.AI_ENABLED, settings.AI_PROVIDER = True, "disabled"
    assert not policy.decide(synthetic).enabled
    settings.AI_PROVIDER = "fake"
    Project.objects.filter(pk=synthetic.pk).update(ai_mode="disabled")
    synthetic.refresh_from_db()
    assert not policy.decide(synthetic).enabled


def test_a_test_provider_override_cannot_bypass_the_global_switch(synthetic, settings):
    settings.AI_ENABLED, settings.AI_PROVIDER = False, "fake"
    providers.install_for_tests(DemoProvider())
    try:
        assert providers.configured() is None
        assert not policy.decide(synthetic).enabled
    finally:
        providers.install_for_tests(None)


def test_the_scripted_provider_never_passes_for_ai(settings):
    settings.AI_ENABLED, settings.AI_PROVIDER = True, "fake"
    p = providers.configured()
    assert p.info.is_ai is False and p.info.label == FAKE_LABEL and "not AI" in p.info.label


def test_the_local_provider_is_labelled_as_a_local_model(settings):
    settings.AI_ENABLED, settings.AI_PROVIDER = True, "local"
    p = providers.configured()
    assert p.info.is_ai is True and p.info.name == "local" and p.info.label.startswith("Local model")

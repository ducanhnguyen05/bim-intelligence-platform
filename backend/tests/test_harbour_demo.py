"""Harbour Workshop (v0.6.0 CP2): the generated models are deterministic and valid, and the integrated demo seed is
separate, repeatable, private about its passwords and covers every state of the due list."""

from __future__ import annotations

import importlib.util
import json
import stat

import ifcopenshell
import ifcopenshell.validate
import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command

from bim.ifc_extract import extract
from bim.models import BimObject
from projects.models import IfcModel, Project, ProjectMembership
from service import read
from service.management.commands.seed_harbour_demo import ACCOUNTS, MODEL_FILES, PROJECT, guid
from service.models import MaintenancePlan, SchedulerState, ServiceAsset, WorkOrder
from tasks.models import Task

from .conftest import REPO

User = get_user_model()
GENERATOR = REPO / "tools/fixtures/make_harbour_workshop.py"


def generator():
    spec = importlib.util.spec_from_file_location("make_harbour_workshop", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- the models ----------------------------------------------------------------------------------------------------


def test_the_committed_models_are_what_the_generator_makes(tmp_path):
    gen = generator()
    gen.main(tmp_path)
    for path in MODEL_FILES:
        assert (tmp_path / path.name).read_bytes() == path.read_bytes(), path.name
    manifest = (REPO / "backend/demo/harbour-workshop.manifest.json").read_text()
    assert (tmp_path / "harbour-workshop.manifest.json").read_text() == manifest


def test_the_models_are_valid_ifc4_and_tell_the_story():
    found = {}
    for path in MODEL_FILES:
        f = ifcopenshell.open(str(path))
        log = ifcopenshell.validate.json_logger()
        ifcopenshell.validate.validate(f, log, express_rules=False)
        assert f.schema == "IFC4" and log.statements == [], path.name
        found[path.name[-6:-4]] = {e.GlobalId: e.is_a() for e in f.by_type("IfcElement")}
    v1, v2, v3 = found["v1"], found["v2"], found["v3"]
    assert guid("SD-02") in v1 and guid("SD-02") not in v2 and guid("SD-02") in v3
    assert (v1[guid("EL-02")], v2[guid("EL-02")], v3[guid("EL-02")]) == ("IfcLightFixture", "IfcLamp",
                                                                          "IfcLightFixture")  # fmt: skip
    assert set(v1) - {guid("SD-02")} == set(v2) and set(v1) == set(v3)
    classes = {(e.is_a(), e.PredefinedType) for e in ifcopenshell.open(str(MODEL_FILES[0])).by_type("IfcElement")}
    for wanted in (("IfcUnitaryEquipment", "AIRHANDLER"), ("IfcFilter", "AIRPARTICLEFILTER"), ("IfcPump", "CIRCULATOR"),
                   ("IfcElectricDistributionBoard", "DISTRIBUTIONBOARD"), ("IfcLightFixture", "SECURITYLIGHTING"),
                   ("IfcSensor", "SMOKESENSOR"), ("IfcDoor", "DOOR"), ("IfcWindow", "WINDOW")):  # fmt: skip
        assert wanted in classes


def test_the_extractor_reads_every_version():
    for path in MODEL_FILES:
        result = extract(path)
        assert len(result.records) >= 30 and not [w for w in result.warnings if w["code"] == "element_failed"]


def test_the_invalid_variant_exists_only_for_tests(tmp_path):
    gen = generator()
    data = gen.model_bytes("duplicate", tmp_path)
    ids = [e.GlobalId for e in ifcopenshell.file.from_string(data.decode()).by_type("IfcElement")]
    assert ids.count(guid("SD-01")) == 2
    assert not any("duplicate" in p.name for p in MODEL_FILES[0].parent.iterdir())


def test_the_manifest_names_the_equipment_for_later_checkpoints():
    manifest = json.loads((REPO / "backend/demo/harbour-workshop.manifest.json").read_text())
    codes = {e["code"]: e for e in manifest["equipment"]}
    assert codes["AHU-01"]["ifc_class"] == "IFCUNITARYEQUIPMENT" and codes["AHU-01"]["global_id"] == guid("AHU-01")
    assert all("Synthetic" in e["manufacturer"] for e in codes.values())


# --- the seed ------------------------------------------------------------------------------------------------------


@pytest.fixture
def seeded(db, tmp_path, settings, monkeypatch, capsys):
    settings.STORAGE_ROOT = tmp_path / "storage"
    monkeypatch.setenv("ALLOW_DEMO_DATA", "true")
    path = tmp_path / "harbour-accounts.txt"
    call_command("seed_harbour_demo", "--credentials-file", str(path))
    return path, capsys.readouterr().out


@pytest.mark.django_db
def test_it_refuses_unless_allowed(monkeypatch):
    monkeypatch.delenv("ALLOW_DEMO_DATA", raising=False)
    with pytest.raises(CommandError, match="ALLOW_DEMO_DATA"):
        call_command("seed_harbour_demo")
    assert not Project.objects.exists()


@pytest.mark.django_db
def test_the_seed_covers_every_state_and_keeps_passwords_private(seeded, capsys):
    path, out = seeded
    text = path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    for _, username, _ in ACCOUNTS:
        password = next(line.split()[2] for line in text.splitlines() if f" {username} " in line)
        assert User.objects.get(username=username).check_password(password) and password not in out
    project = Project.objects.get(name=PROJECT)
    assert (project.data_provenance, project.ai_mode) == ("synthetic_demo", "disabled")
    assert set(project.memberships.values_list("role", flat=True)) == set(ProjectMembership.Role.values)
    model = IfcModel.objects.get(project=project)
    assert list(model.versions.order_by("number").values_list("status", flat=True)) == [
        "ready",
        "ready_with_warnings",
        "ready_with_warnings",
    ]  # the removal and the class changes are reported
    assert model.current_version.number == 3
    # the location story: SD-02 back but held, EL-02's identity for an owner or manager to review
    assets = {a.code: a for a in read.asset_rows(ServiceAsset.objects.filter(project=project))}
    from service import policy

    assert policy.location(assets["SD-02"])["reason"] == "element_reappeared"
    assert policy.location(assets["EL-02"])["reason"] == "element_needs_review"
    assert BimObject.objects.get(model=model, global_id=guid("EL-02")).needs_review
    # every colour of the service overlay is on the building, and the uncertain ones are only listed
    owner = User.objects.get(username="harbour.owner")
    shown = read.overlay(owner, project, "owner", model.current_version)
    assert {e["state"] for e in shown["elements"]} == set(read.OVERLAY_STATES)
    assert {u["code"] for u in shown["uncertain"]} == {"SD-02", "EL-02"}
    assert "WIN-G-01" not in {e["code"] for e in shown["elements"]}  # retired
    # every group of the due list has something in it
    due = read.due_list(project)
    assert all(due["counts"][f] for f in read.DUE_FLAGS), due["counts"]
    states = dict(MaintenancePlan.objects.filter(project=project).values_list("title", "state"))
    assert states["Window seal check"] in ("paused", "retired")
    assert set(MaintenancePlan.objects.filter(project=project).values_list("state", flat=True)) == {
        "enabled", "paused", "retired"}  # fmt: skip
    statuses = set(WorkOrder.objects.filter(project=project).values_list("status", flat=True))
    assert statuses >= {"open", "in_progress", "blocked", "awaiting_review", "completed", "cancelled"}
    assert SchedulerState.objects.get().source == "seed"
    assert set(Task.objects.filter(project=project).values_list("status", flat=True)) == {
        "not_started", "in_progress", "blocked", "completed"}  # fmt: skip
    # running it again changes nothing; --remove takes exactly what it made
    call_command("seed_harbour_demo")
    assert "already exists" in capsys.readouterr().out and Project.objects.filter(name=PROJECT).count() == 1
    bystander = User.objects.create_user("bystander")
    call_command("seed_harbour_demo", "--remove")
    assert not Project.objects.filter(name=PROJECT).exists()
    assert not User.objects.filter(username__startswith="harbour.").exists() and User.objects.filter(
        pk=bystander.pk).exists()  # fmt: skip

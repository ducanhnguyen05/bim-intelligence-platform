"""Ingestion in-process: success, revisions, idempotency, ordering and failure handling."""

import pytest
from django.db.models import Count

from bim.ifc_extract import EXTRACTOR_VERSION
from bim.ingest import ingest
from bim.models import BimObject, ElementSnapshot
from projects.models import IfcModel, ModelVersion
from projects.services import add_version
from projects.storage import absolute_path

from .ifc_edits import (
    COLUMN,
    EXPECTED,
    MINIMAL_IFC4,
    NEW_COLUMN,
    WALL_EAST,
    WALL_SOUTH,
    demo_bytes,
    revised_demo,
    truncated_demo,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def storage(tmp_path, settings):
    settings.STORAGE_ROOT = tmp_path / "storage"


def upload(model, user, data: bytes, name="model.ifc"):
    version, _ = add_version(model, user, [data], name)
    return version


def anchor(model, gid) -> BimObject:
    return BimObject.objects.select_related("first_version", "last_seen_version").get(model=model, global_id=gid)


def snap(version, gid) -> ElementSnapshot:
    return ElementSnapshot.objects.get(version=version, global_id=gid)


def test_first_upload_creates_snapshots_and_active_objects(ifc_model, alice):
    v = ingest(upload(ifc_model, alice, demo_bytes()).pk)
    assert v.status == ModelVersion.Status.READY
    assert (v.ifc_schema, v.length_unit_scale, v.extractor_version) == ("IFC4", 1.0, EXTRACTOR_VERSION)
    assert v.ifcopenshell_version and v.finished_at and v.error is None and v.warnings == []
    assert v.stats["elements"] == 7 and v.stats["objects"] == {"new": 11, "removed": 0, "became_current": True}
    assert ElementSnapshot.objects.filter(version=v).count() == 11
    assert BimObject.objects.filter(model=ifc_model, status="active").count() == 11
    ifc_model.refresh_from_db()
    assert ifc_model.current_version_id == v.pk


def test_stored_values_match_the_golden_file(ifc_model, alice):
    v = ingest(upload(ifc_model, alice, demo_bytes()).pk)
    for exp in EXPECTED["elements"]:
        s = snap(v, exp["globalId"])
        assert (s.ifc_class, s.name, s.description, s.container_name) == (
            exp["ifcClass"],
            exp["name"],
            exp["description"],
            exp["container"],
        )
        assert s.psets == exp["psets_instance"]
        assert s.type_psets == exp["psets_type"]
        assert s.qtos == exp["qtos_instance"]
        assert s.bim_object.global_id == exp["globalId"]


def test_revision_moves_anchors_forward_and_keeps_history(ifc_model, alice, tmp_path):
    v1 = ingest(upload(ifc_model, alice, demo_bytes()).pk)
    v2 = ingest(upload(ifc_model, alice, revised_demo(tmp_path)).pk)
    assert v2.status == ModelVersion.Status.READY
    assert v2.stats["objects"] == {"new": 1, "removed": 1, "became_current": True}

    east = anchor(ifc_model, WALL_EAST)
    assert (east.status, east.last_seen_version_id) == ("removed", v1.pk)
    new_col = anchor(ifc_model, NEW_COLUMN)
    assert (new_col.status, new_col.first_version_id) == ("active", v2.pk)
    south = anchor(ifc_model, WALL_SOUTH)
    assert (south.status, south.first_version_id, south.last_seen_version_id) == ("active", v1.pk, v2.pk)

    # Each version keeps exactly what its file said
    assert snap(v1, WALL_SOUTH).psets["Pset_WallCommon"]["Reference"] == "W-01"
    assert snap(v2, WALL_SOUTH).psets["Pset_WallCommon"]["Reference"] == "W-01-rev"
    assert snap(v1, WALL_SOUTH).bim_object_id == snap(v2, WALL_SOUTH).bim_object_id
    assert not ElementSnapshot.objects.filter(version=v2, global_id=WALL_EAST).exists()
    ifc_model.refresh_from_db()
    assert ifc_model.current_version_id == v2.pk


def test_reuploading_an_identical_file_creates_nothing(ifc_model, alice, tmp_path):
    v1 = ingest(upload(ifc_model, alice, demo_bytes()).pk)
    v2 = ingest(upload(ifc_model, alice, revised_demo(tmp_path)).pk)
    counts = (ModelVersion.objects.count(), BimObject.objects.count(), ElementSnapshot.objects.count())
    again, created = add_version(ifc_model, alice, [demo_bytes()], "again.ifc")
    assert (again.pk, created) == (v1.pk, False)
    assert (ModelVersion.objects.count(), BimObject.objects.count(), ElementSnapshot.objects.count()) == counts
    ifc_model.refresh_from_db()
    assert ifc_model.current_version_id == v2.pk  # an older identical upload does not become current again


def test_a_version_finishing_late_does_not_replace_a_newer_current_version(ifc_model, alice, tmp_path):
    v1 = upload(ifc_model, alice, demo_bytes())
    v2 = upload(ifc_model, alice, revised_demo(tmp_path))
    ingest(v2.pk)
    v1 = ingest(v1.pk)
    assert v1.status == ModelVersion.Status.READY and v1.stats["objects"]["became_current"] is False
    ifc_model.refresh_from_db()
    assert ifc_model.current_version_id == v2.pk
    east = anchor(ifc_model, WALL_EAST)  # only in v1: kept, but not active
    assert (east.status, east.first_version_id, east.last_seen_version_id) == ("removed", v1.pk, v1.pk)
    assert anchor(ifc_model, COLUMN).last_seen_version_id == v2.pk
    assert anchor(ifc_model, NEW_COLUMN).status == "active"


def test_same_global_ids_in_two_models_get_separate_anchors(project, ifc_model, alice):
    other = IfcModel.objects.create(project=project, name="Copy", created_by=alice)
    ingest(upload(ifc_model, alice, demo_bytes()).pk)
    ingest(upload(other, alice, demo_bytes()).pk)
    per_gid = BimObject.objects.filter(global_id=WALL_SOUTH).aggregate(n=Count("id"))["n"]
    assert per_gid == 2


def test_a_mostly_empty_revision_warns_about_regenerated_global_ids(ifc_model, alice):
    ingest(upload(ifc_model, alice, demo_bytes()).pk)
    v2 = ingest(upload(ifc_model, alice, MINIMAL_IFC4).pk)
    assert v2.status == ModelVersion.Status.READY_WITH_WARNINGS
    assert {w["code"] for w in v2.warnings} == {"possible_global_id_regeneration", "no_elements"}
    assert BimObject.objects.filter(model=ifc_model, status="active").count() == 0
    assert BimObject.objects.filter(model=ifc_model).count() == 11  # nothing deleted


def test_a_truncated_file_fails_and_changes_nothing(ifc_model, alice):
    v1 = ingest(upload(ifc_model, alice, demo_bytes()).pk)
    bad = ingest(upload(ifc_model, alice, truncated_demo()).pk)
    assert bad.status == ModelVersion.Status.FAILED
    assert (bad.error["stage"], bad.error["code"]) == ("open", "truncated")
    assert not ElementSnapshot.objects.filter(version=bad).exists()
    assert absolute_path(bad.file).exists()  # the original upload is kept
    ifc_model.refresh_from_db()
    assert ifc_model.current_version_id == v1.pk


def test_a_failure_while_storing_rolls_everything_back(ifc_model, alice, monkeypatch):
    v = upload(ifc_model, alice, demo_bytes())

    def explode(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(ElementSnapshot.objects, "bulk_create", explode)
    v = ingest(v.pk)
    assert v.status == ModelVersion.Status.FAILED
    assert v.error == {"stage": "store", "code": "store_failed", "message": "The extracted data could not be saved."}
    assert BimObject.objects.count() == 0  # anchors were created before the failure, then rolled back
    assert ElementSnapshot.objects.count() == 0
    ifc_model.refresh_from_db()
    assert ifc_model.current_version_id is None


def test_a_missing_stored_file_is_reported(ifc_model, alice):
    v = upload(ifc_model, alice, demo_bytes())
    path = absolute_path(v.file)
    path.chmod(0o640)
    path.unlink()
    v = ingest(v.pk)
    assert (v.status, v.error["code"]) == ("failed", "file_missing")

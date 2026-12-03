import pytest
from django.contrib import admin
from django.contrib.auth.models import AnonymousUser
from django.db import IntegrityError, transaction
from django.test import RequestFactory

from bim.models import BimObject, ElementSnapshot
from projects.models import IfcModel, ModelVersion, Project


def snapshot(version, bim_object, **kw):
    fields = {
        "global_id": bim_object.global_id,
        "step_id": 1,
        "ifc_class": "IFCWALL",
        "has_body": True,
        "is_opening": False,
        "is_spatial": False,
    }
    return ElementSnapshot.objects.create(version=version, bim_object=bim_object, **(fields | kw))


@pytest.fixture
def anchored(ifc_model, make_version):
    v = make_version(ifc_model)
    obj = BimObject.objects.create(
        model=ifc_model, global_id="2JQO_WuGUb7Ug_dee0UOl7", ifc_class="IFCWALL", first_version=v, last_seen_version=v
    )
    return v, obj


def test_projects_are_visible_only_through_membership(project, alice, bob):
    assert list(Project.objects.visible_to(alice)) == [project]
    assert list(Project.objects.visible_to(bob)) == []
    assert list(Project.objects.visible_to(AnonymousUser())) == []
    assert list(Project.objects.visible_to(None)) == []


def test_bim_object_is_unique_per_model_and_global_id(anchored, ifc_model):
    v, obj = anchored
    with pytest.raises(IntegrityError), transaction.atomic():
        BimObject.objects.create(
            model=ifc_model, global_id=obj.global_id, ifc_class="IFCWALL", first_version=v, last_seen_version=v
        )


def test_same_global_id_in_another_model_is_a_different_object(anchored, project, alice, make_version):
    _, obj = anchored
    other = IfcModel.objects.create(project=project, name="Structure", created_by=alice)
    v2 = make_version(other, sha="b" * 64)
    twin = BimObject.objects.create(
        model=other, global_id=obj.global_id, ifc_class="IFCWALL", first_version=v2, last_seen_version=v2
    )
    assert twin.id != obj.id


def test_one_snapshot_per_version_and_global_id(anchored):
    v, obj = anchored
    snapshot(v, obj)
    with pytest.raises(IntegrityError), transaction.atomic():
        snapshot(v, obj, step_id=2)


def test_same_file_cannot_be_two_versions_of_one_model(ifc_model, make_version):
    make_version(ifc_model, number=1)
    with pytest.raises(IntegrityError), transaction.atomic():
        make_version(ifc_model, number=2)


def test_snapshots_cannot_be_updated_even_with_raw_sql(anchored):
    v, obj = anchored
    s = snapshot(v, obj, name="Wall South")
    with pytest.raises(IntegrityError, match="immutable"), transaction.atomic():
        ElementSnapshot.objects.filter(pk=s.pk).update(name="tampered")
    s.refresh_from_db()
    assert s.name == "Wall South"


def test_deleting_a_project_removes_its_models_versions_objects_and_snapshots(anchored, project):
    v, obj = anchored
    snapshot(v, obj)
    project.delete()
    assert not IfcModel.objects.exists()
    assert not ModelVersion.objects.exists()
    assert not BimObject.objects.exists()
    assert not ElementSnapshot.objects.exists()


@pytest.mark.parametrize("model", [ModelVersion, BimObject, ElementSnapshot])
def test_pipeline_data_is_read_only_in_the_admin(model, alice):
    alice.is_staff = alice.is_superuser = True
    request = RequestFactory().get("/admin/")
    request.user = alice
    model_admin = admin.site._registry[model]
    assert not model_admin.has_add_permission(request)
    assert not model_admin.has_change_permission(request)
    assert not model_admin.has_delete_permission(request)

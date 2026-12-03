from pathlib import Path

import pytest
from django.contrib.auth import get_user_model

from projects.models import IfcModel, ModelVersion, Project, ProjectMembership, StoredFile

REPO = Path(__file__).resolve().parents[2]
DEMO_IFC = REPO / "apps/viewer/tests/fixtures/demo-house.ifc"
PASSWORD = "correct-horse-battery-staple"


@pytest.fixture
def make_user(db):
    def make(username="alice"):
        return get_user_model().objects.create_user(username=username, password=PASSWORD)

    return make


@pytest.fixture
def alice(make_user):
    return make_user("alice")


@pytest.fixture
def bob(make_user):
    return make_user("bob")


@pytest.fixture
def make_project(db):
    def make(owner, name="Demo project"):
        p = Project.objects.create(name=name, created_by=owner)
        ProjectMembership.objects.create(project=p, user=owner, role=ProjectMembership.Role.OWNER)
        return p

    return make


@pytest.fixture
def project(make_project, alice):
    return make_project(alice)


@pytest.fixture
def ifc_model(project, alice):
    return IfcModel.objects.create(project=project, name="Architecture", created_by=alice)


@pytest.fixture
def make_version(db):
    def make(model, sha="a" * 64, number=1, **kw):
        f, _ = StoredFile.objects.get_or_create(
            sha256=sha, defaults={"size_bytes": 1, "path": f"ifc/{sha[:2]}/{sha}.ifc"}
        )
        return ModelVersion.objects.create(model=model, number=number, file=f, original_filename="x.ifc", **kw)

    return make

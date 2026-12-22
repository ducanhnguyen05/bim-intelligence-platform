from pathlib import Path
from types import SimpleNamespace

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


@pytest.fixture
def site(tmp_path, settings, project, ifc_model, alice, make_user):
    """A project with an owner (alice), a manager (maria), two workers (wendy, walt), a viewer (carol) and the
    demo house ingested as version 1."""
    from bim.ingest import ingest

    from .test_review_findings import upload

    settings.STORAGE_ROOT = tmp_path / "storage"
    people = {"owner": alice}
    roles = (("maria", "manager"), ("wendy", "worker"), ("walt", "worker"), ("carol", "viewer"))
    for name, role in roles:
        people[name] = make_user(name)
        ProjectMembership.objects.create(project=project, user=people[name], role=role)
    v1 = ingest(upload(ifc_model, alice, DEMO_IFC.read_bytes()).pk)
    return SimpleNamespace(project=project, model=ifc_model, v1=v1, tmp=tmp_path, **people)


@pytest.fixture
def lx(site, make_user):
    """site + a logistics member (lena), 4 hinges (pcs) and 100.5 m of cable in stock (logistics_helpers)."""
    from .logistics_helpers import stocked_site

    return stocked_site(site, make_user)


@pytest.fixture
def sv(site, make_user):
    """site + facility managers (fiona, frank), technicians (tess, theo) and a registered asset (service_helpers)."""
    from .service_helpers import service_site

    return service_site(site, make_user)


@pytest.fixture
def dv(sv, settings, make_user):
    """sv + a logistics member (lena), with document storage under the test's own STORAGE_ROOT and the disk guards off
    (they are tested with their own settings). All seven roles: owner, maria (manager), wendy (worker), carol
    (viewer), lena (logistics), fiona and frank (facility managers), tess and theo (technicians)."""
    settings.DOCUMENT_MIN_FREE_STORAGE_BYTES = 0
    settings.DOCUMENT_DB_DISK_PATH = ""
    sv.lena = make_user("lena")
    ProjectMembership.objects.create(project=sv.project, user=sv.lena, role=ProjectMembership.Role.LOGISTICS)
    return sv

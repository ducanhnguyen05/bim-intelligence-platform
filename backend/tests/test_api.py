"""API behaviour: authentication with CSRF, uploads, version status, element data, downloads."""

from urllib.parse import quote

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client

from bim.ingest import ingest
from projects.models import ModelVersion, StoredFile
from projects.storage import absolute_path

from .conftest import PASSWORD
from .ifc_edits import MINIMAL_IFC4, WALL_SOUTH, demo_bytes, revised_demo, truncated_demo

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def storage(tmp_path, settings):
    settings.STORAGE_ROOT = tmp_path / "storage"


@pytest.fixture
def client(alice):
    c = Client()
    c.force_login(alice)
    return c


def upload(client, model, data, name="house.ifc"):
    """The viewer's upload: the raw file as the request body, its name in X-File-Name."""
    return client.post(
        f"/api/models/{model.pk}/versions/",
        data,
        content_type="application/octet-stream",
        headers={"X-File-Name": quote(name)},
    )


@pytest.fixture
def ready(client, ifc_model):
    r = upload(client, ifc_model, demo_bytes())
    return ingest(r.json()["id"])


# --- authentication ---------------------------------------------------------------------------


def test_login_requires_a_csrf_token_and_starts_a_session(alice):
    c = Client(enforce_csrf_checks=True)
    assert c.get("/api/auth/me").json()["authenticated"] is False
    creds = {"username": "alice", "password": PASSWORD}
    assert c.post("/api/auth/login", creds, content_type="application/json").status_code == 403
    token = c.get("/api/auth/csrf").json()["csrfToken"]
    r = c.post("/api/auth/login", creds, content_type="application/json", headers={"X-CSRFToken": token})
    assert r.status_code == 200 and r.json()["username"] == "alice"
    assert c.get("/api/auth/me").json()["authenticated"] is True
    token = c.cookies["csrftoken"].value  # rotated on login
    assert (
        c.post("/api/auth/logout", content_type="application/json", headers={"X-CSRFToken": token}).status_code == 204
    )
    assert c.get("/api/projects/").status_code == 401


def test_wrong_password_is_rejected(alice):
    r = Client().post("/api/auth/login", {"username": "alice", "password": "nope"}, content_type="application/json")
    assert r.status_code == 400 and "password" in r.json()["detail"]


def test_registration_is_off_unless_enabled(settings):
    settings.ALLOW_SIGNUP = False
    body = {"username": "dana", "password": "a-long-enough-passphrase"}
    assert Client().post("/api/auth/register", body, content_type="application/json").status_code == 404


def test_registration_validates_and_signs_in(settings, alice):
    settings.ALLOW_SIGNUP = True
    c = Client()
    weak = c.post("/api/auth/register", {"username": "dana", "password": "123"}, content_type="application/json")
    assert weak.status_code == 400
    taken = c.post(
        "/api/auth/register",
        {"username": "alice", "password": "a-long-enough-passphrase"},
        content_type="application/json",
    )
    assert taken.status_code == 400
    ok = c.post(
        "/api/auth/register",
        {"username": "dana", "password": "a-long-enough-passphrase"},
        content_type="application/json",
    )
    assert ok.status_code == 201 and c.get("/api/auth/me").json()["username"] == "dana"


# --- projects and uploads -------------------------------------------------------------------


def test_creating_a_project_makes_the_caller_owner(client):
    r = client.post("/api/projects/", {"name": "  Office  "}, content_type="application/json")
    assert r.status_code == 201
    assert (r.json()["name"], r.json()["role"], r.json()["model_count"]) == ("Office", "owner", 0)
    assert client.post("/api/projects/", {"name": ""}, content_type="application/json").status_code == 400


def test_duplicate_model_names_are_rejected(client, project, ifc_model):
    r = client.post(f"/api/projects/{project.pk}/models/", {"name": ifc_model.name}, content_type="application/json")
    assert r.status_code == 400


def test_upload_queues_a_version_and_identical_uploads_return_it(client, ifc_model):
    first = upload(client, ifc_model, demo_bytes())
    assert first.status_code == 201
    body = first.json()
    assert (body["status"], body["number"], body["ifc_schema"], body["original_filename"]) == (
        "queued",
        1,
        "IFC4",
        "house.ifc",
    )
    again = upload(client, ifc_model, demo_bytes(), "copy.ifc")
    assert again.status_code == 200 and again.json()["id"] == body["id"]
    assert ModelVersion.objects.count() == 1


@pytest.mark.parametrize(
    ("data", "status", "code"),
    [
        (b"PK\x03\x04" + b"0" * 400, 415, "zip"),
        (b"just some text, not IFC" + b" " * 300, 415, "not_ifc"),
        (b"ISO-10303-21;\nFILE_SCHEMA(('IFC4X3_RC2'));\n", 415, "unsupported_schema"),
    ],
)
def test_bad_uploads_get_clear_errors(client, ifc_model, data, status, code):
    r = upload(client, ifc_model, data)
    assert r.status_code == status and r.json()["code"] == code and r.json()["detail"]
    assert StoredFile.objects.count() == 0


def test_too_large_uploads_are_refused(client, ifc_model, settings):
    settings.MAX_UPLOAD_BYTES = 1000
    r = upload(client, ifc_model, demo_bytes())
    assert r.status_code == 413 and r.json()["code"] == "too_large"


def test_upload_without_a_body(client, ifc_model):
    # (Django's test client drops Content-Type for an empty body, so set the WSGI headers directly.)
    url = f"/api/models/{ifc_model.pk}/versions/"
    r = client.generic("POST", url, b"", CONTENT_TYPE="application/octet-stream", CONTENT_LENGTH="0")
    assert r.status_code == 400 and r.json()["code"] == "empty"


def test_upload_file_names_are_display_text_only(client, ifc_model):
    r = upload(client, ifc_model, demo_bytes(), "../../etc/Ränder\x07 plan.ifc")
    assert r.status_code == 201 and r.json()["original_filename"] == "Ränder plan.ifc"


def test_multipart_uploads_are_refused_with_a_clear_message(client, ifc_model):
    r = client.post(f"/api/models/{ifc_model.pk}/versions/", {"file": SimpleUploadedFile("a.ifc", demo_bytes())})
    assert r.status_code == 415 and "application/octet-stream" in r.json()["detail"]
    assert not ModelVersion.objects.exists()


# --- versions and element data --------------------------------------------------------------


def test_version_and_model_report_status_and_current_version(client, ready, ifc_model):
    v = client.get(f"/api/versions/{ready.pk}/").json()
    assert (v["status"], v["is_current"], v["stats"]["elements"], v["error"]) == ("ready", True, 7, None)
    m = client.get(f"/api/models/{ifc_model.pk}/").json()
    assert m["current_version"]["id"] == str(ready.pk) == m["latest_version"]["id"]


def test_element_list_filters_and_pages(client, ready):
    base = f"/api/versions/{ready.pk}/elements/"
    assert client.get(base).json()["count"] == 11
    walls = client.get(base, {"ifc_class": "ifcwall"}).json()
    assert walls["count"] == 4 and {e["ifc_class"] for e in walls["results"]} == {"IFCWALL"}
    assert [e["global_id"] for e in client.get(base, {"q": "wall south"}).json()["results"]] == [WALL_SOUTH]
    assert client.get(base, {"q": WALL_SOUTH}).json()["count"] == 1
    storey = client.get(base, {"q": "Wall South"}).json()["results"][0]["storey_global_id"]
    assert client.get(base, {"storey": storey}).json()["count"] == 5 + 1  # 5 elements + the storey itself
    page = client.get(base, {"page_size": 4}).json()
    assert len(page["results"]) == 4 and page["next"]


def test_element_detail_has_ifc_data_and_the_stable_reference(client, ready):
    e = client.get(f"/api/versions/{ready.pk}/elements/{WALL_SOUTH}/").json()
    assert (e["name"], e["ifc_class"], e["container_name"], e["storey_name"]) == (
        "Wall South",
        "IFCWALL",
        "Ground Floor",
        "Ground Floor",
    )
    assert e["psets"]["Pset_WallCommon"]["Reference"] == "W-01"
    assert "Pset_WallCommon" in e["type_psets"] and "Qto_WallBaseQuantities" in e["qtos"]
    assert e["materials"]["type"] == ["Concrete C30/37"]
    assert e["bim_object"]["status"] == "active" and e["bim_object"]["id"]
    assert client.get(f"/api/versions/{ready.pk}/elements/0000000000000000000000/").status_code == 404


def test_element_data_of_an_unfinished_version_is_409(client, ifc_model):
    v = upload(client, ifc_model, demo_bytes()).json()
    r = client.get(f"/api/versions/{v['id']}/elements/")
    assert r.status_code == 409 and r.json()["status"] == "queued"


def test_object_history_across_versions(client, ready, ifc_model, tmp_path):
    v2 = ingest(upload(client, ifc_model, revised_demo(tmp_path)).json()["id"])
    o = client.get(f"/api/models/{ifc_model.pk}/objects/{WALL_SOUTH}/").json()
    assert (o["status"], o["first_version"], o["last_seen_version"]) == ("active", 1, 2)
    assert [x["number"] for x in o["versions"]] == [1, 2]
    a = client.get(f"/api/versions/{ready.pk}/elements/{WALL_SOUTH}/").json()["bim_object"]["id"]
    b = client.get(f"/api/versions/{v2.pk}/elements/{WALL_SOUTH}/").json()["bim_object"]["id"]
    assert a == b == o["id"]


def test_download_returns_the_original_bytes(client, ready):
    r = client.get(f"/api/versions/{ready.pk}/file")
    assert r.status_code == 200 and b"".join(r.streaming_content) == demo_bytes()
    assert r["Content-Type"] == "application/octet-stream"
    assert "attachment" in r["Content-Disposition"] and "house.ifc" in r["Content-Disposition"]
    assert r["Cache-Control"] == "private, no-transform"
    assert client.get(f"/api/versions/{ready.pk}/file", headers={"If-None-Match": r["ETag"]}).status_code == 304


def test_failed_versions_can_be_retried(client, ifc_model):
    v = ingest(upload(client, ifc_model, truncated_demo()).json()["id"])
    detail = client.get(f"/api/versions/{v.pk}/").json()
    assert detail["status"] == "failed" and detail["error"]["code"] == "truncated"
    r = client.post(f"/api/versions/{v.pk}/retry/", {}, content_type="application/json")
    assert r.status_code == 200 and r.json()["status"] == "queued"


def test_deleting_a_project_then_gc_removes_unreferenced_files(client, project, ready, capsys):
    path = absolute_path(ready.file)
    assert client.delete(f"/api/projects/{project.pk}/").status_code == 204
    assert path.exists()  # kept until gc
    call_command("gc_files")
    assert not path.exists() and StoredFile.objects.count() == 0
    assert "deleted 1 file(s)" in capsys.readouterr().out


def test_gc_keeps_files_still_in_use(client, ifc_model, ready):
    upload(client, ifc_model, MINIMAL_IFC4)
    call_command("gc_files")
    assert StoredFile.objects.count() == 2

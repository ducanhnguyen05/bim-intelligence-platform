"""Permission matrix: every API route x {anonymous, owner, viewer member, stranger} -> expected status.

test_every_api_route_is_in_the_matrix fails when a route is added without an entry here, so no endpoint can
ship untested. Strangers get 404 (never 403) so other users' resources do not reveal their existence.
"""

import pytest
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver

from bim.ingest import ingest
from projects.models import ProjectMembership
from projects.services import add_version

from .ifc_edits import MINIMAL_IFC4, WALL_SOUTH, demo_bytes

pytestmark = pytest.mark.django_db

ANON, OWNER, VIEWER, STRANGER = "anon", "owner", "viewer", "stranger"


# name: [(method, path template, body, {who: status})]
MATRIX = {
    "project-list": [
        ("get", "/api/projects/", None, {ANON: 401, OWNER: 200, VIEWER: 200, STRANGER: 200}),
        ("post", "/api/projects/", {"name": "New"}, {ANON: 401, OWNER: 201, VIEWER: 201, STRANGER: 201}),
    ],
    "project-detail": [
        ("get", "/api/projects/{p}/", None, {ANON: 401, OWNER: 200, VIEWER: 200, STRANGER: 404}),
        ("patch", "/api/projects/{p}/", {"name": "Renamed"}, {ANON: 401, OWNER: 200, VIEWER: 403, STRANGER: 404}),
        ("delete", "/api/projects/{p}/", None, {ANON: 401, OWNER: 204, VIEWER: 403, STRANGER: 404}),
    ],
    "model-list": [
        ("get", "/api/projects/{p}/models/", None, {ANON: 401, OWNER: 200, VIEWER: 200, STRANGER: 404}),
        ("post", "/api/projects/{p}/models/", {"name": "MEP"}, {ANON: 401, OWNER: 201, VIEWER: 403, STRANGER: 404}),
    ],
    "model-detail": [
        ("get", "/api/models/{m}/", None, {ANON: 401, OWNER: 200, VIEWER: 200, STRANGER: 404}),
        ("patch", "/api/models/{m}/", {"name": "Arch"}, {ANON: 401, OWNER: 200, VIEWER: 403, STRANGER: 404}),
    ],
    "version-list": [
        ("get", "/api/models/{m}/versions/", None, {ANON: 401, OWNER: 200, VIEWER: 200, STRANGER: 404}),
        ("upload", "/api/models/{m}/versions/", None, {ANON: 401, OWNER: 201, VIEWER: 403, STRANGER: 404}),
    ],
    "object-detail": [
        ("get", "/api/models/{m}/objects/{g}/", None, {ANON: 401, OWNER: 200, VIEWER: 200, STRANGER: 404}),
    ],
    "version-detail": [
        ("get", "/api/versions/{v}/", None, {ANON: 401, OWNER: 200, VIEWER: 200, STRANGER: 404}),
    ],
    "version-retry": [  # the version is ready, so the owner gets 409 (only failed versions can be retried)
        ("post", "/api/versions/{v}/retry/", {}, {ANON: 401, OWNER: 409, VIEWER: 403, STRANGER: 404}),
    ],
    "version-file": [
        ("get", "/api/versions/{v}/file", None, {ANON: 401, OWNER: 200, VIEWER: 200, STRANGER: 404}),
    ],
    "element-list": [
        ("get", "/api/versions/{v}/elements/", None, {ANON: 401, OWNER: 200, VIEWER: 200, STRANGER: 404}),
    ],
    "element-detail": [
        ("get", "/api/versions/{v}/elements/{g}/", None, {ANON: 401, OWNER: 200, VIEWER: 200, STRANGER: 404}),
    ],
}
# Routes meant to be used without signing in; their behaviour is tested in test_api.py.
PUBLIC = {"health", "auth-csrf", "auth-me", "auth-login", "auth-logout", "auth-register"}

CASES = [
    pytest.param(name, method, path, body, who, expected, id=f"{name}-{method}-{who}")
    for name, rows in MATRIX.items()
    for method, path, body, statuses in rows
    for who, expected in statuses.items()
]


def api_route_names(patterns=None, prefix=""):
    names = set()
    for p in patterns if patterns is not None else get_resolver().url_patterns:
        if isinstance(p, URLResolver):
            names |= api_route_names(p.url_patterns, prefix + str(p.pattern))
        elif isinstance(p, URLPattern) and (prefix + str(p.pattern)).startswith("api/"):
            names.add(p.name)
    return names


def test_every_api_route_is_in_the_matrix():
    assert api_route_names() == set(MATRIX) | PUBLIC


@pytest.fixture
def world(tmp_path, settings, project, ifc_model, alice, bob, make_user):
    settings.STORAGE_ROOT = tmp_path / "storage"
    carol = make_user("carol")
    ProjectMembership.objects.create(project=project, user=carol, role=ProjectMembership.Role.VIEWER)
    version, _ = add_version(ifc_model, alice, [demo_bytes()], "house.ifc")
    ingest(version.pk)
    return {
        "p": project.pk,
        "m": ifc_model.pk,
        "v": version.pk,
        "g": WALL_SOUTH,
        "users": {OWNER: alice, VIEWER: carol, STRANGER: bob},
    }


@pytest.mark.parametrize(("name", "method", "path", "body", "who", "expected"), CASES)
def test_permission_matrix(world, name, method, path, body, who, expected):
    client = Client()
    if who != ANON:
        client.force_login(world["users"][who])
    url = path.format(**world)
    if method == "upload":
        r = client.post(url, MINIMAL_IFC4, content_type="application/octet-stream", headers={"X-File-Name": "new.ifc"})
    elif method == "get":
        r = client.get(url)
    else:
        r = getattr(client, method)(url, body, content_type="application/json")
    assert r.status_code == expected, (r.status_code, getattr(r, "data", None))
    if expected == 401:
        assert r.headers.get("WWW-Authenticate")


# --- CSRF (review finding C3): every state-changing route refuses a request without the CSRF token -----------

MUTATING = [
    pytest.param(method, path, body, id=f"{name}-{method}")
    for name, rows in MATRIX.items()
    for method, path, body, _ in rows
    if method not in {"get"}
] + [
    pytest.param("post", "/api/auth/logout", {}, id="auth-logout-post"),
    pytest.param("post", "/api/auth/login", {"username": "alice", "password": "x"}, id="auth-login-post"),
    pytest.param("post", "/api/auth/register", {"username": "newbie", "password": "x" * 20}, id="auth-register-post"),
]


def state_of(world):
    from django.contrib.auth import get_user_model

    from projects.models import IfcModel, ModelVersion, Project

    return {
        "projects": sorted(Project.objects.values_list("name", "description")),
        "models": sorted(IfcModel.objects.values_list("name", flat=True)),
        "versions": sorted(ModelVersion.objects.values_list("number", "status")),
        "users": get_user_model().objects.count(),
    }


def send(client, method, url, body, **extra):
    if method == "upload":
        return client.post(
            url, MINIMAL_IFC4, content_type="application/octet-stream", headers={"X-File-Name": "n.ifc"}, **extra
        )
    return getattr(client, method)(url, body, content_type="application/json", **extra)


@pytest.mark.parametrize(("method", "path", "body"), MUTATING)
def test_state_changing_requests_without_a_csrf_token_are_refused(world, settings, method, path, body):
    settings.ALLOW_SIGNUP = True
    client = Client(enforce_csrf_checks=True)
    if not path.startswith(("/api/auth/login", "/api/auth/register")):
        client.force_login(world["users"][OWNER])
    client.get("/api/auth/csrf")  # the cookie is present; only the header is missing
    before = state_of(world)
    r = send(client, method, path.format(**world), body)
    assert r.status_code == 403, (r.status_code, getattr(r, "data", None))
    assert state_of(world) == before
    if path == "/api/auth/logout":
        assert client.get("/api/auth/me").json()["authenticated"] is True


def test_the_csrf_check_accepts_the_token_from_the_cookie(world):
    client = Client(enforce_csrf_checks=True)
    client.force_login(world["users"][OWNER])
    token = client.get("/api/auth/csrf").json()["csrfToken"]
    r = client.post("/api/projects/", {"name": "With token"}, content_type="application/json", HTTP_X_CSRFTOKEN=token)
    assert r.status_code == 201


# --- project list isolation (review finding C3) ------------------------------------------------------------------


def test_the_project_list_shows_only_the_users_own_projects(world, make_user):
    from projects.services import create_project

    create_project(world["users"][STRANGER], "Bob's own", "")
    listed = {}
    for who in (OWNER, VIEWER, STRANGER):
        client = Client()
        client.force_login(world["users"][who])
        listed[who] = sorted((p["name"], p["role"]) for p in client.get("/api/projects/").json())
    project_name = ProjectMembership.objects.get(user=world["users"][OWNER]).project.name
    assert listed == {
        OWNER: [(project_name, "owner")],
        VIEWER: [(project_name, "viewer")],
        STRANGER: [("Bob's own", "owner")],
    }
    newcomer = Client()
    newcomer.force_login(make_user("dave"))
    assert newcomer.get("/api/projects/").json() == []

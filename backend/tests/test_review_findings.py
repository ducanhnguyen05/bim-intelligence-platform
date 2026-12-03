"""Regression tests for the findings of the independent v0.2.0 review (fixed in v0.2.1).

Each test reproduces one confirmed bug. They were committed first as strict xfail against v0.2.0, so the
history shows each one failing before its fix; the fix commit removes the marker.
"""

import contextlib
import io
import json
import subprocess
from datetime import timedelta

import ifcopenshell
import ifcopenshell.guid
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.test.client import BOUNDARY, MULTIPART_CONTENT, ClientHandler, encode_multipart
from django.utils import timezone

from bim import worker
from bim.ingest import ingest
from bim.models import BimObject, ElementSnapshot
from projects import services, storage
from projects.models import IfcModel, ModelVersion, StoredFile
from projects.services import add_version
from projects.storage import absolute_path

from .conftest import DEMO_IFC, PASSWORD
from .ifc_edits import WALL_SOUTH, demo_bytes, revised_demo
from .test_permissions import world  # noqa: F401 - fixture for the C2 tests (via getfixturevalue)

XFAIL = {"strict": True}


@pytest.fixture(autouse=True)
def storage_root(tmp_path, settings):
    settings.STORAGE_ROOT = tmp_path / "storage"


def upload(model, user, data: bytes, name="model.ifc"):
    version, _ = add_version(model, user, [data], name)
    return version


# --- A1: a stale worker attempt must not commit over (or fail) a newer attempt ------------------------------


def stale_then_reclaimed(version):
    """Attempt 1 claims the job, its worker stops heart-beating (paused or killed), attempt 2 reclaims it."""
    first = worker.claim()
    ModelVersion.objects.filter(pk=version.pk).update(heartbeat_at=timezone.now() - timedelta(minutes=10))
    assert worker.requeue_stale() == 1
    second = worker.claim()
    assert (first.pk, second.pk, second.attempts) == (version.pk, version.pk, 2)
    assert first.claim_token != second.claim_token
    return first, second


@pytest.mark.django_db(transaction=True)
def test_a1_a_stale_attempt_cannot_overwrite_the_attempt_that_owns_the_job(ifc_model, alice):
    version = upload(ifc_model, alice, demo_bytes())
    first, second = stale_then_reclaimed(version)

    ingest(first.pk, first.claim_token)  # the orphaned first attempt finishes anyway: discarded
    assert ElementSnapshot.objects.filter(version=version).count() == 0
    ingest(second.pk, second.claim_token)  # the real owner finishes

    version.refresh_from_db()
    ifc_model.refresh_from_db()
    assert version.status == "ready", version.error
    assert ifc_model.current_version_id == version.pk
    assert ElementSnapshot.objects.filter(version=version).count() == 11


@pytest.mark.django_db(transaction=True)
def test_a1_after_the_owner_committed_a_stale_attempt_changes_nothing(ifc_model, alice):
    version = upload(ifc_model, alice, demo_bytes())
    first, second = stale_then_reclaimed(version)
    ingest(second.pk, second.claim_token)
    from bim.ingest import fail

    ingest(first.pk, first.claim_token)  # would have hit the unique constraint and marked the version failed
    fail(first, first.claim_token, "store", "store_failed", "late failure of the stale attempt")
    worker.give_up(first, "crashed", "late crash report of the stale attempt")
    version.refresh_from_db()
    ifc_model.refresh_from_db()
    assert (version.status, version.error, version.attempts) == ("ready", None, 2)
    assert ifc_model.current_version_id == version.pk
    assert ElementSnapshot.objects.filter(version=version).count() == 11


@pytest.mark.django_db(transaction=True)
def test_a1_a_stale_heartbeat_does_not_keep_the_new_attempt_alive(ifc_model, alice):
    version = upload(ifc_model, alice, demo_bytes())
    first, second = stale_then_reclaimed(version)
    assert worker.owned(first).update(heartbeat_at=timezone.now()) == 0
    assert worker.owned(second).update(heartbeat_at=timezone.now()) == 1


@pytest.mark.django_db(transaction=True)
def test_a1_two_overlapping_worker_processes(ifc_model, alice, tmp_path, monkeypatch):
    """Real child processes: attempt 1 is held back until attempt 2 has committed, then finishes too."""
    import threading

    from django.db import connections

    barrier = tmp_path / "release-attempt-1"
    monkeypatch.setenv("BIM_TEST_BARRIER", str(barrier))
    version = upload(ifc_model, alice, demo_bytes())
    first = worker.claim()

    def run_first():
        try:
            worker.run_job(first, target="tests.worker_targets.wait_then_ingest")
        finally:
            connections.close_all()

    t = threading.Thread(target=run_first)
    t.start()
    ModelVersion.objects.filter(pk=version.pk).update(heartbeat_at=timezone.now() - timedelta(minutes=10))
    assert worker.requeue_stale() == 1
    second = worker.claim()
    worker.run_job(second)  # attempt 2 runs the real ingestion in its own child process
    version.refresh_from_db()
    assert version.status == "ready"
    barrier.touch()  # now let attempt 1 try to commit
    t.join(timeout=120)
    assert not t.is_alive()
    version.refresh_from_db()
    ifc_model.refresh_from_db()
    assert (version.status, version.error, version.attempts) == ("ready", None, 2)
    assert ifc_model.current_version_id == version.pk
    assert ElementSnapshot.objects.filter(version=version).count() == 11


@pytest.mark.django_db(transaction=True)
def test_a1_a_retried_version_gets_a_new_claim_token(ifc_model, alice):
    from projects.services import retry_version

    version = upload(ifc_model, alice, b"ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n")
    first = worker.claim()
    ingest(first.pk, first.claim_token)  # truncated file: fails
    version.refresh_from_db()
    assert (version.status, version.claim_token) == ("failed", None)
    retry_version(version)
    again = worker.claim()
    assert again.claim_token not in (None, first.claim_token)


# --- A2: garbage collection must not delete a file that an upload is about to reference -------------------


def in_thread(fn):
    """Run fn in a thread with its own database connection; returns (thread, result dict)."""
    import threading

    from django.db import connections

    result = {}

    def run():
        try:
            result["value"] = fn()
        except BaseException as e:  # noqa: BLE001 - reported by the test
            result["error"] = e
        finally:
            connections.close_all()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, result


def wait_until_a_session_waits_for_an_advisory_lock(timeout=20):
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with connection.cursor() as c:
            c.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
            if c.fetchone()[0]:
                return
        time.sleep(0.05)
    raise AssertionError("nobody is waiting for the digest lock")


@pytest.fixture
def unreferenced_blob(alice, make_project):
    """The demo file is stored but no version references it any more: a garbage-collection candidate."""
    other = IfcModel.objects.create(project=make_project(alice, "Old"), name="Old", created_by=alice)
    version = upload(other, alice, demo_bytes())
    path = absolute_path(version.file)
    other.project.delete()
    assert StoredFile.objects.filter(versions__isnull=True).count() == 1 and path.exists()
    return path


def storage_check() -> str:
    out = io.StringIO()
    with contextlib.suppress(CommandError):  # exits non-zero when problems are found
        call_command("storage_check", stdout=out)
    return out.getvalue()


@pytest.mark.django_db(transaction=True)
def test_a2_gc_between_blob_check_and_version_creation_keeps_the_file(ifc_model, alice, unreferenced_blob, monkeypatch):
    """GC runs at the worst moment: the upload found the stored file but has not committed its version."""
    import threading

    paused, release = threading.Event(), threading.Event()
    original = services.install

    def install_then_pause(staged):
        stored = original(staged)
        paused.set()
        assert release.wait(30)
        return stored

    monkeypatch.setattr(services, "install", install_then_pause)
    uploader, uploaded = in_thread(lambda: add_version(ifc_model, alice, [demo_bytes()], "again.ifc"))
    assert paused.wait(30)
    gc, _ = in_thread(lambda: call_command("gc_files", stdout=io.StringIO()))
    wait_until_a_session_waits_for_an_advisory_lock()  # GC is blocked by the upload's digest lock
    release.set()
    uploader.join(30)
    gc.join(30)
    assert "error" not in uploaded, uploaded.get("error")
    version, created = uploaded["value"]
    assert created
    assert absolute_path(version.file).read_bytes() == demo_bytes(), "accepted version without its IFC bytes"
    assert "0 problem(s)" in storage_check()


@pytest.mark.django_db(transaction=True)
def test_a2_an_upload_that_waits_for_gc_restores_the_deleted_file(ifc_model, alice, unreferenced_blob, monkeypatch):
    import threading

    deleted, release = threading.Event(), threading.Event()
    original = storage.remove_blob

    def remove_then_pause(path):
        original(path)
        deleted.set()
        assert release.wait(30)

    monkeypatch.setattr(storage, "remove_blob", remove_then_pause)
    gc, collected = in_thread(lambda: call_command("gc_files", stdout=io.StringIO()))
    assert deleted.wait(30)  # GC holds the lock: row deleted (uncommitted), bytes already removed
    assert not unreferenced_blob.exists()
    uploader, uploaded = in_thread(lambda: add_version(ifc_model, alice, [demo_bytes()], "again.ifc"))
    wait_until_a_session_waits_for_an_advisory_lock()  # the upload waits for GC to finish
    release.set()
    gc.join(30)
    uploader.join(30)
    assert "error" not in collected and "error" not in uploaded, (collected, uploaded)
    version, _ = uploaded["value"]
    assert absolute_path(version.file).read_bytes() == demo_bytes()  # restored from the upload's staged copy
    assert "0 problem(s)" in storage_check()


@pytest.mark.django_db(transaction=True)
def test_a2_a_failure_between_installing_and_committing_leaves_a_reported_orphan(ifc_model, alice, monkeypatch):
    def boom(**kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr(ModelVersion.objects, "create", boom)
    with pytest.raises(RuntimeError):
        add_version(ifc_model, alice, [demo_bytes()], "house.ifc")
    monkeypatch.undo()
    assert StoredFile.objects.count() == 0  # rolled back
    assert list((storage.storage_root() / "tmp").iterdir()) == []  # staging cleaned up
    assert "orphan" in storage_check()  # the installed bytes have no row: reported, harmless

    version, created = add_version(ifc_model, alice, [demo_bytes()], "house.ifc")  # the next upload works
    assert created and absolute_path(version.file).read_bytes() == demo_bytes()
    assert "0 problem(s)" in storage_check()


@pytest.mark.django_db(transaction=True)
def test_a2_a_gc_failure_after_deleting_the_bytes_is_reported_and_repaired_by_the_next_upload(
    ifc_model, alice, unreferenced_blob, monkeypatch
):
    original = storage.remove_blob

    def remove_then_fail(path):
        original(path)
        raise RuntimeError("crash before commit")

    monkeypatch.setattr(storage, "remove_blob", remove_then_fail)
    with pytest.raises(RuntimeError):
        call_command("gc_files", stdout=io.StringIO())
    monkeypatch.undo()
    assert StoredFile.objects.count() == 1 and not unreferenced_blob.exists()
    assert "missing" in storage_check()

    version, _ = add_version(ifc_model, alice, [demo_bytes()], "house.ifc")
    assert absolute_path(version.file).read_bytes() == demo_bytes()
    assert "0 problem(s)" in storage_check()


@pytest.mark.django_db(transaction=True)
def test_a2_storage_check_deletes_orphans_only_when_asked(ifc_model, alice, monkeypatch):
    monkeypatch.setattr(ModelVersion.objects, "create", lambda **kw: (_ for _ in ()).throw(RuntimeError()))
    with pytest.raises(RuntimeError):
        add_version(ifc_model, alice, [demo_bytes()], "house.ifc")
    monkeypatch.undo()
    out = io.StringIO()
    call_command("storage_check", "--delete-orphans", stdout=out)
    assert "deleted  orphan" in out.getvalue()
    assert "0 problem(s)" in storage_check()


# --- A3: first_version must be the earliest version an element appears in -------------------------------------


@pytest.mark.django_db
def test_a3_first_version_is_the_earliest_even_when_versions_finish_out_of_order(ifc_model, alice, tmp_path):
    v1 = upload(ifc_model, alice, demo_bytes())
    v2 = upload(ifc_model, alice, revised_demo(tmp_path))
    ingest(v2.pk)  # v2 finishes first
    ingest(v1.pk)
    obj = BimObject.objects.get(model=ifc_model, global_id=WALL_SOUTH)
    assert ElementSnapshot.objects.filter(bim_object=obj).count() == 2
    assert (obj.first_version_id, obj.last_seen_version_id) == (v1.pk, v2.pk)


# --- A4: an anchor whose GlobalId becomes ambiguous must be flagged, not silently reused ----------------------


def reassigned_wall_south(tmp_path) -> bytes:
    """Demo model where Wall South got a new GlobalId and two OTHER elements (not walls) carry its old one:
    a different physical element now wins the duplicate and would silently inherit Wall South's anchor."""
    f = ifcopenshell.open(str(DEMO_IFC))
    f.by_guid(WALL_SOUTH).GlobalId = ifcopenshell.guid.new()
    others = sorted((e for e in f.by_type("IfcElement") if not e.is_a("IfcWall")), key=lambda e: e.id())[:2]
    for e in others:
        e.GlobalId = WALL_SOUTH
    out = tmp_path / "reassigned.ifc"
    f.write(str(out))
    return out.read_bytes()


@pytest.mark.django_db
def test_a4_a_reassigned_global_id_flags_the_anchor_for_review(ifc_model, alice, tmp_path):
    ingest(upload(ifc_model, alice, demo_bytes()).pk)
    before = BimObject.objects.get(model=ifc_model, global_id=WALL_SOUTH)
    assert not before.needs_review
    v2 = ingest(upload(ifc_model, alice, reassigned_wall_south(tmp_path)).pk)
    after = BimObject.objects.get(model=ifc_model, global_id=WALL_SOUTH)
    assert after.pk == before.pk  # references are preserved for human review ...
    assert after.needs_review  # ... but the anchor is marked ambiguous
    assert {r["code"] for r in after.review_reasons} == {"duplicate_global_id", "class_changed"}
    dup = next(r for r in after.review_reasons if r["code"] == "duplicate_global_id")
    assert dup["version"] == v2.number and dup["elements"] == 2 and len(dup["skipped_step_ids"]) == 1
    snap = ElementSnapshot.objects.get(version=v2, global_id=WALL_SOUTH)
    assert snap.duplicate_count == 2 and snap.step_id == dup["kept_step_id"]


@pytest.mark.django_db
def test_a4_a_clean_revision_flags_nothing(ifc_model, alice, tmp_path):
    ingest(upload(ifc_model, alice, demo_bytes()).pk)
    ingest(upload(ifc_model, alice, revised_demo(tmp_path)).pk)
    assert not BimObject.objects.filter(model=ifc_model, needs_review=True).exists()
    assert set(ElementSnapshot.objects.values_list("duplicate_count", flat=True)) == {1}


@pytest.mark.django_db
def test_a4_a_duplicate_in_the_first_upload_flags_the_new_anchor(ifc_model, alice, tmp_path):
    v1 = ingest(upload(ifc_model, alice, reassigned_wall_south(tmp_path)).pk)
    obj = BimObject.objects.get(model=ifc_model, global_id=WALL_SOUTH)
    assert obj.needs_review and [r["code"] for r in obj.review_reasons] == ["duplicate_global_id"]
    assert obj.first_version_id == v1.pk


@pytest.mark.django_db
def test_a4_the_flag_stays_until_a_person_reviews_it_and_the_api_shows_it(ifc_model, alice, tmp_path):
    ingest(upload(ifc_model, alice, demo_bytes()).pk)
    ingest(upload(ifc_model, alice, reassigned_wall_south(tmp_path)).pk)
    v3 = ingest(upload(ifc_model, alice, demo_bytes() + b"\n").pk)  # a clean file again
    obj = BimObject.objects.get(model=ifc_model, global_id=WALL_SOUTH)
    assert obj.needs_review and obj.ifc_class == "IFCWALL"
    assert [r["code"] for r in obj.review_reasons].count("class_changed") == 2  # changed away and back
    c = Client()
    c.force_login(alice)
    element = c.get(f"/api/versions/{v3.pk}/elements/{WALL_SOUTH}/").json()
    assert element["bim_object"]["needs_review"] is True
    assert element["duplicate_count"] == 1
    history = c.get(f"/api/models/{ifc_model.pk}/objects/{WALL_SOUTH}/").json()
    assert history["needs_review"] is True and len(history["review_reasons"]) == 3


# --- A5: PostgreSQL must reject references across models --------------------------------------------------------


@pytest.fixture
def two_models(ifc_model, alice, project):
    """Architecture and Structure, both with an ingested demo version (same GlobalIds, separate anchors)."""
    other = IfcModel.objects.create(project=project, name="Structure", created_by=alice)
    mine = ingest(upload(ifc_model, alice, demo_bytes()).pk)
    foreign = ingest(upload(other, alice, demo_bytes()).pk)
    return mine, foreign


def violates(sql, params):
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as c:
        c.execute(sql, params)  # deferred constraints are checked when the atomic block commits


@pytest.mark.django_db(transaction=True)
def test_a5_current_version_from_another_model_is_rejected_by_the_database(ifc_model, two_models):
    mine, foreign = two_models
    violates("UPDATE ifc_model SET current_version_id = %s WHERE id = %s", [foreign.pk, ifc_model.pk])
    ifc_model.refresh_from_db()
    assert ifc_model.current_version_id == mine.pk


@pytest.mark.django_db(transaction=True)
def test_a5_anchor_versions_from_another_model_are_rejected(ifc_model, two_models):
    _, foreign = two_models
    obj = BimObject.objects.get(model=ifc_model, global_id=WALL_SOUTH)
    violates("UPDATE bim_object SET first_version_id = %s WHERE id = %s", [foreign.pk, obj.pk])
    violates("UPDATE bim_object SET last_seen_version_id = %s WHERE id = %s", [foreign.pk, obj.pk])


@pytest.mark.django_db(transaction=True)
def test_a5_snapshots_must_match_their_anchor_model_and_global_id(ifc_model, two_models):
    mine, foreign = two_models
    snap = ElementSnapshot.objects.get(version=mine, global_id=WALL_SOUTH)
    foreign_anchor = BimObject.objects.get(model=foreign.model, global_id=WALL_SOUTH)
    other_anchor = BimObject.objects.filter(model=ifc_model).exclude(global_id=WALL_SOUTH).first()
    template = {f: getattr(snap, f) for f in ElementSnapshot.RECORD_FIELDS}
    with pytest.raises(IntegrityError), transaction.atomic():
        ElementSnapshot.objects.filter(pk=snap.pk).delete()
        ElementSnapshot.objects.create(version=mine, bim_object=foreign_anchor, **template)  # other model
    with pytest.raises(IntegrityError), transaction.atomic():
        ElementSnapshot.objects.filter(pk=snap.pk).delete()
        ElementSnapshot.objects.create(version=mine, bim_object=other_anchor, **template)  # other GlobalId
    assert ElementSnapshot.objects.filter(pk=snap.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_a5_deleting_a_project_still_removes_everything(ifc_model, two_models, project):
    project.delete()
    assert not IfcModel.objects.exists() and not BimObject.objects.exists() and not ElementSnapshot.objects.exists()


# --- B1: rejected upload requests must not be read (or spooled to disk) by Django ------------------------------


class CountingInput(io.BytesIO):
    def __init__(self, data: bytes):
        super().__init__(data)
        self.consumed = 0

    def read(self, *args):
        chunk = super().read(*args)
        self.consumed += len(chunk)
        return chunk

    def readline(self, *args):
        line = super().readline(*args)
        self.consumed += len(line)
        return line


def raw_request(path, body: bytes, content_type: str, cookies: dict, headers: dict | None = None, length="auto"):
    """Send a request through Django's full handler stack, CSRF enforced, counting the body bytes read."""
    stream = CountingInput(body)
    environ = {
        "REQUEST_METHOD": "POST",
        "PATH_INFO": path,
        "SCRIPT_NAME": "",
        "QUERY_STRING": "",
        "SERVER_NAME": "testserver",
        "SERVER_PORT": "80",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "REMOTE_ADDR": "127.0.0.1",
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": "http",
        "wsgi.input": stream,
        "wsgi.errors": io.StringIO(),
        "wsgi.multithread": False,
        "wsgi.multiprocess": False,
        "wsgi.run_once": False,
        "CONTENT_TYPE": content_type,
        "HTTP_COOKIE": "; ".join(f"{k}={v}" for k, v in cookies.items()),
    }
    if length is not None:
        environ["CONTENT_LENGTH"] = str(len(body) if length == "auto" else length)
    for name, value in (headers or {}).items():
        environ["HTTP_" + name.upper().replace("-", "_")] = value
    response = ClientHandler(enforce_csrf_checks=True)(environ)
    return response, stream.consumed


def session_for(user=None):
    c = Client()
    if user is not None:
        c.force_login(user)
    c.get("/api/auth/csrf")
    cookies = {"csrftoken": c.cookies["csrftoken"].value}
    if user is not None:
        cookies["sessionid"] = c.cookies["sessionid"].value
    return cookies


def big_ifc(size=200_000) -> bytes:
    data = demo_bytes()
    return data + b" " * (size - len(data))


def multipart_body() -> bytes:
    return encode_multipart(BOUNDARY, {"file": SimpleUploadedFile("big.ifc", big_ifc())})


@pytest.fixture
def people(ifc_model, alice, bob, make_user):
    from projects.models import ProjectMembership

    carol = make_user("carol")
    ProjectMembership.objects.create(project=ifc_model.project, user=carol, role=ProjectMembership.Role.VIEWER)
    return {"owner": alice, "stranger": bob, "viewer": carol, "anonymous": None}


RAW = "application/octet-stream"
UPLOAD = "/api/models/{m}/versions/"
# (case, who, path, content type, csrf header, declared length, expected status)
REJECTED = [
    ("multipart upload", "owner", UPLOAD, MULTIPART_CONTENT, "ok", "auto", 415),
    ("multipart upload by a stranger", "stranger", UPLOAD, MULTIPART_CONTENT, "ok", "auto", 415),
    ("multipart login", "anonymous", "/api/auth/login", MULTIPART_CONTENT, "ok", "auto", 415),
    ("multipart register", "anonymous", "/api/auth/register", MULTIPART_CONTENT, "ok", "auto", 415),
    ("form-encoded API request", "owner", "/api/projects/", "application/x-www-form-urlencoded", "ok", "auto", 415),
    ("oversized JSON body", "owner", "/api/projects/", "application/json", "ok", "auto", 413),
    ("anonymous upload", "anonymous", UPLOAD, RAW, "ok", "auto", 401),
    ("stranger upload", "stranger", UPLOAD, RAW, "ok", "auto", 404),
    ("viewer-member upload", "viewer", UPLOAD, RAW, "ok", "auto", 403),
    ("upload without CSRF token", "owner", UPLOAD, RAW, None, "auto", 403),
    ("upload with a wrong CSRF token", "owner", UPLOAD, RAW, "wrong", "auto", 403),
    ("upload with another content type", "owner", UPLOAD, "text/plain", "ok", "auto", 415),
    ("upload without Content-Length", "owner", UPLOAD, RAW, "ok", None, 411),
    ("upload declaring more than the limit", "owner", UPLOAD, RAW, "ok", "auto", 413),
]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("case", "who", "path", "content_type", "csrf", "length", "expected"), REJECTED, ids=[c[0] for c in REJECTED]
)
def test_b1_rejected_requests_are_answered_without_reading_the_body(
    people, ifc_model, settings, case, who, path, content_type, csrf, length, expected
):
    settings.MAX_UPLOAD_BYTES = 100_000  # the body below is 200 kB (1.2 MB for the JSON case)
    cookies = session_for(people[who])
    headers = {"X-File-Name": "big.ifc"}
    if csrf:
        headers["X-CSRFToken"] = cookies["csrftoken"] if csrf == "ok" else "x" * 32
    body = {
        MULTIPART_CONTENT: multipart_body,
        "application/json": lambda: b'{"name": "' + b"x" * 1_200_000 + b'"}',
    }.get(content_type, big_ifc)()
    response, consumed = raw_request(path.format(m=ifc_model.pk), body, content_type, cookies, headers, length)
    assert consumed == 0, f"{case}: {consumed} of {len(body)} bytes read for a rejected request"
    assert response.status_code == expected, (case, response.status_code, response.content[:200])
    assert not ModelVersion.objects.exists()
    tmp = storage.storage_root() / "tmp"
    assert not tmp.exists() or not list(tmp.iterdir())  # nothing staged


@pytest.mark.django_db
def test_b1_an_accepted_upload_is_read_exactly_once_into_storage(people, ifc_model):
    cookies = session_for(people["owner"])
    body = big_ifc()
    headers = {"X-CSRFToken": cookies["csrftoken"], "X-File-Name": "house%20v2.ifc"}
    response, consumed = raw_request(UPLOAD.format(m=ifc_model.pk), body, RAW, cookies, headers)
    assert response.status_code == 201, response.content
    assert consumed == len(body)
    version = ModelVersion.objects.get()
    assert version.original_filename == "house v2.ifc"
    assert absolute_path(version.file).read_bytes() == body
    assert list((storage.storage_root() / "tmp").iterdir()) == []  # one write, no leftover staging file


@pytest.mark.django_db
def test_b1_a_body_longer_than_its_content_length_is_not_read_past_it(people, ifc_model):
    cookies = session_for(people["owner"])
    body = big_ifc()
    headers = {"X-CSRFToken": cookies["csrftoken"], "X-File-Name": "lying.ifc"}
    _, consumed = raw_request(UPLOAD.format(m=ifc_model.pk), body, RAW, cookies, headers, length=50_000)
    assert consumed == 50_000  # Django's LimitedStream stops at the declared length


# --- B2: resource limits ------------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_b2_a_job_over_the_memory_limit_fails_without_retry(ifc_model, alice, settings):
    """Resident memory above INGEST_MEMORY_LIMIT_MB: the worker's watchdog stops the job."""
    settings.INGEST_MEMORY_LIMIT_MB = 300
    upload(ifc_model, alice, demo_bytes())
    v = worker.claim()
    worker.run_job(v, timeout=30, target="tests.worker_targets.allocate")  # v0.2.0 would wait for the timeout
    v.refresh_from_db()
    assert (v.status, (v.error or {}).get("code"), v.attempts) == ("failed", "memory_limit", 1)
    assert "300 MB" in v.error["message"]
    assert worker.claim() is None  # not requeued


@pytest.mark.django_db(transaction=True)
def test_b2_the_address_space_backstop_turns_runaway_allocation_into_a_memory_failure(ifc_model, alice, settings):
    """RLIMIT_AS: an allocation too fast for the watchdog raises MemoryError in the child (exit 75)."""
    settings.INGEST_MEMORY_LIMIT_MB = 0  # watchdog off: only the hard address-space limit applies
    settings.INGEST_ADDRESS_SPACE_LIMIT_MB = 600
    upload(ifc_model, alice, demo_bytes())
    v = worker.claim()
    worker.run_job(v, timeout=30, target="tests.worker_targets.allocate")
    v.refresh_from_db()
    assert (v.status, v.error["code"], v.attempts) == ("failed", "memory_limit", 1)


@pytest.mark.django_db(transaction=True)
def test_b2_a_job_killed_by_the_system_is_not_retried_and_the_worker_goes_on(ifc_model, alice, tmp_path):
    first = upload(ifc_model, alice, demo_bytes())
    second = upload(ifc_model, alice, revised_demo(tmp_path))
    v = worker.claim()
    worker.run_job(v, target="tests.worker_targets.killed")
    first.refresh_from_db()
    assert (first.status, first.error["code"], first.attempts) == ("failed", "killed", 1)
    assert worker.work(once=True) == 1  # the next job runs normally
    second.refresh_from_db()
    assert second.status == "ready"


@pytest.mark.django_db
def test_b2_claim_respects_the_global_concurrency_cap(ifc_model, alice, settings, tmp_path):
    settings.INGEST_MAX_CONCURRENT = 1
    upload(ifc_model, alice, demo_bytes())
    upload(ifc_model, alice, revised_demo(tmp_path))
    assert worker.claim() is not None
    assert worker.claim() is None


@pytest.mark.django_db(transaction=True)
def test_b2_the_concurrency_cap_holds_when_workers_claim_at_the_same_moment(ifc_model, alice, settings):
    import threading

    settings.INGEST_MAX_CONCURRENT = 2
    for i in range(5):
        upload(ifc_model, alice, demo_bytes() + b"\n" * (i + 1))
    start = threading.Barrier(8)

    def claim_together():
        start.wait(10)
        v = worker.claim()
        return v and v.pk

    runs = [in_thread(claim_together) for _ in range(8)]
    for t, _ in runs:
        t.join(30)
    claimed = [r.get("value") for _, r in runs if r.get("value")]
    assert all("error" not in r for _, r in runs), [r.get("error") for _, r in runs]
    assert len(claimed) == 2 and len(set(claimed)) == 2
    assert ModelVersion.objects.filter(status="processing").count() == 2


@pytest.mark.django_db
def test_b2_pending_uploads_per_user_are_capped_before_the_body_is_read(people, ifc_model, settings):
    settings.MAX_PENDING_UPLOADS_PER_USER = 1
    upload(ifc_model, people["owner"], demo_bytes())  # one queued upload
    cookies = session_for(people["owner"])
    body = big_ifc()
    headers = {"X-CSRFToken": cookies["csrftoken"], "X-File-Name": "second.ifc"}
    response, consumed = raw_request(UPLOAD.format(m=ifc_model.pk), body, RAW, cookies, headers)
    assert (response.status_code, consumed) == (429, 0)
    assert json.loads(response.content)["code"] == "too_many_pending"


@pytest.mark.django_db(transaction=True)
def test_b2_the_pending_cap_holds_for_concurrent_uploads(ifc_model, alice, settings):
    import threading

    from projects.storage import UploadRejected

    settings.MAX_PENDING_UPLOADS_PER_USER = 2
    start = threading.Barrier(6)

    def upload_together(i):
        start.wait(10)
        try:
            return add_version(ifc_model, alice, [demo_bytes() + b"\n" * (i + 1)], f"{i}.ifc")[1]
        except UploadRejected as e:
            return e.status

    runs = [in_thread(lambda i=i: upload_together(i)) for i in range(6)]
    for t, _ in runs:
        t.join(60)
    outcomes = sorted(str(r.get("value", r.get("error"))) for _, r in runs)
    assert outcomes == ["429", "429", "429", "429", "True", "True"], outcomes
    assert ModelVersion.objects.count() == 2 and StoredFile.objects.count() == 2  # rejected files not installed
    assert list((storage.storage_root() / "tmp").iterdir()) == []


@pytest.mark.django_db
def test_b2_an_identical_re_upload_is_not_counted_against_the_cap(ifc_model, alice, settings):
    settings.MAX_PENDING_UPLOADS_PER_USER = 1
    first = upload(ifc_model, alice, demo_bytes())
    again, created = add_version(ifc_model, alice, [demo_bytes()], "same.ifc")
    assert (again.pk, created) == (first.pk, False)


# --- B3: shared rate-limit counters and proxy-aware client identity in production ------------------------------


def test_b3_production_throttles_use_a_shared_cache():
    from .test_env import settings_in_subprocess

    s = settings_in_subprocess(
        {"BIM_ENV": "prod", "DJANGO_SECRET_KEY": "x" * 60, "DJANGO_CSRF_TRUSTED_ORIGINS": "https://bim.example"},
        "vars().get('CACHES', {'default': {'BACKEND': 'Django default: per-process LocMemCache'}})"
        "['default']['BACKEND']",
    )
    assert s == "django.core.cache.backends.db.DatabaseCache"


def failed_logins(n, remote_addr, forwarded_for=None):
    c = Client(REMOTE_ADDR=remote_addr)
    extra = {"HTTP_X_FORWARDED_FOR": forwarded_for} if forwarded_for else {}
    body = {"username": "nobody", "password": "wrong"}
    return [c.post("/api/auth/login", body, content_type="application/json", **extra).status_code for _ in range(n)]


@pytest.fixture
def strict_login_throttle(settings, monkeypatch):
    from django.core.cache import cache
    from rest_framework.throttling import ScopedRateThrottle

    cache.clear()
    # DRF copies the rates into the class when it is first imported, so overriding the setting is not enough.
    monkeypatch.setattr(ScopedRateThrottle, "THROTTLE_RATES", {"auth": "2/min", "upload": "9/min"})
    yield settings
    cache.clear()


@pytest.mark.django_db
def test_b3_a_client_cannot_escape_the_login_throttle_by_forging_x_forwarded_for(strict_login_throttle):
    assert failed_logins(2, "198.51.100.7") == [400, 400]
    assert failed_logins(1, "198.51.100.7", forwarded_for="10.9.9.9") == [429]


@pytest.mark.django_db
def test_b3_throttle_counters_work_in_the_postgresql_cache_table(strict_login_throttle):
    from django.core.cache import caches

    strict_login_throttle.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "bim_cache"}
    }
    call_command("createcachetable", verbosity=0)
    assert failed_logins(3, "198.51.100.9") == [400, 400, 429]
    with connection.cursor() as cur:  # the counter is a row in PostgreSQL, visible to every server process
        cur.execute("SELECT count(*) FROM bim_cache WHERE cache_key LIKE %s", ["%throttle_auth_198.51.100.9"])
        assert cur.fetchone()[0] == 1
    caches["default"].clear()


def behind_proxies(settings, count):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "NUM_PROXIES": count}


@pytest.mark.django_db
def test_b3_without_a_trusted_proxy_forwarded_headers_are_ignored(strict_login_throttle):
    behind_proxies(strict_login_throttle, 0)
    assert failed_logins(1, "198.51.100.7", forwarded_for="10.0.0.1") == [400]
    assert failed_logins(1, "198.51.100.7", forwarded_for="10.0.0.2") == [400]
    assert failed_logins(1, "198.51.100.7") == [429]


@pytest.mark.django_db
def test_b3_behind_one_proxy_clients_are_told_apart_by_the_address_the_proxy_appended(strict_login_throttle):
    behind_proxies(strict_login_throttle, 1)
    proxy = "127.0.0.1"
    assert failed_logins(2, proxy, forwarded_for="203.0.113.5") == [400, 400]
    assert failed_logins(1, proxy, forwarded_for="203.0.113.5") == [429]
    # another client behind the same proxy is not locked out by the first one
    assert failed_logins(1, proxy, forwarded_for="203.0.113.6") == [400]
    # a client that prepends a forged address still gets the address the proxy appended
    assert failed_logins(1, proxy, forwarded_for="10.9.9.9, 203.0.113.5") == [429]


def test_b3_production_requires_explicit_csrf_trusted_origins():
    from .test_env import settings_in_subprocess

    env = {"BIM_ENV": "prod", "DJANGO_SECRET_KEY": "x" * 60, "DJANGO_CSRF_TRUSTED_ORIGINS": " "}
    with pytest.raises(subprocess.CalledProcessError) as refused:
        settings_in_subprocess(env, "CSRF_TRUSTED_ORIGINS")
    assert "requires DJANGO_CSRF_TRUSTED_ORIGINS" in refused.value.stderr


def test_b3_production_trusts_x_forwarded_proto_only_behind_a_declared_proxy():
    from .test_env import settings_in_subprocess

    env = {"BIM_ENV": "prod", "DJANGO_SECRET_KEY": "x" * 60, "DJANGO_CSRF_TRUSTED_ORIGINS": "https://bim.example"}
    expr = "(vars().get('SECURE_PROXY_SSL_HEADER'), REST_FRAMEWORK['NUM_PROXIES'])"
    assert settings_in_subprocess(env, expr) == [None, 0]
    assert settings_in_subprocess({**env, "TRUSTED_PROXY_COUNT": "1"}, expr) == [["HTTP_X_FORWARDED_PROTO", "https"], 1]


# --- C2: malformed requests are 4xx, never 500 -------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.xfail(reason="v0.2.0: views assume a JSON object", **XFAIL)
def test_c2_a_json_array_sent_to_login_is_a_400():
    c = Client(raise_request_exception=False)
    r = c.post("/api/auth/login", ["alice", PASSWORD], content_type="application/json")
    assert r.status_code == 400


NUL = "a\x00b"
BAD_BODIES = {
    "array": [],
    "string": "x",
    "null": None,
    "number": 5,
    "numbers": {"name": 5, "description": 5, "username": 5, "password": 5},
    "nul": {"name": NUL, "description": NUL, "username": NUL, "password": NUL},
    "long": {"name": "x" * 5000, "description": "x" * 100_000, "username": "x" * 5000, "password": "x" * 5000},
}


def write_routes():
    from .test_permissions import MATRIX

    routes = [(m, path) for rows in MATRIX.values() for m, path, _, _ in rows if m in {"post", "patch"}]
    routes += [("post", "/api/auth/login"), ("post", "/api/auth/register"), ("post", "/api/auth/logout")]
    ignore_the_body = {"/api/versions/{v}/retry/", "/api/auth/logout"}  # were already safe in v0.2.0
    v020 = pytest.mark.xfail(reason="v0.2.0: views assume a JSON object of strings", **XFAIL)
    return [pytest.param(m, path, marks=[] if path in ignore_the_body else [v020]) for m, path in routes]


@pytest.mark.django_db
@pytest.mark.parametrize(("method", "path"), write_routes())
def test_c2_malformed_bodies_never_cause_a_server_error(request, settings, method, path):
    from .test_permissions import OWNER

    settings.ALLOW_SIGNUP = True
    w = request.getfixturevalue("world")
    errors = {}
    for label, body in BAD_BODIES.items():
        c = Client(raise_request_exception=False)
        if not path.startswith("/api/auth/"):
            c.force_login(w["users"][OWNER])
        r = getattr(c, method)(path.format(**w), body, content_type="application/json")
        if r.status_code >= 500 or (r.status_code >= 400 and r["Content-Type"] != "application/json"):
            errors[label] = r.status_code
    assert errors == {}


@pytest.mark.django_db
@pytest.mark.xfail(reason="v0.2.0: PostgreSQL rejects NUL characters with an unhandled error", **XFAIL)
def test_c2_nul_characters_in_element_filters_are_a_400(request):
    from .test_permissions import OWNER

    w = request.getfixturevalue("world")
    c = Client(raise_request_exception=False)
    c.force_login(w["users"][OWNER])
    for param in ("ifc_class", "storey", "q"):
        r = c.get(f"/api/versions/{w['v']}/elements/", {param: NUL})
        assert r.status_code == 400, param


@pytest.mark.django_db
@pytest.mark.xfail(reason="v0.2.0: a name taken between the check and the insert raises IntegrityError", **XFAIL)
def test_c2_a_model_name_taken_concurrently_is_a_clean_rejection(client, project, ifc_model, monkeypatch):
    from django.db.models import QuerySet

    monkeypatch.setattr(QuerySet, "exists", lambda self: False)  # the other request inserted after our check
    c = Client(raise_request_exception=False)
    c.force_login(project.memberships.get().user)
    created = c.post(f"/api/projects/{project.pk}/models/", {"name": ifc_model.name}, content_type="application/json")
    other = IfcModel.objects.create(project=project, name="Other", created_by=ifc_model.created_by)
    renamed = c.patch(f"/api/models/{other.pk}/", {"name": ifc_model.name}, content_type="application/json")
    assert (created.status_code, renamed.status_code) == (400, 400)
    assert "already exists" in created.json()["detail"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.xfail(reason="v0.2.0: the second of two simultaneous retries raises ValueError", **XFAIL)
def test_c2_two_simultaneous_retries_queue_the_version_once(alice, ifc_model):
    import threading
    import time

    data = demo_bytes()
    version, _ = add_version(ifc_model, alice, [data[: len(data) // 2]], "cut.ifc")
    ingest(version.pk)
    assert ModelVersion.objects.get(pk=version.pk).status == "failed"
    release = threading.Event()

    def hold_row():
        with transaction.atomic():
            ModelVersion.objects.select_for_update().get(pk=version.pk)
            release.wait(20)

    def retry():
        c = Client(raise_request_exception=False)
        c.force_login(alice)
        return c.post(f"/api/versions/{version.pk}/retry/", {}, content_type="application/json").status_code

    holder, _ = in_thread(hold_row)
    time.sleep(0.2)
    runs = [in_thread(retry) for _ in range(2)]
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:  # both requests passed the status check and wait for the row lock
        with connection.cursor() as cur:
            cur.execute("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'")
            if cur.fetchone()[0] >= 2:
                break
        time.sleep(0.05)
    release.set()
    for t, _ in [(holder, None), *runs]:
        t.join(30)
    assert sorted(r.get("value", r.get("error")) for _, r in runs) == [200, 409]
    assert ModelVersion.objects.get(pk=version.pk).status == "queued"

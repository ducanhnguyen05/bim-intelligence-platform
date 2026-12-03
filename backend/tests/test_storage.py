import os
import stat

import pytest

from projects.models import ModelVersion, StoredFile
from projects.services import Conflict, add_version, retry_version
from projects.storage import UploadRejected, absolute_path, inspect_header, relative_path_for, store_upload

from .conftest import DEMO_IFC

IFC4 = b"ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"


@pytest.fixture(autouse=True)
def storage(tmp_path, settings):
    settings.STORAGE_ROOT = tmp_path / "storage"
    return settings.STORAGE_ROOT


def chunks_of(data: bytes, size: int = 7):
    return (data[i : i + size] for i in range(0, len(data), size))


@pytest.mark.parametrize(
    ("head", "status", "code"),
    [
        (b"PK\x03\x04rest-of-zip", 415, "zip"),
        (b"\x89PNG\r\n\x1a\n" + b"\0" * 300, 415, "not_ifc"),
        (b"ISO-10303-21;\nHEADER;\nENDSEC;", 415, "no_schema"),
        (b"ISO-10303-21;\nFILE_SCHEMA(('IFC4X3_RC2'));", 415, "unsupported_schema"),
    ],
)
def test_header_rejections_mirror_the_viewer(head, status, code):
    with pytest.raises(UploadRejected) as e:
        inspect_header(head)
    assert (e.value.status, e.value.code) == (status, code)


@pytest.mark.parametrize("schema", ["IFC2X3", "IFC4", "IFC4X3_ADD2"])
def test_supported_schemas_are_accepted(schema):
    assert inspect_header(f"  ISO-10303-21;\nFILE_SCHEMA(('{schema.lower()}'));".encode()).schema == schema


@pytest.mark.django_db
def test_store_is_content_addressed_read_only_and_deduplicated(storage):
    data = DEMO_IFC.read_bytes()
    a, info = store_upload(chunks_of(data, 4096))
    b, _ = store_upload(chunks_of(data, 1000))
    assert a.pk == b.pk and StoredFile.objects.count() == 1
    assert info.schema == "IFC4"
    path = absolute_path(a)
    assert path == (storage / relative_path_for(a.sha256)).resolve()
    assert path.read_bytes() == data
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o440
    assert list((storage / "tmp").iterdir()) == []  # no temp files left


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("data", "limit", "status", "code"),
    [
        (IFC4, 10, 413, "too_large"),
        (b"", 1000, 400, "empty"),
        (b"PK\x03\x04" + b"x" * 5000, 10**6, 415, "zip"),
    ],
)
def test_rejected_uploads_leave_nothing_behind(storage, data, limit, status, code):
    with pytest.raises(UploadRejected) as e:
        store_upload(chunks_of(data), max_bytes=limit)
    assert (e.value.status, e.value.code) == (status, code)
    assert StoredFile.objects.count() == 0
    assert list((storage / "tmp").iterdir()) == []
    assert not (storage / "ifc").exists()


def test_paths_are_built_from_the_hash_only():
    with pytest.raises(ValueError):
        relative_path_for("../../etc/passwd")
    with pytest.raises(ValueError):
        absolute_path(StoredFile(sha256="../x", size_bytes=1, path="whatever"))


@pytest.mark.django_db
def test_versions_are_numbered_and_identical_uploads_are_idempotent(ifc_model, alice):
    v1, created1 = add_version(ifc_model, alice, chunks_of(DEMO_IFC.read_bytes(), 8192), "house.ifc")
    v2, created2 = add_version(ifc_model, alice, chunks_of(IFC4), "empty.ifc")
    again, created3 = add_version(ifc_model, alice, chunks_of(DEMO_IFC.read_bytes(), 8192), "renamed.ifc")
    assert (created1, created2, created3) == (True, True, False)
    assert (v1.number, v2.number) == (1, 2)
    assert again.pk == v1.pk and again.original_filename == "house.ifc"
    assert v1.status == ModelVersion.Status.QUEUED and v1.ifc_schema == "IFC4"
    assert ModelVersion.objects.count() == 2


@pytest.mark.django_db
def test_same_bytes_in_another_model_reuse_the_blob(project, ifc_model, alice):
    from projects.models import IfcModel

    other = IfcModel.objects.create(project=project, name="Copy", created_by=alice)
    a, _ = add_version(ifc_model, alice, chunks_of(IFC4), "a.ifc")
    b, created = add_version(other, alice, chunks_of(IFC4), "b.ifc")
    assert created and a.pk != b.pk and a.file_id == b.file_id
    assert StoredFile.objects.count() == 1


@pytest.mark.django_db
def test_only_failed_versions_can_be_retried(ifc_model, alice):
    v, _ = add_version(ifc_model, alice, chunks_of(IFC4), "a.ifc")
    with pytest.raises(Conflict):
        retry_version(v)
    ModelVersion.objects.filter(pk=v.pk).update(status="failed", attempts=3, error={"stage": "open"})
    v = retry_version(v)
    assert (v.status, v.attempts, v.error) == ("queued", 0, None)

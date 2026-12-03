"""Ingestion of the local IFC test corpus (corpus/files, not in git and not in CI): `pytest -m corpus`.

For each file: upload -> worker (child process) -> stored rows, compared field by field with the IfcOpenShell
reference samples in tools/reference/out (generate them with tools/reference/extract_reference.py).
Writes bench/results/ingest-v0.4.0.json (earlier releases: ingest-v0.2.0.json, ingest-v0.2.1.json, ingest-v0.3.0.json).
"""

import json
import platform
from datetime import date
from pathlib import Path

import pytest
from django.db.models import Count

from bim import worker
from bim.models import ElementSnapshot
from projects.models import IfcModel
from projects.services import add_version, create_project
from projects.storage import UploadRejected

from .conftest import REPO

CORPUS = REPO / "corpus/files"
REFERENCE = REPO / "tools/reference/out"
RESULTS = REPO / "bench/results/ingest-v0.4.0.json"
FILES = sorted(p.stem for p in CORPUS.glob("*.ifc")) if CORPUS.exists() else []
UNREADABLE = {"kit_road_ifc4x3rc2"}  # IFC4X3_RC2: a pre-release schema IfcOpenShell cannot read

pytestmark = [pytest.mark.corpus, pytest.mark.django_db(transaction=True)]
results: dict[str, dict] = {}


@pytest.fixture(autouse=True)
def storage(tmp_path, settings):
    settings.STORAGE_ROOT = tmp_path / "storage"


def chunks(path: Path, size=1 << 20):
    with path.open("rb") as f:
        while chunk := f.read(size):
            yield chunk


def compare(ref: dict, s: ElementSnapshot) -> dict[str, bool]:
    c = ref["container_indirect"]
    return {
        "ifcClass": s.ifc_class == ref["ifcClass"],
        "name": s.name == ref["name"],
        "description": s.description == ref["description"],
        "container": (c is None and s.container_class is None)
        or (c is not None and (s.container_class, s.container_name) == (c["ifcClass"], c["name"])),
        "materials": s.materials == {"instance": ref["materials_instance"], "type": ref["materials_type"]},
        "psetsInstance": s.psets == ref["psets_instance"],
        "psetsType": s.type_psets == ref["psets_type"],
        "qtosInstance": s.qtos == ref["qtos_instance"],
        "qtosType": s.type_qtos == ref["qtos_type"],
        "type": (ref["type"] or {}).get("globalId") == s.type_global_id,
    }


@pytest.mark.skipif(not FILES, reason="corpus/files is not present")
@pytest.mark.parametrize("name", FILES)
def test_corpus_file(name, alice):
    path = CORPUS / f"{name}.ifc"
    model = IfcModel.objects.create(project=create_project(alice, f"corpus {name}"), name="Model", created_by=alice)
    row = {"file": name, "size_mb": round(path.resolve().stat().st_size / 1e6, 1)}
    if name in UNREADABLE:
        with pytest.raises(UploadRejected) as e:
            add_version(model, alice, chunks(path), path.name)
        row |= {"status": f"rejected at upload ({e.value.code})", "message": e.value.message}
        results[name] = row
        assert e.value.code == "unsupported_schema"
        return

    version, _ = add_version(model, alice, chunks(path), path.name)
    v = worker.claim()
    assert v.pk == version.pk
    worker.run_job(v)
    version.refresh_from_db()
    assert version.status in ("ready", "ready_with_warnings"), version.error

    ref = json.loads((REFERENCE / f"{name}.json").read_text())
    stored_gids = set(ElementSnapshot.objects.filter(version=version).values_list("global_id", flat=True))
    missing = set(ref["element_globalids"]) - stored_gids
    snaps = {
        s.global_id: s
        for s in ElementSnapshot.objects.filter(version=version, global_id__in=[r["globalId"] for r in ref["sample"]])
    }
    fields = [compare(r, snaps[r["globalId"]]) for r in ref["sample"]]
    agreement = {k: round(100 * sum(f[k] for f in fields) / len(fields), 1) for k in fields[0]}
    duplicates = (
        ElementSnapshot.objects.filter(version=version)
        .values("global_id")
        .annotate(n=Count("id"))
        .filter(n__gt=1)
        .count()
    )
    row |= {
        "status": version.status,
        "schema": version.ifc_schema,
        "records": version.stats["records"],
        "elements": version.stats["elements"],
        "reference_elements": ref["elements_with_geometry"],
        "missing_reference_elements": len(missing),
        "sample_agreement_pct": agreement,
        "warnings": [w["code"] for w in version.warnings],
        "timing": version.stats["timing"],
        "peak_rss_mb": version.stats["peak_rss_mb"],
    }
    results[name] = row
    assert not missing, sorted(missing)[:5]
    assert duplicates == 0
    assert all(v == 100.0 for v in agreement.values()), agreement


def test_write_results():
    if not results:
        pytest.skip("no corpus results")
    RESULTS.write_text(
        json.dumps(
            {
                "date": date.today().isoformat(),
                "what": "v0.4.0 corpus ingestion: upload -> worker child process (default limits) -> PostgreSQL, "
                "stored rows compared with the IfcOpenShell reference samples (50 per file)",
                "environment": f"Linux VM, Python {platform.python_version()}, PostgreSQL 14, single worker",
                "results": [results[k] for k in sorted(results)],
            },
            indent=1,
        )
        + "\n"
    )

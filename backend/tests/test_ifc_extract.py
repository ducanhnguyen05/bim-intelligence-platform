"""Extraction tests against the synthetic demo model (tools/fixtures/make_demo_house.py).

demo-house.expected.json was produced by IfcOpenShell's own utilities when the fixture was generated,
independently of this module, so it is a golden reference.
"""

import json
import math
from pathlib import Path

import ifcopenshell
import ifcopenshell.util.element as E
import pytest

from bim.ifc_extract import ExtractionError, extract, plain

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "apps/viewer/tests/fixtures/demo-house.ifc"
EXPECTED = json.loads((REPO / "apps/viewer/tests/fixtures/demo-house.expected.json").read_text())


@pytest.fixture(scope="module")
def demo():
    return extract(FIXTURE)


def by_gid(result):
    return {r["global_id"]: r for r in result.records}


def test_file_level_metadata(demo):
    assert demo.schema == "IFC4"
    assert demo.schema_identifier == "IFC4"
    assert demo.length_unit_scale == 1.0
    assert demo.warnings == []


def test_every_expected_element_matches_the_golden_values(demo):
    got = by_gid(demo)
    for exp in EXPECTED["elements"]:
        r = got[exp["globalId"]]
        assert r["ifc_class"] == exp["ifcClass"]
        assert r["name"] == exp["name"]
        assert r["description"] == exp["description"]
        assert r["container_name"] == exp["container"]
        assert (
            r["materials"]["instance"] + [m for m in r["materials"]["type"] if m not in r["materials"]["instance"]]
            == exp["materials"]
        )
        assert r["psets"] == exp["psets_instance"]
        assert r["type_psets"] == exp["psets_type"]
        assert r["qtos"] == exp["qtos_instance"]
        assert r["has_body"] is True
        assert r["is_opening"] is False and r["is_spatial"] is False


def test_storeys_and_spatial_elements(demo):
    got = by_gid(demo)
    for storey in EXPECTED["storeys"]:
        assert got[storey["globalId"]]["is_spatial"] is True
        assert got[storey["globalId"]]["storey_global_id"] == storey["globalId"]  # a storey is its own storey
        for gid in storey["elements"]:
            assert got[gid]["storey_global_id"] == storey["globalId"]
            assert got[gid]["storey_name"] == storey["name"]
    classes = sorted(r["ifc_class"] for r in demo.records if r["is_spatial"])
    assert classes == ["IFCBUILDING", "IFCBUILDINGSTOREY", "IFCBUILDINGSTOREY", "IFCSITE"]
    # spatial parents: storey -> building -> site
    storey = got[EXPECTED["storeys"][0]["globalId"]]
    assert storey["container_class"] == "IFCBUILDING"


def test_type_information_is_kept_apart_from_instance_data(demo):
    wall = by_gid(demo)["2JQO_WuGUb7Ug_dee0UOl7"]  # Wall South
    assert wall["type_class"] == "IFCWALLTYPE"
    assert wall["type_global_id"]
    assert "Pset_WallCommon" in wall["psets"] and "Pset_WallCommon" in wall["type_psets"]
    assert wall["psets"]["Pset_WallCommon"] != wall["type_psets"]["Pset_WallCommon"]


def test_records_are_in_step_order_and_deterministic(demo):
    steps = [r["step_id"] for r in demo.records]
    assert steps == sorted(steps)
    assert extract(FIXTURE).records == demo.records


def test_stats(demo):
    assert demo.stats["elements"] == len(EXPECTED["elements"]) == 7
    assert demo.stats["records"] == 11
    assert demo.stats["pct_with_storey"] == 100.0
    assert demo.stats["pct_with_material"] == 100.0
    assert demo.stats["by_class"]["IFCWALL"] == 4


def _with_copies(tmp_path, *global_ids):
    """Demo model plus one copy of Wall South per given GlobalId (written after the original)."""
    f = ifcopenshell.open(str(FIXTURE))
    wall = f.by_guid("2JQO_WuGUb7Ug_dee0UOl7")
    for gid in global_ids:
        copy = E.copy(f, wall)
        copy.GlobalId = gid
    out = tmp_path / "edited.ifc"
    f.write(str(out))
    return out


def test_duplicate_global_id_keeps_the_lowest_step_id(tmp_path):
    result = extract(_with_copies(tmp_path, "2JQO_WuGUb7Ug_dee0UOl7"))
    walls = [r for r in result.records if r["global_id"] == "2JQO_WuGUb7Ug_dee0UOl7"]
    assert len(walls) == 1
    [w] = result.warnings
    assert w["code"] == "duplicate_global_id" and w["kept_step_id"] == walls[0]["step_id"] < w["skipped_step_id"]


def test_invalid_global_id_is_skipped_with_a_warning(tmp_path):
    result = extract(_with_copies(tmp_path, "not-a-global-id"))
    assert all(r["global_id"] != "not-a-global-id" for r in result.records)
    assert [w["code"] for w in result.warnings] == ["invalid_global_id"]


def test_unsupported_schema_is_a_readable_error(tmp_path):
    p = tmp_path / "road.ifc"
    p.write_text("ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4X3_RC2'));\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n")
    with pytest.raises(ExtractionError) as e:
        extract(p)
    assert (e.value.stage, e.value.code) == ("schema", "unsupported_schema")
    assert "IFC4X3_RC2" in e.value.message


def test_unreadable_file_is_a_readable_error_without_paths(tmp_path):
    p = tmp_path / "secret-dir" / "x.ifc"
    p.parent.mkdir()
    p.write_bytes(b"\x00\x01 not a step file at all")
    with pytest.raises(ExtractionError) as e:
        extract(p)
    assert (e.value.stage, e.value.code) == ("open", "unreadable")
    assert "secret-dir" not in e.value.message


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (True, True),
        (3, 3),
        (2.5, 2.5),
        ("a\x00b", "ab"),
        ((1, 2), "1, 2"),
    ],
)
def test_plain_values_are_jsonb_safe(value, expected):
    assert plain(value) == expected


def test_plain_non_finite_floats_become_strings():
    assert plain(math.nan) == "nan"
    assert plain(math.inf) == "inf"


def test_a_truncated_file_is_rejected_not_partially_read(tmp_path):
    # IfcOpenShell itself opens a cut-off file without error and returns only part of the model.
    data = FIXTURE.read_bytes()
    p = tmp_path / "cut.ifc"
    p.write_bytes(data[: len(data) // 2])
    with pytest.raises(ExtractionError) as e:
        extract(p)
    assert (e.value.stage, e.value.code) == ("open", "truncated")

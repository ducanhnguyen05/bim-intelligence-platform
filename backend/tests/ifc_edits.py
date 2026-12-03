"""Scripted edits of the demo model, used to test what happens when a revised model is uploaded."""

from __future__ import annotations

import json

import ifcopenshell
import ifcopenshell.api.pset
import ifcopenshell.api.root
import ifcopenshell.util.element as E

from .conftest import DEMO_IFC, REPO

EXPECTED = json.loads((REPO / "apps/viewer/tests/fixtures/demo-house.expected.json").read_text())
GID = {e["name"]: e["globalId"] for e in EXPECTED["elements"]}
WALL_SOUTH, WALL_EAST, COLUMN = GID["Wall South"], GID["Wall East"], GID["Column C1"]
NEW_COLUMN = "3ZYW59sxj8lei475l7EhLU"  # fixed GlobalId for the added column
MINIMAL_IFC4 = (
    b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('','',(''),(''),'','','');\n"
    b"FILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"
)


def demo_bytes() -> bytes:
    return DEMO_IFC.read_bytes()


def revised_demo(tmp_path) -> bytes:
    """Demo model with: Wall East deleted, Wall South's Pset_WallCommon.Reference changed, a column added."""
    f = ifcopenshell.open(str(DEMO_IFC))
    ifcopenshell.api.root.remove_product(f, product=f.by_guid(WALL_EAST))
    wall = f.by_guid(WALL_SOUTH)
    pset_id = E.get_psets(wall, psets_only=True, should_inherit=False)["Pset_WallCommon"]["id"]
    ifcopenshell.api.pset.edit_pset(f, pset=f.by_id(pset_id), properties={"Reference": "W-01-rev"})
    E.copy(f, f.by_guid(COLUMN)).GlobalId = NEW_COLUMN
    out = tmp_path / "revised.ifc"
    f.write(str(out))
    return out.read_bytes()


def truncated_demo() -> bytes:
    data = demo_bytes()
    return data[: len(data) // 2]

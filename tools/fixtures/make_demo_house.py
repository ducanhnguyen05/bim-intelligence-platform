"""Generates the synthetic IFC4 test model used by the end-to-end tests and the README demo.

The model is invented for this project (MIT, no client data) and is deterministic: fixed GlobalIds and a
fixed header timestamp, so re-running the script produces the same bytes.

It is built to exercise every field of the property panel:
  - instance AND type-inherited property sets (walls share an IfcWallType with its own Pset_WallCommon)
  - quantity sets (walls, ground slab)
  - materials: a layer set inherited from the wall type, plain IfcMaterial on slabs and the column
  - a present Description on one wall and absent Descriptions elsewhere
  - an element with no property sets at all (the column)
  - two storeys, so storey-level isolate can be tested

Run with the IfcOpenShell venv:
  python -I tools/fixtures/make_demo_house.py apps/viewer/tests/fixtures/demo-house.ifc
Writes <out>.ifc and <out-stem>.expected.json (values the tests assert against).
"""

from __future__ import annotations

import json
import random
import sys
import uuid
from pathlib import Path

import numpy as np
import ifcopenshell
import ifcopenshell.api.aggregate
import ifcopenshell.api.context
import ifcopenshell.api.geometry
import ifcopenshell.api.material
import ifcopenshell.api.profile
import ifcopenshell.api.pset
import ifcopenshell.api.root
import ifcopenshell.api.spatial
import ifcopenshell.api.type
import ifcopenshell.api.unit
import ifcopenshell.guid

RNG = random.Random(20261203)


def fixed_guid() -> str:
    return ifcopenshell.guid.compress(uuid.UUID(int=RNG.getrandbits(128)).hex)


def place(f, product, x=0.0, y=0.0, z=0.0, rot_deg=0.0):
    m = np.eye(4)
    a = np.radians(rot_deg)
    m[0, 0], m[0, 1], m[1, 0], m[1, 1] = np.cos(a), -np.sin(a), np.sin(a), np.cos(a)
    m[:3, 3] = [x, y, z]
    ifcopenshell.api.geometry.edit_object_placement(f, product=product, matrix=m, is_si=True)


def main(out: Path) -> None:
    f = ifcopenshell.file(schema="IFC4")
    create = lambda cls, name=None, **kw: ifcopenshell.api.root.create_entity(f, ifc_class=cls, name=name, **kw)

    project = create("IfcProject", "Demo House")
    length = ifcopenshell.api.unit.add_si_unit(f, unit_type="LENGTHUNIT")
    area = ifcopenshell.api.unit.add_si_unit(f, unit_type="AREAUNIT")
    volume = ifcopenshell.api.unit.add_si_unit(f, unit_type="VOLUMEUNIT")
    ifcopenshell.api.unit.assign_unit(f, units=[length, area, volume])
    model = ifcopenshell.api.context.add_context(f, context_type="Model")
    body = ifcopenshell.api.context.add_context(
        f, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=model
    )

    site = create("IfcSite", "Demo Site")
    building = create("IfcBuilding", "Demo Building")
    ground = create("IfcBuildingStorey", "Ground Floor")
    first = create("IfcBuildingStorey", "First Floor")
    ground.Elevation, first.Elevation = 0.0, 3.2
    ifcopenshell.api.aggregate.assign_object(f, products=[site], relating_object=project)
    ifcopenshell.api.aggregate.assign_object(f, products=[building], relating_object=site)
    ifcopenshell.api.aggregate.assign_object(f, products=[ground, first], relating_object=building)
    for p, z in ((site, 0), (building, 0), (ground, 0), (first, 3.2)):
        place(f, p, z=z)

    # Materials
    concrete30 = ifcopenshell.api.material.add_material(f, name="Concrete C30/37", category="concrete")
    concrete25 = ifcopenshell.api.material.add_material(f, name="Concrete C25/30", category="concrete")
    steel = ifcopenshell.api.material.add_material(f, name="Steel S355", category="steel")

    # Wall type with type-level psets and a layer set
    wall_type = create("IfcWallType", "WT-200 Concrete", predefined_type="STANDARD")
    layer_set = ifcopenshell.api.material.add_material_set(f, name="Concrete 200", set_type="IfcMaterialLayerSet")
    layer = ifcopenshell.api.material.add_layer(f, layer_set=layer_set, material=concrete30)
    ifcopenshell.api.material.edit_layer(f, layer=layer, attributes={"LayerThickness": 0.2})
    ifcopenshell.api.material.assign_material(f, products=[wall_type], type="IfcMaterialLayerSet", material=layer_set)
    tp = ifcopenshell.api.pset.add_pset(f, product=wall_type, name="Pset_WallCommon")
    ifcopenshell.api.pset.edit_pset(f, pset=tp, properties={"IsExternal": True, "FireRating": "REI 60", "ThermalTransmittance": 0.28})

    walls = []
    spec = [  # name, x, y, rotation, length, description
        ("Wall South", 0, 0, 0, 10.0, "South facade wall"),
        ("Wall East", 10, 0, 90, 8.0, None),
        ("Wall North", 10, 8, 180, 10.0, None),
        ("Wall West", 0, 8, 270, 8.0, None),
    ]
    for i, (name, x, y, rot, length_m, desc) in enumerate(spec, start=1):
        w = create("IfcWall", name, predefined_type="SOLIDWALL")
        w.Description = desc
        rep = ifcopenshell.api.geometry.add_wall_representation(f, context=body, length=length_m, height=3.0, thickness=0.2)
        ifcopenshell.api.geometry.assign_representation(f, product=w, representation=rep)
        place(f, w, x, y, 0, rot)
        ifcopenshell.api.type.assign_type(f, related_objects=[w], relating_type=wall_type)
        ps = ifcopenshell.api.pset.add_pset(f, product=w, name="Pset_WallCommon")
        ifcopenshell.api.pset.edit_pset(f, pset=ps, properties={"Reference": f"W-0{i}", "LoadBearing": True})
        q = ifcopenshell.api.pset.add_qto(f, product=w, name="Qto_WallBaseQuantities")
        ifcopenshell.api.pset.edit_qto(f, qto=q, properties={"Length": length_m, "Height": 3.0, "Width": 0.2, "NetVolume": round(length_m * 3.0 * 0.2, 3)})
        walls.append(w)
    for w in walls:  # one at a time: with several products the API iterates a set (non-deterministic order)
        ifcopenshell.api.spatial.assign_container(f, products=[w], relating_structure=ground)

    def slab(name, z, storey, depth, desc=None):
        s = create("IfcSlab", name, predefined_type="FLOOR")
        s.Description = desc
        profile = f.create_entity(
            "IfcArbitraryClosedProfileDef", ProfileType="AREA",
            OuterCurve=f.create_entity("IfcPolyline", Points=[f.createIfcCartesianPoint(p) for p in ((0.0, 0.0), (10.0, 0.0), (10.0, 8.0), (0.0, 8.0), (0.0, 0.0))]),
        )
        rep = ifcopenshell.api.geometry.add_profile_representation(f, context=body, profile=profile, depth=depth)
        ifcopenshell.api.geometry.assign_representation(f, product=s, representation=rep)
        place(f, s, 0, 0, z)
        ifcopenshell.api.material.assign_material(f, products=[s], type="IfcMaterial", material=concrete25)
        ifcopenshell.api.spatial.assign_container(f, products=[s], relating_structure=storey)
        return s

    ground_slab = slab("Ground Slab", -0.25, ground, 0.25, "Ground-bearing slab")
    ps = ifcopenshell.api.pset.add_pset(f, product=ground_slab, name="Pset_SlabCommon")
    ifcopenshell.api.pset.edit_pset(f, pset=ps, properties={"IsExternal": False, "LoadBearing": True, "Reference": "S-00"})
    q = ifcopenshell.api.pset.add_qto(f, product=ground_slab, name="Qto_SlabBaseQuantities")
    ifcopenshell.api.pset.edit_qto(f, qto=q, properties={"Width": 0.25, "NetArea": 80.0, "NetVolume": 20.0})
    first_slab = slab("First Floor Slab", 3.0, first, 0.2)
    ps = ifcopenshell.api.pset.add_pset(f, product=first_slab, name="Pset_SlabCommon")
    ifcopenshell.api.pset.edit_pset(f, pset=ps, properties={"IsExternal": False, "LoadBearing": True, "Reference": "S-01"})

    # Column with no property sets at all (tests the empty state of the panel)
    column = create("IfcColumn", "Column C1", predefined_type="COLUMN")
    prof = ifcopenshell.api.profile.add_parameterized_profile(f, ifc_class="IfcRectangleProfileDef")
    prof.ProfileType, prof.XDim, prof.YDim = "AREA", 0.3, 0.3
    rep = ifcopenshell.api.geometry.add_profile_representation(f, context=body, profile=prof, depth=2.8)
    ifcopenshell.api.geometry.assign_representation(f, product=column, representation=rep)
    place(f, column, 5.0, 4.0, 3.2)
    ifcopenshell.api.material.assign_material(f, products=[column], type="IfcMaterial", material=steel)
    ifcopenshell.api.spatial.assign_container(f, products=[column], relating_structure=first)

    # Deterministic output: IfcOpenShell builds some relationship member lists from Python sets,
    # so their order varies between runs. Sort them by entity id.
    for rel in f.by_type("IfcRelationship"):
        for attr in ("RelatedElements", "RelatedObjects"):
            members = getattr(rel, attr, None)
            if isinstance(members, tuple) and len(members) > 1:
                setattr(rel, attr, tuple(sorted(members, key=lambda e: e.id())))
    for ua in f.by_type("IfcUnitAssignment"):
        ua.Units = tuple(sorted(ua.Units, key=lambda e: e.id()))
    # Deterministic GlobalIds and header
    for e in sorted(f.by_type("IfcRoot"), key=lambda e: e.id()):
        e.GlobalId = fixed_guid()
    f.wrapped_data.header.file_name.name = out.name
    f.wrapped_data.header.file_name.time_stamp = "2026-12-03T00:00:00"
    f.wrapped_data.header.file_name.author = ("BIM Intelligence Platform test fixture",)
    f.wrapped_data.header.file_name.organization = ("BIM Intelligence Platform",)
    f.wrapped_data.header.file_name.originating_system = "BIM Intelligence Platform tools/fixtures/make_demo_house.py"
    f.wrapped_data.header.file_name.preprocessor_version = f"IfcOpenShell {ifcopenshell.version}"
    out.parent.mkdir(parents=True, exist_ok=True)
    f.write(str(out))

    # Expected values, re-read through IfcOpenShell's own utilities (independent of the viewer)
    import ifcopenshell.util.element as ue

    g = ifcopenshell.open(str(out))
    elements = []
    for e in sorted(g.by_type("IfcElement"), key=lambda e: e.Name):
        t = ue.get_type(e)
        mats = []
        for m in (ue.get_material(e, should_inherit=True),):
            if m is None:
                continue
            if m.is_a("IfcMaterialLayerSetUsage"):
                m = m.ForLayerSet
            if m.is_a("IfcMaterial"):
                mats.append(m.Name)
            elif m.is_a("IfcMaterialLayerSet"):
                mats += [l.Material.Name for l in m.MaterialLayers]
        elements.append({
            "globalId": e.GlobalId,
            "ifcClass": e.is_a().upper(),
            "name": e.Name,
            "description": e.Description,
            "container": ue.get_container(e).Name,
            "materials": mats,
            "psets_instance": ue.get_psets(e, psets_only=True, should_inherit=False),
            "psets_type": ue.get_psets(t, psets_only=True) if t else {},
            "qtos_instance": ue.get_psets(e, qtos_only=True, should_inherit=False),
        })
    for el in elements:  # drop IfcOpenShell's internal "id" keys
        for k in ("psets_instance", "psets_type", "qtos_instance"):
            for props in el[k].values():
                props.pop("id", None)
    storeys = [{"globalId": s.GlobalId, "name": s.Name, "elements": sorted(e.GlobalId for e in ue.get_decomposition(s))} for s in g.by_type("IfcBuildingStorey")]
    expected = {"schema": g.schema, "elements": elements, "storeys": storeys}
    out.with_name(out.stem + ".expected.json").write_text(json.dumps(expected, indent=1) + "\n")
    print(f"wrote {out} ({out.stat().st_size} bytes), {len(elements)} elements")


if __name__ == "__main__":
    main(Path(sys.argv[1]))

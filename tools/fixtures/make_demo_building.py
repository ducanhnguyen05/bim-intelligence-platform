"""Generates the synthetic IFC4 building used by the optional demonstration data (`manage.py seed_demo`).

"Riverside Clinic" is invented for this project (MIT, no client data): a two-storey building with structure,
doors and windows, and the electrical, lighting, plumbing and ventilation installations that the demo tasks
refer to. Deterministic: fixed GlobalIds and header timestamp, so re-running produces the same bytes.

Run with the backend's Python environment (IfcOpenShell + NumPy):
  backend/.venv/bin/python -I tools/fixtures/make_demo_building.py backend/demo/demo-building.ifc
"""

from __future__ import annotations

import random
import sys
import uuid
from pathlib import Path

import ifcopenshell
import ifcopenshell.api.aggregate
import ifcopenshell.api.context
import ifcopenshell.api.geometry
import ifcopenshell.api.material
import ifcopenshell.api.profile
import ifcopenshell.api.pset
import ifcopenshell.api.root
import ifcopenshell.api.spatial
import ifcopenshell.api.unit
import ifcopenshell.guid
import numpy as np

RNG = random.Random(20261215)
LENGTH, WIDTH, STOREY_HEIGHT, WALL = 24.0, 12.0, 3.4, 0.25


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

    def create(cls, name, **kw):
        return ifcopenshell.api.root.create_entity(f, ifc_class=cls, name=name, **kw)

    project = create("IfcProject", "Riverside Clinic")
    units = [ifcopenshell.api.unit.add_si_unit(f, unit_type=t) for t in ("LENGTHUNIT", "AREAUNIT", "VOLUMEUNIT")]
    ifcopenshell.api.unit.assign_unit(f, units=units)
    model = ifcopenshell.api.context.add_context(f, context_type="Model")
    body = ifcopenshell.api.context.add_context(
        f, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=model
    )

    site = create("IfcSite", "Riverside Site")
    building = create("IfcBuilding", "Riverside Clinic")
    ground = create("IfcBuildingStorey", "Ground Floor")
    first = create("IfcBuildingStorey", "First Floor")
    ground.Elevation, first.Elevation = 0.0, STOREY_HEIGHT
    ifcopenshell.api.aggregate.assign_object(f, products=[site], relating_object=project)
    ifcopenshell.api.aggregate.assign_object(f, products=[building], relating_object=site)
    ifcopenshell.api.aggregate.assign_object(f, products=[ground], relating_object=building)
    ifcopenshell.api.aggregate.assign_object(f, products=[first], relating_object=building)
    for p, z in ((site, 0), (building, 0), (ground, 0), (first, STOREY_HEIGHT)):
        place(f, p, z=z)

    materials = {
        name: ifcopenshell.api.material.add_material(f, name=name, category=cat)
        for name, cat in (
            ("Concrete C30/37", "concrete"),
            ("Concrete C25/30", "concrete"),
            ("Brick", "brick"),
            ("Gypsum board", "gypsum"),
            ("Steel S355", "steel"),
            ("Aluminium", "aluminium"),
            ("Oak", "wood"),
            ("Galvanised steel", "steel"),
            ("Ceramic", "ceramic"),
        )
    }

    def finish(product, storey, material=None, pset=None, props=None):
        if material:
            ifcopenshell.api.material.assign_material(f, products=[product], type="IfcMaterial", material=materials[material])
        if pset:
            ps = ifcopenshell.api.pset.add_pset(f, product=product, name=pset)
            ifcopenshell.api.pset.edit_pset(f, pset=ps, properties=props)
        ifcopenshell.api.spatial.assign_container(f, products=[product], relating_structure=storey)
        return product

    def box(cls, name, storey, x, y, z, dx, dy, dz, predefined=None, **kw):
        """An axis-aligned box element: (x, y) is its centre, z its base relative to the storey."""
        e = create(cls, name, predefined_type=predefined) if predefined else create(cls, name)
        prof = ifcopenshell.api.profile.add_parameterized_profile(f, ifc_class="IfcRectangleProfileDef")
        prof.ProfileType, prof.XDim, prof.YDim = "AREA", dx, dy
        rep = ifcopenshell.api.geometry.add_profile_representation(f, context=body, profile=prof, depth=dz)
        ifcopenshell.api.geometry.assign_representation(f, product=e, representation=rep)
        place(f, e, x, y, z + storey.Elevation)
        return finish(e, storey, **kw)

    def wall(name, storey, x, y, rot, length, ref, external=True, thickness=WALL, height=STOREY_HEIGHT - 0.25):
        w = create("IfcWall", name, predefined_type="SOLIDWALL")
        rep = ifcopenshell.api.geometry.add_wall_representation(f, context=body, length=length, height=height, thickness=thickness)
        ifcopenshell.api.geometry.assign_representation(f, product=w, representation=rep)
        place(f, w, x, y, storey.Elevation, rot)
        finish(
            w, storey, "Brick" if external else "Gypsum board", "Pset_WallCommon",
            {"Reference": ref, "IsExternal": external, "LoadBearing": external, "FireRating": "REI 60" if external else "EI 30"},
        )
        q = ifcopenshell.api.pset.add_qto(f, product=w, name="Qto_WallBaseQuantities")
        ifcopenshell.api.pset.edit_qto(f, qto=q, properties={"Length": length, "Height": height, "Width": thickness})
        return w

    def slab(name, storey, z, depth, ref, predefined="FLOOR"):
        s = create("IfcSlab", name, predefined_type=predefined)
        pts = ((0.0, 0.0), (LENGTH, 0.0), (LENGTH, WIDTH), (0.0, WIDTH), (0.0, 0.0))
        profile = f.create_entity(
            "IfcArbitraryClosedProfileDef", ProfileType="AREA",
            OuterCurve=f.create_entity("IfcPolyline", Points=[f.createIfcCartesianPoint(p) for p in pts]),
        )
        rep = ifcopenshell.api.geometry.add_profile_representation(f, context=body, profile=profile, depth=depth)
        ifcopenshell.api.geometry.assign_representation(f, product=s, representation=rep)
        place(f, s, 0, 0, storey.Elevation + z)
        finish(s, storey, "Concrete C25/30", "Pset_SlabCommon", {"Reference": ref, "LoadBearing": True, "IsExternal": predefined == "ROOF"})
        q = ifcopenshell.api.pset.add_qto(f, product=s, name="Qto_SlabBaseQuantities")
        ifcopenshell.api.pset.edit_qto(f, qto=q, properties={"Width": depth, "NetArea": LENGTH * WIDTH})
        return s

    for storey, level in ((ground, "G"), (first, "1")):
        # Facade walls (counter-clockwise), an interior corridor wall and a partition.
        wall(f"Facade wall south {level}", storey, 0, 0, 0, LENGTH, f"W-{level}-01")
        wall(f"Facade wall east {level}", storey, LENGTH, 0, 90, WIDTH, f"W-{level}-02")
        wall(f"Facade wall north {level}", storey, LENGTH, WIDTH, 180, LENGTH, f"W-{level}-03")
        wall(f"Facade wall west {level}", storey, 0, WIDTH, 270, WIDTH, f"W-{level}-04")
        wall(f"Corridor wall {level}", storey, 0, 7.0, 0, LENGTH, f"W-{level}-05", external=False, thickness=0.12)
        wall(f"Partition {level}", storey, 12.0, 0, 90, 7.0, f"W-{level}-06", external=False, thickness=0.12)

        # Windows in the south facade, doors to the rooms.
        for i, x in enumerate((3.0, 7.5, 16.5, 21.0), start=1):
            box("IfcWindow", f"Window {level}-{i:02d}", storey, x, -0.02, 0.9, 1.6, 0.1, 1.5, "WINDOW",
                material="Aluminium", pset="Pset_WindowCommon",
                props={"Reference": f"WIN-{level}-{i:02d}", "IsExternal": True, "ThermalTransmittance": 0.9})
        for i, x in enumerate((5.0, 19.0), start=1):
            box("IfcDoor", f"Door {level}-{i:02d}", storey, x, 7.0, 0.0, 1.0, 0.14, 2.1, "DOOR",
                material="Oak", pset="Pset_DoorCommon",
                props={"Reference": f"D-{level}-{i:02d}", "IsExternal": False, "FireRating": "EI 30"})

        # Lighting, sockets and a switch per room; a cable tray along the corridor.
        for i, (x, y) in enumerate(((6.0, 3.5), (18.0, 3.5), (6.0, 9.5), (18.0, 9.5)), start=1):
            box("IfcLightFixture", f"Ceiling light {level}-{i:02d}", storey, x, y, STOREY_HEIGHT - 0.35, 1.2, 0.3, 0.08,
                "DIRECTIONSOURCE", material="Aluminium", pset="Pset_LightFixtureTypeCommon",
                props={"Reference": f"LF-{level}-{i:02d}", "TotalWattage": 36.0})
        for i, (x, y) in enumerate(((2.0, 0.2), (14.0, 0.2), (22.0, 6.8)), start=1):
            box("IfcOutlet", f"Socket outlet {level}-{i:02d}", storey, x, y, 0.3, 0.08, 0.05, 0.08, "POWEROUTLET",
                pset="Pset_OutletTypeCommon", props={"Reference": f"SO-{level}-{i:02d}", "NumberOfSockets": 2})
        box("IfcSwitchingDevice", f"Light switch {level}-01", storey, 4.2, 6.85, 1.05, 0.08, 0.05, 0.08, "TOGGLESWITCH",
            pset="Pset_SwitchingDeviceTypeCommon", props={"Reference": f"SW-{level}-01", "NumberOfGangs": 2})
        box("IfcCableCarrierSegment", f"Cable tray {level}", storey, LENGTH / 2, 7.6, STOREY_HEIGHT - 0.6, LENGTH - 1.0, 0.3, 0.08,
            "CABLETRAYSEGMENT", material="Galvanised steel", pset="Pset_CableCarrierSegmentTypeCommon",
            props={"Reference": f"CT-{level}-01"})
        for i, x in enumerate((6.0, 18.0), start=1):
            box("IfcAirTerminal", f"Supply air diffuser {level}-{i:02d}", storey, x, 5.5, STOREY_HEIGHT - 0.32, 0.6, 0.6, 0.05,
                "DIFFUSER", material="Galvanised steel", pset="Pset_AirTerminalTypeCommon",
                props={"Reference": f"AT-{level}-{i:02d}"})
        box("IfcSanitaryTerminal", f"Washbasin {level}-01", storey, 23.0, 10.0, 0.8, 0.6, 0.45, 0.2, "WASHHANDBASIN",
            material="Ceramic", pset="Pset_SanitaryTerminalTypeCommon", props={"Reference": f"SAN-{level}-01"})

    # Structure: columns along the corridor, floor and roof slabs.
    for i, x in enumerate((6.0, 12.0, 18.0), start=1):
        for storey, level in ((ground, "G"), (first, "1")):
            box("IfcColumn", f"Column {level}-C{i}", storey, x, 7.6 + 0.6, 0.0, 0.3, 0.3, STOREY_HEIGHT - 0.25, "COLUMN",
                material="Concrete C30/37", pset="Pset_ColumnCommon", props={"Reference": f"C-{level}-{i}", "LoadBearing": True})
    slab("Ground floor slab", ground, -0.25, 0.25, "S-G")
    slab("First floor slab", first, -0.25, 0.25, "S-1")
    slab("Roof slab", first, STOREY_HEIGHT - 0.25, 0.25, "S-R", predefined="ROOF")
    box("IfcElectricDistributionBoard", "Main distribution board", ground, 1.0, 11.6, 0.4, 0.8, 0.25, 1.8,
        "DISTRIBUTIONBOARD", material="Steel S355", pset="Pset_ElectricDistributionBoardTypeCommon",
        props={"Reference": "MDB-01"})

    # Deterministic output (see make_demo_house.py): sorted relationship members, fixed GlobalIds and header.
    for rel in f.by_type("IfcRelationship"):
        for attr in ("RelatedElements", "RelatedObjects"):
            members = getattr(rel, attr, None)
            if isinstance(members, tuple) and len(members) > 1:
                setattr(rel, attr, tuple(sorted(members, key=lambda e: e.id())))
    for ua in f.by_type("IfcUnitAssignment"):
        ua.Units = tuple(sorted(ua.Units, key=lambda e: e.id()))
    for e in sorted(f.by_type("IfcRoot"), key=lambda e: e.id()):
        e.GlobalId = fixed_guid()
    header = f.wrapped_data.header.file_name
    header.name = out.name
    header.time_stamp = "2026-12-15T00:00:00"
    header.author = ("BIM Intelligence Platform demo data",)
    header.organization = ("BIM Intelligence Platform",)
    header.originating_system = "BIM Intelligence Platform tools/fixtures/make_demo_building.py"
    header.preprocessor_version = f"IfcOpenShell {ifcopenshell.version}"
    out.parent.mkdir(parents=True, exist_ok=True)
    f.write(str(out))
    print(f"{out}: {len(f.by_type('IfcElement'))} elements")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))

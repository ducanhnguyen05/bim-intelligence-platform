"""Generates "Harbour Workshop", the synthetic IFC4 building of the v0.6.0 service demo (`manage.py seed_harbour_demo`).

Invented for this project (MIT, no client data, no real products): a two-storey harbour maintenance workshop with a
plant deck, and the equipment that facility management looks after: an air handling unit and its filter, a
circulation pump, a distribution board, emergency lights, smoke detectors, a fire door and windows. Property sets and
manufacturer data are synthetic.

Three versions tell one story across model revisions:
  v1  the building as handed over;
  v2  smoke detector SD-02 is missing (removed in a bad export) and emergency light EL-02 is exported as IfcLamp
      (the same GlobalId with another class: its identity needs review);
  v3  SD-02 is back with its GlobalId (its location stays held until a person confirms it); EL-02 is a light
      fixture again (another class change: still for an owner or manager to review).
A fourth variant, "duplicate" (two elements with the GlobalId of SD-01), is invalid on purpose and only built by the
tests; it is never written to the demo folder.

Deterministic: every element's GlobalId comes from its key, other GlobalIds from a seeded generator, the header is
fixed, so re-running produces the same bytes (for the pinned IfcOpenShell version).

Run with the backend's Python environment:
  backend/.venv/bin/python -I tools/fixtures/make_harbour_workshop.py backend/demo
"""

from __future__ import annotations

import json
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

NAME = "harbour-workshop"
VERSIONS = ("v1", "v2", "v3")
NAMESPACE = uuid.UUID("6b0f5a52-8d3e-4c1a-9f57-3e2d1c0b0a99")  # fixed: element GlobalIds never change
LENGTH, WIDTH, WALL = 30.0, 14.0, 0.25
GROUND_HEIGHT, DECK_HEIGHT = 4.5, 3.2
FIRE_WALL_X = 20.0  # workshop (west) | store and plant room (east)
MAKER = "Synthetic Equipment Co. (demo)"

# key: (class, predefined type, name, storey, (x, y, z), (dx, dy, dz), reference, model reference, pset of the class)
EQUIPMENT = {
    "AHU-01": ("IfcUnitaryEquipment", "AIRHANDLER", "Air handling unit AHU-01", "1", (25.0, 10.5, 0.0),
               (3.2, 1.4, 1.7), "AHU-01", "AHU-DEMO-3200", "Pset_UnitaryEquipmentTypeCommon"),
    "FLT-01": ("IfcFilter", "AIRPARTICLEFILTER", "Supply air filter FLT-01", "1", (22.9, 10.5, 0.2),
               (0.6, 1.2, 1.2), "FLT-01", "F7-DEMO-592", "Pset_FilterTypeCommon"),
    "P-01": ("IfcPump", "CIRCULATOR", "Heating circulation pump P-01", "G", (27.5, 3.0, 0.0),
             (0.45, 0.45, 0.6), "P-01", "CIRC-DEMO-40", "Pset_PumpTypeCommon"),
    "DB-01": ("IfcElectricDistributionBoard", "DISTRIBUTIONBOARD", "Distribution board DB-01", "G", (29.6, 7.0, 0.3),
              (0.3, 1.2, 2.0), "DB-01", "DB-DEMO-24", "Pset_ElectricDistributionBoardTypeCommon"),
    "EL-01": ("IfcLightFixture", "SECURITYLIGHTING", "Emergency exit light EL-01", "G", (2.5, 0.25, 2.5),
              (0.4, 0.12, 0.16), "EL-01", "EXIT-DEMO-3H", "Pset_LightFixtureTypeCommon"),
    "EL-02": ("IfcLightFixture", "SECURITYLIGHTING", "Emergency exit light EL-02", "G", (FIRE_WALL_X - 0.25, 4.0, 2.4),
              (0.12, 0.4, 0.16), "EL-02", "EXIT-DEMO-3H", "Pset_LightFixtureTypeCommon"),
    "SD-01": ("IfcSensor", "SMOKESENSOR", "Smoke detector SD-01", "G", (10.0, 7.0, GROUND_HEIGHT - 0.35),
              (0.14, 0.14, 0.08), "SD-01", "SMOKE-DEMO-OPT", "Pset_SensorTypeCommon"),
    "SD-02": ("IfcSensor", "SMOKESENSOR", "Smoke detector SD-02", "G", (25.0, 7.0, GROUND_HEIGHT - 0.35),
              (0.14, 0.14, 0.08), "SD-02", "SMOKE-DEMO-OPT", "Pset_SensorTypeCommon"),
    "FD-01": ("IfcDoor", "DOOR", "Fire door FD-01", "G", (FIRE_WALL_X, 4.0, 0.0),
              (0.3, 1.0, 2.1), "FD-01", "FIRE-DOOR-DEMO-EI60", "Pset_DoorCommon"),
    "WIN-G-02": ("IfcWindow", "WINDOW", "Window WIN-G-02", "G", (10.0, -0.02, 1.2),
                 (2.0, 0.12, 1.6), "WIN-G-02", "WIN-DEMO-2016", "Pset_WindowCommon"),
}
CLASS_PSETS = {
    "Pset_DoorCommon": {"IsExternal": False, "FireRating": "EI2 60-C (synthetic)", "SelfClosing": True},
    "Pset_WindowCommon": {"IsExternal": True, "ThermalTransmittance": 1.0},
    "Pset_LightFixtureTypeCommon": {"TotalWattage": 3.0},
}


def element_guid(key: str) -> str:
    return ifcopenshell.guid.compress(uuid.uuid5(NAMESPACE, f"{NAME}/{key}").hex)


def place(f, product, x=0.0, y=0.0, z=0.0, rot_deg=0.0):
    m = np.eye(4)
    a = np.radians(rot_deg)
    m[0, 0], m[0, 1], m[1, 0], m[1, 1] = np.cos(a), -np.sin(a), np.sin(a), np.cos(a)
    m[:3, 3] = [x, y, z]
    ifcopenshell.api.geometry.edit_object_placement(f, product=product, matrix=m, is_si=True)


def build(variant: str = "v1") -> tuple[ifcopenshell.file, dict]:
    """The model of one version (see the module docstring), not yet given its GlobalIds and header."""
    if variant not in (*VERSIONS, "duplicate"):
        raise ValueError(variant)
    f = ifcopenshell.file(schema="IFC4")
    keys: dict = {}  # entity id -> key, for the GlobalIds

    def create(cls, name, key=None, **kw):
        e = ifcopenshell.api.root.create_entity(f, ifc_class=cls, name=name, **kw)
        if key:
            keys[e.id()] = key
        return e

    project = create("IfcProject", "Harbour Workshop", "project")
    units = [ifcopenshell.api.unit.add_si_unit(f, unit_type=t) for t in ("LENGTHUNIT", "AREAUNIT", "VOLUMEUNIT")]
    ifcopenshell.api.unit.assign_unit(f, units=units)
    model = ifcopenshell.api.context.add_context(f, context_type="Model")
    body = ifcopenshell.api.context.add_context(
        f, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=model
    )
    site = create("IfcSite", "Harbour Site", "site")
    building = create("IfcBuilding", "Harbour Workshop", "building")
    ground = create("IfcBuildingStorey", "Workshop floor", "storey-G")
    deck = create("IfcBuildingStorey", "Plant deck", "storey-1")
    ground.Elevation, deck.Elevation = 0.0, GROUND_HEIGHT
    storeys = {"G": ground, "1": deck}
    ifcopenshell.api.aggregate.assign_object(f, products=[site], relating_object=project)
    ifcopenshell.api.aggregate.assign_object(f, products=[building], relating_object=site)
    ifcopenshell.api.aggregate.assign_object(f, products=[ground, deck], relating_object=building)
    for p, z in ((site, 0), (building, 0), (ground, 0), (deck, GROUND_HEIGHT)):
        place(f, p, z=z)

    materials = {
        name: ifcopenshell.api.material.add_material(f, name=name, category=cat)
        for name, cat in (("Concrete C30/37", "concrete"), ("Sandwich panel", "steel"), ("Steel S355", "steel"),
                          ("Aluminium", "aluminium"), ("Gypsum board", "gypsum"), ("Galvanised steel", "steel"),
                          ("Plastic", "plastic"))
    }  # fmt: skip

    def finish(product, storey, material=None, psets=()):
        if material:
            ifcopenshell.api.material.assign_material(
                f, products=[product], type="IfcMaterial", material=materials[material]
            )
        for name, props in psets:
            ps = ifcopenshell.api.pset.add_pset(f, product=product, name=name)
            ifcopenshell.api.pset.edit_pset(f, pset=ps, properties=props)
        ifcopenshell.api.spatial.assign_container(f, products=[product], relating_structure=storey)
        return product

    def box(cls, name, key, storey, xyz, size, predefined=None, **kw):
        """An axis-aligned box: (x, y) is its centre, z its base above the storey."""
        e = create(cls, name, key, **({"predefined_type": predefined} if predefined else {}))
        prof = ifcopenshell.api.profile.add_parameterized_profile(f, ifc_class="IfcRectangleProfileDef")
        prof.ProfileType, prof.XDim, prof.YDim = "AREA", size[0], size[1]
        rep = ifcopenshell.api.geometry.add_profile_representation(f, context=body, profile=prof, depth=size[2])
        ifcopenshell.api.geometry.assign_representation(f, product=e, representation=rep)
        place(f, e, xyz[0], xyz[1], xyz[2] + storey.Elevation)
        return finish(e, storey, **kw)

    def wall(key, name, storey, x, y, rot, length, height, external=True, thickness=WALL, fire=None):
        w = create("IfcWall", name, key, predefined_type="SOLIDWALL")
        rep = ifcopenshell.api.geometry.add_wall_representation(
            f, context=body, length=length, height=height, thickness=thickness
        )
        ifcopenshell.api.geometry.assign_representation(f, product=w, representation=rep)
        place(f, w, x, y, storey.Elevation, rot)
        props = {"Reference": key, "IsExternal": external, "LoadBearing": external}
        if fire:
            props["FireRating"] = fire
        return finish(w, storey, "Sandwich panel" if external else "Gypsum board", [("Pset_WallCommon", props)])

    def slab(key, name, storey, z, ref, predefined="FLOOR", length=LENGTH):
        s = create("IfcSlab", name, key, predefined_type=predefined)
        pts = ((0.0, 0.0), (length, 0.0), (length, WIDTH), (0.0, WIDTH), (0.0, 0.0))
        profile = f.create_entity(
            "IfcArbitraryClosedProfileDef", ProfileType="AREA",
            OuterCurve=f.create_entity("IfcPolyline", Points=[f.createIfcCartesianPoint(p) for p in pts]),
        )  # fmt: skip
        rep = ifcopenshell.api.geometry.add_profile_representation(f, context=body, profile=profile, depth=0.25)
        ifcopenshell.api.geometry.assign_representation(f, product=s, representation=rep)
        place(f, s, LENGTH - length, 0, storey.Elevation + z)
        return finish(s, storey, "Concrete C30/37", [("Pset_SlabCommon", {"Reference": ref, "LoadBearing": True,
                                                                           "IsExternal": predefined == "ROOF"})])

    # Shell: the workshop hall is full height; the plant deck covers the east third.
    wall("W-G-01", "Facade wall south", ground, 0, 0, 0, LENGTH, GROUND_HEIGHT)
    wall("W-G-02", "Facade wall east", ground, LENGTH, 0, 90, WIDTH, GROUND_HEIGHT)
    wall("W-G-03", "Facade wall north", ground, LENGTH, WIDTH, 180, LENGTH, GROUND_HEIGHT)
    wall("W-G-04", "Facade wall west", ground, 0, WIDTH, 270, WIDTH, GROUND_HEIGHT)
    wall("W-G-05", "Fire wall", ground, FIRE_WALL_X, 0, 90, WIDTH, GROUND_HEIGHT, external=False, thickness=0.2,
         fire="EI 60")
    deck_walls = (
        ("W-1-01", "Plant deck wall south", FIRE_WALL_X, 0, 0, 10.0),
        ("W-1-02", "Plant deck wall east", LENGTH, 0, 90, WIDTH),
        ("W-1-03", "Plant deck wall north", LENGTH, WIDTH, 180, 10.0),
        ("W-1-04", "Plant deck wall west", FIRE_WALL_X, WIDTH, 270, WIDTH),
    )
    for key, name, x, y, rot, length in deck_walls:
        wall(key, name, deck, x, y, rot, length, DECK_HEIGHT)
    slab("S-G", "Workshop floor slab", ground, -0.25, "S-G")
    slab("S-1", "Plant deck slab", deck, -0.25, "S-1", length=10.0)
    slab("S-R", "Workshop roof", deck, DECK_HEIGHT - 0.25, "S-R", predefined="ROOF")
    for i, x in enumerate((5.0, 10.0, 15.0), start=1):
        for side, y in (("S", 0.6), ("N", WIDTH - 0.6)):
            box("IfcColumn", f"Column C{i}{side}", f"C-{i}{side}", ground, (x, y, 0.0), (0.3, 0.3, GROUND_HEIGHT),
                "COLUMN", material="Steel S355",
                psets=[("Pset_ColumnCommon", {"Reference": f"C-{i}{side}", "LoadBearing": True})])
    box("IfcDoor", "Roller door RD-01", "RD-01", ground, (0.0, 7.0, 0.0), (0.3, 4.0, 3.6), "DOOR",
        material="Galvanised steel", psets=[("Pset_DoorCommon", {"Reference": "RD-01", "IsExternal": True})])
    for i, x in ((1, 4.0), (3, 16.0)):
        box("IfcWindow", f"Window WIN-G-0{i}", f"WIN-G-0{i}", ground, (x, -0.02, 1.2), (2.0, 0.12, 1.6), "WINDOW",
            material="Aluminium", psets=[("Pset_WindowCommon", {"Reference": f"WIN-G-0{i}", "IsExternal": True})])

    # Equipment, as the service demo registers it.
    serial = 0
    for key, (cls, predefined, name, level, xyz, size, ref, model_ref, class_pset) in EQUIPMENT.items():
        if variant == "v2" and key == "SD-02":
            continue  # missing from the export
        if variant == "v2" and key == "EL-02":
            cls, predefined, class_pset = "IfcLamp", "LED", "Pset_LampTypeCommon"
        serial += 1
        psets = [
            (class_pset, {"Reference": ref, **CLASS_PSETS.get(class_pset, {})}),
            ("Pset_ManufacturerTypeInformation", {"Manufacturer": MAKER, "ModelReference": model_ref}),
            ("Pset_ManufacturerOccurrence", {"SerialNumber": f"HW-DEMO-{serial:04d}"}),
            ("HarbourWorkshop_Demo", {"AssetCode": key, "Synthetic": True}),
        ]
        material = {"IfcDoor": "Steel S355", "IfcWindow": "Aluminium", "IfcSensor": "Plastic"}.get(cls, "Steel S355")
        box(cls, name, key, storeys[level], xyz, size, predefined, material=material, psets=psets)
    if variant == "duplicate":  # invalid on purpose: a second element claims SD-01's GlobalId
        box("IfcSensor", "Smoke detector SD-01 copy", "SD-01", ground, (12.0, 7.0, GROUND_HEIGHT - 0.35),
            (0.14, 0.14, 0.08), "SMOKESENSOR", material="Plastic")
    return f, keys


def finalize(f: ifcopenshell.file, keys: dict, file_name: str, variant: str) -> None:
    """Sorted relationship members, GlobalIds (elements by key, the rest seeded) and a fixed header."""
    for rel in f.by_type("IfcRelationship"):
        for attr in ("RelatedElements", "RelatedObjects"):
            members = getattr(rel, attr, None)
            if isinstance(members, tuple) and len(members) > 1:
                setattr(rel, attr, tuple(sorted(members, key=lambda e: e.id())))
    for ua in f.by_type("IfcUnitAssignment"):
        ua.Units = tuple(sorted(ua.Units, key=lambda e: e.id()))
    rng = random.Random(f"{NAME}/{variant}")  # noqa: S311 - reproducible ids, not secrets
    for e in sorted(f.by_type("IfcRoot"), key=lambda e: e.id()):
        key = keys.get(e.id())
        e.GlobalId = element_guid(key) if key else ifcopenshell.guid.compress(uuid.UUID(int=rng.getrandbits(128)).hex)
    header = f.wrapped_data.header.file_name
    header.name = file_name
    header.time_stamp = {"v1": "2026-12-21T00:00:00", "v2": "2027-01-11T00:00:00"}.get(variant, "2027-02-01T00:00:00")
    header.author = ("BIM Intelligence Platform demo data",)
    header.organization = ("BIM Intelligence Platform",)
    header.originating_system = "BIM Intelligence Platform tools/fixtures/make_harbour_workshop.py"
    header.preprocessor_version = f"IfcOpenShell {ifcopenshell.version}"


def model_bytes(variant: str, tmp_dir: Path) -> bytes:
    f, keys = build(variant)
    name = f"{NAME}-{variant}.ifc"
    finalize(f, keys, name, variant)
    out = tmp_dir / name
    f.write(str(out))
    return out.read_bytes()


def manifest() -> dict:
    """The equipment the demo registers, with the GlobalIds that CP3/CP4 documents will refer to."""
    return {
        "model": "Harbour Workshop (synthetic, MIT)",
        "versions": {
            "v1": "as handed over",
            "v2": "SD-02 missing; EL-02 exported as IfcLamp (identity review)",
            "v3": "SD-02 returns with its GlobalId (location held until confirmed); EL-02 a light fixture again",
        },
        "equipment": [
            {"code": key, "global_id": element_guid(key), "ifc_class": cls.upper(), "predefined_type": predefined,
             "name": name, "storey": "Workshop floor" if level == "G" else "Plant deck", "reference": ref,
             "manufacturer": MAKER, "model_reference": model_ref}
            for key, (cls, predefined, name, level, _, _, ref, model_ref, _) in EQUIPMENT.items()
        ],  # fmt: skip
    }


def main(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for variant in VERSIONS:
        data = model_bytes(variant, out_dir)
        print(f"{out_dir / f'{NAME}-{variant}.ifc'}: {len(data)} bytes")
    path = out_dir / f"{NAME}.manifest.json"
    path.write_text(json.dumps(manifest(), indent=2) + "\n", encoding="utf-8")
    print(f"{path}: {len(EQUIPMENT)} equipment items")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))

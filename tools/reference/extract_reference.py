#!/usr/bin/env python3
"""
Ground-truth extractor: reads an IFC file with IfcOpenShell (the reference open-source IFC
toolkit, LGPL-3.0) and writes, for a fixed random sample of elements, the data the viewer is
expected to show. The viewer benchmark compares its property panel against this output.

Usage:  python extract_reference.py <file.ifc> <out.json> [--sample 50] [--seed 42]

Notes on what "the truth" is here:
- psets/qtos are split into instance-level and type-level (inherited from IfcTypeObject).
- container_direct = IfcRelContainedInSpatialStructure only; container_indirect also walks
  up aggregates (e.g. a stair flight -> stair -> storey).
- materials are IfcMaterial names reachable from the element's material association,
  split into instance and type associations.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
import time
from collections import Counter
from pathlib import Path

import ifcopenshell
import ifcopenshell.util.element as E

EXCLUDED = ("IfcOpeningElement", "IfcVirtualElement", "IfcFeatureElementSubtraction")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def header_schema(path: Path) -> str | None:
    head = path.open("rb").read(65536).decode("latin1", "replace")
    m = re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", head, re.I)
    return m.group(1).upper() if m else None


def plain(v):
    """Make IfcOpenShell property values JSON friendly and comparable."""
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, (list, tuple)):
        return ", ".join(str(plain(x)) for x in v)
    if hasattr(v, "is_a"):
        return f"#{v.id()}:{v.is_a()}"
    return str(v)


def clean_sets(sets: dict) -> dict:
    return {name: {k: plain(v) for k, v in props.items() if k != "id"} for name, props in sets.items()}


def material_names(materials) -> list[str]:
    names: list[str] = []

    def add(m):
        if m is None:
            return
        if m.is_a("IfcMaterial"):
            if m.Name and m.Name not in names:
                names.append(m.Name)
            return
        # walk usages / sets / layers / profiles / constituents / lists
        for attr in ("ForLayerSet", "ForProfileSet", "Material"):
            if hasattr(m, attr):
                add(getattr(m, attr))
        for attr in ("MaterialLayers", "MaterialProfiles", "MaterialConstituents", "Materials"):
            for child in getattr(m, attr, None) or []:
                add(child)

    for m in materials:
        add(m)
    return names


def direct_material_assocs(element):
    return [r.RelatingMaterial for r in getattr(element, "HasAssociations", []) or [] if r.is_a("IfcRelAssociatesMaterial")]


def container_info(c):
    return None if c is None else {"ifcClass": c.is_a().upper(), "name": c.Name}


def element_record(el) -> dict:
    t = E.get_type(el)
    return {
        "globalId": el.GlobalId,
        "ifcClass": el.is_a().upper(),
        "name": el.Name or None,
        "description": getattr(el, "Description", None) or None,
        "container_direct": container_info(E.get_container(el, should_get_direct=True)),
        "container_indirect": container_info(E.get_container(el)),
        "materials_instance": material_names(direct_material_assocs(el)),
        "materials_type": material_names(direct_material_assocs(t)) if t else [],
        "psets_instance": clean_sets(E.get_psets(el, psets_only=True, should_inherit=False)),
        "qtos_instance": clean_sets(E.get_psets(el, qtos_only=True, should_inherit=False)),
        "psets_type": clean_sets(E.get_psets(t, psets_only=True)) if t else {},
        "qtos_type": clean_sets(E.get_psets(t, qtos_only=True)) if t else {},
        "type": None if t is None else {"globalId": t.GlobalId, "ifcClass": t.is_a().upper(), "name": t.Name},
    }


BODY_IDENTIFIERS = {"Body", "Facetation", "Mesh"}
SOLID_TYPES = {
    "SweptSolid", "AdvancedSweptSolid", "Brep", "AdvancedBrep", "CSG", "Clipping", "SurfaceModel",
    "SolidModel", "Tessellation", "MappedRepresentation", "BoundingBox", "SectionedSpine",
}


def has_body(e) -> bool:
    for r in e.Representation.Representations:
        if r.RepresentationIdentifier in BODY_IDENTIFIERS or r.RepresentationType in SOLID_TYPES:
            return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ifc", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--sample", type=int, default=50)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()

    t0 = time.time()
    f = ifcopenshell.open(str(a.ifc))
    open_s = time.time() - t0
    elements = [
        e for e in f.by_type("IfcElement")
        if getattr(e, "Representation", None) is not None and not any(e.is_a(x) for x in EXCLUDED)
    ]
    elements.sort(key=lambda e: e.GlobalId)
    rng = random.Random(a.seed)
    sample = elements if len(elements) <= a.sample else rng.sample(elements, a.sample)

    out = {
        "file": a.ifc.name,
        "sha256": sha256(a.ifc.resolve()),
        "size_bytes": a.ifc.resolve().stat().st_size,
        "schema_header": header_schema(a.ifc.resolve()),
        "schema_ifcopenshell": f.schema,
        "ifcopenshell_version": ifcopenshell.version,
        "open_seconds": round(open_s, 2),
        "elements_with_geometry": len(elements),
        "duplicate_globalids": sum(1 for _, n in Counter(e.GlobalId for e in elements).items() if n > 1),
        "by_class": dict(Counter(e.is_a().upper() for e in elements).most_common()),
        # Full list, so the benchmark can measure coverage (which of these a viewer actually draws).
        "element_globalids": [e.GlobalId for e in elements],
        # Stricter set for coverage: elements with a 3D body. Excludes e.g. Archicad walls that carry
        # only an Axis curve while their IfcBuildingElementParts hold the solid geometry.
        "element_globalids_with_body": [e.GlobalId for e in elements if has_body(e)],
        "sample_seed": a.seed,
        "sample": [element_record(e) for e in sample],
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(f"{a.ifc.name}: {len(elements)} elements, sampled {len(sample)}, {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())

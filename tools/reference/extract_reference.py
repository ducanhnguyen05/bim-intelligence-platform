#!/usr/bin/env python3
"""
Ground-truth extractor: reads an IFC file with IfcOpenShell (the reference open-source IFC
toolkit, LGPL-3.0) and writes, for a fixed random sample of elements, the data the viewer is
expected to show. The viewer benchmark compares its property panel against this output.

Usage:  python -I extract_reference.py <file.ifc> <out.json> [--sample 50] [--seed 42]

Notes on what "the truth" is here:
- psets/qtos are split into instance-level and type-level (inherited from IfcTypeObject).
- container_direct = IfcRelContainedInSpatialStructure only; container_indirect also walks
  up aggregates (e.g. a stair flight -> stair -> storey).
- materials are IfcMaterial names reachable from the element's material association,
  split into instance and type associations.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from collections import Counter
from pathlib import Path

# The extraction logic lives in the backend (single implementation); it has no Django dependency.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
import ifcopenshell  # noqa: E402

from bim.ifc_extract import (  # noqa: E402
    EXCLUDED_FROM_DRAWING as EXCLUDED,
    element_record,
    has_body,
    header_schema,
)


def sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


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

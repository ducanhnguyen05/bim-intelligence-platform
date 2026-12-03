"""IFC element extraction with IfcOpenShell: the single implementation used by both
the backend ingestion pipeline and the benchmark's reference tool (tools/reference/extract_reference.py).

Pure Python, no Django imports, and compatible with Python 3.10+ so the reference tool's venv can use it.

What is extracted:
- every IfcElement (openings included, flagged with is_opening) and every spatial element
  (site, building, storey, space; IFC4X3 facilities and facility parts)
- per element: GlobalId, class, PredefinedType, ObjectType, Name, Description, STEP id, type object,
  spatial container (resolved through aggregates), storey, materials (instance and type), property sets
  and quantity sets (instance and type kept apart), classification references, and whether it has a 3D body

Values are stored as they appear in the file (no unit conversion). The file's length unit scale is reported
so a consumer can convert later.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import ifcopenshell
import ifcopenshell.util.classification as C
import ifcopenshell.util.element as E
import ifcopenshell.util.unit as U

# Bump when the extracted fields or their meaning change; stored on every model version.
EXTRACTOR_VERSION = "1"

# Schema families IfcOpenShell can read. IFC4X3 pre-release schemas (e.g. IFC4X3_RC2) cannot be opened.
SUPPORTED_SCHEMAS = ("IFC2X3", "IFC4", "IFC4X3")

GLOBAL_ID_RE = re.compile(r"^[0-9A-Za-z_$]{22}$")

# Benchmark: elements a viewer is expected to draw (not openings / virtual elements).
EXCLUDED_FROM_DRAWING = ("IfcOpeningElement", "IfcVirtualElement", "IfcFeatureElementSubtraction")

BODY_IDENTIFIERS = {"Body", "Facetation", "Mesh"}
SOLID_TYPES = {
    "SweptSolid", "AdvancedSweptSolid", "Brep", "AdvancedBrep", "CSG", "Clipping", "SurfaceModel",
    "SolidModel", "Tessellation", "MappedRepresentation", "BoundingBox", "SectionedSpine",
}  # fmt: skip


class ExtractionError(Exception):
    """A readable extraction failure. `stage` and `code` are stable identifiers for the API."""

    def __init__(self, stage: str, code: str, message: str):
        super().__init__(message)
        self.stage, self.code, self.message = stage, code, message


# --- value helpers --------------------------------------------------------------------------


def plain(v):
    """Make an IfcOpenShell property value JSON (and PostgreSQL JSONB) safe and comparable."""
    if isinstance(v, bool) or v is None or isinstance(v, int):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else str(v)  # JSONB has no NaN/Infinity
    if isinstance(v, str):
        return v.replace("\x00", "")  # JSONB text cannot contain NUL
    if isinstance(v, (list, tuple)):
        return ", ".join(str(plain(x)) for x in v)
    if hasattr(v, "is_a"):
        return f"#{v.id()}:{v.is_a()}"
    return str(v)


def text(v) -> str | None:
    """Optional IFC string attribute: '' and None both mean absent."""
    return plain(v) or None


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


def direct_material_assocs(element) -> list:
    return [
        r.RelatingMaterial for r in getattr(element, "HasAssociations", []) or [] if r.is_a("IfcRelAssociatesMaterial")
    ]


def container_info(c):
    return None if c is None else {"ifcClass": c.is_a().upper(), "name": c.Name}


def has_body(e) -> bool:
    rep = getattr(e, "Representation", None)
    if rep is None:
        return False
    for r in rep.Representations:
        if r.RepresentationIdentifier in BODY_IDENTIFIERS or r.RepresentationType in SOLID_TYPES:
            return True
    return False


def is_spatial(e) -> bool:
    # IfcSpatialElement (IFC4+) or IfcSpatialStructureElement (IFC2X3)
    return e.is_a("IfcSpatialElement") or e.is_a("IfcSpatialStructureElement")


def parent_of(e):
    """The next node up the spatial hierarchy: direct container, else aggregate, else nest."""
    return E.get_container(e, should_get_direct=True) or E.get_aggregate(e) or E.get_nest(e)


def storey_of(e):
    node, seen = e, set()
    while node is not None and node.id() not in seen:
        if node.is_a("IfcBuildingStorey"):
            return node
        seen.add(node.id())
        node = parent_of(node)
    return None


def classification_refs(e) -> list[dict]:
    refs = []
    for r in C.get_references(e):
        source = None
        system = getattr(r, "ReferencedSource", None)
        if system is not None and hasattr(system, "Name"):
            source = system.Name
        ident = getattr(r, "Identification", None) or getattr(r, "ItemReference", None)  # IFC4 / IFC2X3
        refs.append({"identification": text(ident), "name": text(getattr(r, "Name", None)), "source": text(source)})
    return sorted(refs, key=lambda x: (x["source"] or "", x["identification"] or "", x["name"] or ""))


# --- records ----------------------------------------------------------------------------------


def element_record(el) -> dict:
    """Reference-format record used by the viewer benchmark (tools/reference/extract_reference.py)."""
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


def snapshot_record(el) -> dict:
    """Everything the backend stores for one element (one element_snapshot row)."""
    t = E.get_type(el)
    container = None if is_spatial(el) else E.get_container(el)
    if container is None and is_spatial(el):
        container = parent_of(el)  # for a space: its storey; for a storey: its building
    storey = storey_of(el)
    return {
        "global_id": el.GlobalId,
        "step_id": el.id(),
        "ifc_class": el.is_a().upper(),
        "predefined_type": text(E.get_predefined_type(el)),
        "object_type": text(getattr(el, "ObjectType", None)),
        "name": text(el.Name),
        "description": text(getattr(el, "Description", None)),
        "type_global_id": t.GlobalId if t is not None else None,
        "type_class": t.is_a().upper() if t is not None else None,
        "type_name": text(t.Name) if t is not None else None,
        "container_global_id": container.GlobalId if container is not None else None,
        "container_class": container.is_a().upper() if container is not None else None,
        "container_name": text(container.Name) if container is not None else None,
        "storey_global_id": storey.GlobalId if storey is not None else None,
        "storey_name": text(storey.Name) if storey is not None else None,
        "materials": {
            "instance": material_names(direct_material_assocs(el)),
            "type": material_names(direct_material_assocs(t)) if t is not None else [],
        },
        "psets": clean_sets(E.get_psets(el, psets_only=True, should_inherit=False)),
        "type_psets": clean_sets(E.get_psets(t, psets_only=True)) if t is not None else {},
        "qtos": clean_sets(E.get_psets(el, qtos_only=True, should_inherit=False)),
        "type_qtos": clean_sets(E.get_psets(t, qtos_only=True)) if t is not None else {},
        "classification": classification_refs(el),
        "has_body": has_body(el),
        "is_opening": bool(el.is_a("IfcFeatureElementSubtraction")),
        "is_spatial": bool(is_spatial(el)),
    }


# --- whole file ---------------------------------------------------------------------------------


def header_schema(path: Path) -> str | None:
    head = path.open("rb").read(65536).decode("latin1", "replace")
    m = re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", head, re.IGNORECASE)
    return m.group(1).upper() if m else None


def ends_with_step_terminator(path: Path) -> bool:
    """True when the file ends with END-ISO-10303-21; (only whitespace may follow)."""
    with path.open("rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - 1024))
        tail = fh.read()
    return tail.rstrip().upper().endswith(b"END-ISO-10303-21;")


READABLE_DECLARED_SCHEMAS = {"IFC2X3", "IFC4", "IFC4X3", "IFC4X3_ADD1", "IFC4X3_ADD2"}
SUPPORTED_TEXT = "Supported schemas: IFC2X3, IFC4 and IFC4X3 (ADD2)."


def open_ifc(path: Path):
    """Open an IFC file, turning IfcOpenShell's errors into readable ExtractionErrors.

    Messages never include IfcOpenShell's raw exception text (it can contain server paths).
    """
    declared = header_schema(path)
    if declared and declared not in READABLE_DECLARED_SCHEMAS:
        raise ExtractionError("schema", "unsupported_schema", f"Schema {declared} is not supported. {SUPPORTED_TEXT}")
    if declared and not ends_with_step_terminator(path):
        # IfcOpenShell opens a cut-off file without complaint and silently returns only part of the model.
        raise ExtractionError(
            "open",
            "truncated",
            "The file is incomplete: it does not end with END-ISO-10303-21; "
            "(it may have been cut off during export or upload).",
        )
    try:
        f = ifcopenshell.open(str(path))
    except MemoryError:  # out of the job's memory budget: let the worker record it
        raise
    except Exception as exc:  # IfcOpenShell raises several exception types for unreadable input
        raise ExtractionError(
            "open", "unreadable", f"The file could not be read as IFC ({type(exc).__name__})."
        ) from exc
    if f.schema not in SUPPORTED_SCHEMAS:
        raise ExtractionError("schema", "unsupported_schema", f"Schema {f.schema} is not supported. {SUPPORTED_TEXT}")
    return f


def products(f) -> list:
    """Elements and spatial elements, in STEP-id order (deterministic)."""
    items = {e.id(): e for e in f.by_type("IfcElement")}
    for cls in ("IfcSpatialElement", "IfcSpatialStructureElement"):
        try:
            for e in f.by_type(cls):
                items[e.id()] = e
        except RuntimeError:
            pass  # class does not exist in this schema (IfcSpatialElement in IFC2X3)
    return [items[k] for k in sorted(items)]


@dataclass
class ExtractResult:
    schema: str
    schema_identifier: str
    length_unit_scale: float
    records: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    stats: dict = field(default_factory=dict)


def extract(path: Path) -> ExtractResult:
    """Read a whole IFC file. Raises ExtractionError for unreadable or unsupported files."""
    f = open_ifc(path)
    try:
        scale = float(U.calculate_unit_scale(f))
    except MemoryError:  # out of the job's memory budget: let the worker record it
        raise
    except Exception:  # noqa: BLE001 - a missing unit assignment should not fail the import
        scale = 1.0
    result = ExtractResult(
        schema=f.schema,
        schema_identifier=getattr(f, "schema_identifier", f.schema),
        length_unit_scale=scale,
    )
    seen: dict[str, int] = {}
    for el in products(f):
        gid = getattr(el, "GlobalId", None)
        if not gid or not GLOBAL_ID_RE.match(gid):
            result.warnings.append({"code": "invalid_global_id", "step_id": el.id(), "global_id": gid})
            continue
        if gid in seen:  # products() is in STEP-id order, so the lowest STEP id wins
            result.warnings.append(
                {"code": "duplicate_global_id", "global_id": gid, "kept_step_id": seen[gid], "skipped_step_id": el.id()}
            )
            continue
        seen[gid] = el.id()
        try:
            result.records.append(snapshot_record(el))
        except MemoryError:  # out of the job's memory budget: let the worker record it
            raise
        except Exception as exc:
            raise ExtractionError(
                "extract", "element_failed", f"Element #{el.id()} ({el.is_a()}, {gid}) could not be read: {exc}"
            ) from exc
    result.stats = summarize(result.records)
    return result


def summarize(records: list[dict]) -> dict:
    physical = [r for r in records if not r["is_opening"] and not r["is_spatial"]]
    n = len(physical) or 1
    return {
        "records": len(records),
        "elements": len(physical),
        "by_class": dict(Counter(r["ifc_class"] for r in records).most_common()),
        "pct_with_storey": round(100 * sum(1 for r in physical if r["storey_global_id"]) / n, 1),
        "pct_with_material": round(
            100 * sum(1 for r in physical if r["materials"]["instance"] or r["materials"]["type"]) / n, 1
        ),
        "pct_with_pset": round(100 * sum(1 for r in physical if r["psets"] or r["type_psets"]) / n, 1),
        "pct_with_body": round(100 * sum(1 for r in physical if r["has_body"]) / n, 1),
    }

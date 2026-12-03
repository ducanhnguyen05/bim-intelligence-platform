/**
 * Converts That Open "ItemData" (attributes as {value,type}, relations as nested arrays)
 * into the engine-neutral ElementInfo. Pure function: unit-tested with captured fixtures.
 *
 * Rule: never invent data. Anything not present in the item becomes {status:"absent"}
 * or an empty list.
 */
import type { ElementInfo, Field, PropertyEntry, PropertySet, PropertyValue, SpatialNode } from "./ViewerEngine";
import { absent, present } from "./ViewerEngine";

type Attr = { value: unknown; type?: string };
export type RawItem = { [key: string]: Attr | RawItem[] | undefined };

const isAttr = (x: unknown): x is Attr =>
  typeof x === "object" && x !== null && !Array.isArray(x) && "value" in (x as object);

function attr(item: RawItem | undefined, key: string): Attr | undefined {
  const v = item?.[key];
  return isAttr(v) ? v : undefined;
}

function rel(item: RawItem | undefined, key: string): RawItem[] {
  const v = item?.[key];
  return Array.isArray(v) ? (v as RawItem[]) : [];
}

function str(item: RawItem | undefined, key: string): string | null {
  const a = attr(item, key);
  if (!a || a.value === null || a.value === undefined) return null;
  const s = String(a.value);
  return s.length ? s : null;
}

function field(item: RawItem, key: string): Field<string> {
  const s = str(item, key);
  return s === null ? absent() : present(s);
}

const category = (item: RawItem | undefined) => (str(item, "_category") ?? "").toUpperCase();

const SET_CATEGORIES = new Set(["IFCPROPERTYSET", "IFCELEMENTQUANTITY"]);

/** IfcTypeObject subclasses: *TYPE in IFC4, plus IfcDoorStyle/IfcWindowStyle in IFC2X3. */
function isTypeObject(item: RawItem): boolean {
  const c = category(item);
  return c.endsWith("TYPE") || c.endsWith("STYLE") || Array.isArray(item["HasPropertySets"]);
}

function toValue(a: Attr | undefined): { value: PropertyValue; valueType?: string } | null {
  if (!a) return null;
  const v = a.value;
  if (v === null || v === undefined) return null;
  if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") {
    return { value: v, valueType: a.type };
  }
  if (Array.isArray(v)) return { value: v.map((x) => (isAttr(x) ? String(x.value) : String(x))).join(", "), valueType: a.type };
  return { value: JSON.stringify(v), valueType: a.type };
}

/** Value of one IfcProperty (single value, enumerated, list, bounded...). */
function propertyValue(p: RawItem): { value: PropertyValue; valueType?: string } {
  for (const key of ["NominalValue", "EnumerationValues", "ListValues", "UpperBoundValue", "LowerBoundValue"]) {
    const a = attr(p, key);
    const v = toValue(a);
    if (v) return v;
    // EnumerationValues / ListValues can be stored as arrays of attributes
    const arr = p[key];
    if (Array.isArray(arr) && arr.length) {
      return { value: (arr as unknown[]).map((x) => (isAttr(x) ? String(x.value) : String(x))).join(", ") };
    }
  }
  return { value: null };
}

/** Value of one IfcPhysicalQuantity (LengthValue, AreaValue, VolumeValue, CountValue, ...). */
function quantityValue(q: RawItem): { value: PropertyValue; valueType?: string } {
  for (const key of Object.keys(q)) {
    if (key.endsWith("Value") && key !== "Formula") {
      const v = toValue(attr(q, key));
      if (v) return { value: v.value, valueType: v.valueType ?? key };
    }
  }
  return { value: null };
}

function readPropertySet(set: RawItem, source: "instance" | "type"): PropertySet | null {
  const cat = category(set);
  const name = str(set, "Name") ?? "(unnamed set)";
  if (cat === "IFCPROPERTYSET") {
    const properties: PropertyEntry[] = rel(set, "HasProperties").map((p) => ({
      name: str(p, "Name") ?? "(unnamed)",
      ...propertyValue(p),
    }));
    return { name, source, properties };
  }
  if (cat === "IFCELEMENTQUANTITY") {
    const properties: PropertyEntry[] = rel(set, "Quantities").map((q) => ({
      name: str(q, "Name") ?? "(unnamed)",
      ...quantityValue(q),
    }));
    return { name, source, properties };
  }
  return null;
}

/** Collects IfcMaterial names anywhere below the material association (layers, profiles, constituents). */
function collectMaterials(node: RawItem, out: string[], depth = 0) {
  if (depth > 8) return;
  if (category(node) === "IFCMATERIAL") {
    const n = str(node, "Name");
    if (n && !out.includes(n)) out.push(n);
    return;
  }
  for (const value of Object.values(node)) {
    if (Array.isArray(value)) value.forEach((child) => collectMaterials(child as RawItem, out, depth + 1));
  }
}

export function normalizeThatOpenItem(item: RawItem): ElementInfo {
  const psets: PropertySet[] = [];
  const qtos: PropertySet[] = [];
  const push = (s: PropertySet | null, cat: string) => {
    if (!s) return;
    (cat === "IFCELEMENTQUANTITY" ? qtos : psets).push(s);
  };

  // That Open flattens IFC relationship objects: IsDefinedBy holds the property/quantity sets
  // directly. In IFC2X3 it also holds the type object (IfcRelDefinesByType was a subtype of
  // IfcRelDefines there); in IFC4 the type comes through IsTypedBy.
  const types: RawItem[] = [...rel(item, "IsTypedBy")];
  for (const d of rel(item, "IsDefinedBy")) {
    const cat = category(d);
    if (SET_CATEGORIES.has(cat)) push(readPropertySet(d, "instance"), cat);
    else if (isTypeObject(d)) types.push(d);
  }

  // Type-level sets: type object -> HasPropertySets
  for (const type of types) {
    for (const set of rel(type, "HasPropertySets")) push(readPropertySet(set, "type"), category(set));
  }

  // Materials: instance association first, then the type's (IfcOpenShell's get_material also
  // falls back to the type). Shown together, de-duplicated.
  const materials: string[] = [];
  for (const a of rel(item, "HasAssociations")) collectMaterials(a, materials);
  for (const type of types) for (const a of rel(type, "HasAssociations")) collectMaterials(a, materials);

  const containerItem = rel(item, "ContainedInStructure")[0];
  const container = containerItem
    ? present({ ifcClass: category(containerItem) || "UNKNOWN", name: str(containerItem, "Name") })
    : absent<{ ifcClass: string; name: string | null }>();

  const cat = category(item);
  return {
    globalId: field(item, "_guid"),
    ifcClass: cat ? present(cat) : absent(),
    name: field(item, "Name"),
    description: field(item, "Description"),
    psets,
    qtos,
    materials,
    container,
  };
}

/** Shape of `FragmentsModel.getSpatialStructure()`: class-group nodes (category set, localId null)
 *  alternate with item nodes (localId set, category null). */
export interface RawSpatialItem {
  category: string | null;
  localId: number | null;
  children?: RawSpatialItem[];
}

export const SPATIAL_CLASSES = new Set([
  "IFCPROJECT", "IFCSITE", "IFCBUILDING", "IFCBUILDINGSTOREY", "IFCSPACE",
  "IFCFACILITY", "IFCFACILITYPART", "IFCBRIDGE", "IFCBRIDGEPART", "IFCROAD", "IFCROADPART",
  "IFCRAILWAY", "IFCRAILWAYPART", "IFCMARINEFACILITY", "IFCMARINEPART", "IFCEXTERNALSPATIALELEMENT",
]);

/**
 * Converts That Open's alternating class/item tree into SpatialNodes.
 * `info(localId)` returns the GlobalId and Name of an item (fetched in one batch by the caller).
 * Non-spatial items become `elements` of their nearest spatial ancestor; their own children
 * (decomposed parts, e.g. IfcBuildingElementPart under a wall) are flattened into the same list.
 */
export function convertThatOpenTree(
  root: RawSpatialItem,
  info: (localId: number) => { globalId: string | null; name: string | null },
): SpatialNode | null {
  const items = (group: RawSpatialItem) => (group.children ?? []).filter((c) => c.localId !== null);
  const toNode = (item: RawSpatialItem, cls: string): SpatialNode => {
    const { globalId, name } = info(item.localId!);
    const node: SpatialNode = { ifcClass: cls, name, globalId, children: [], elements: [] };
    const collectElements = (it: RawSpatialItem, itCls: string) => {
      const gid = info(it.localId!).globalId;
      if (gid) node.elements.push({ globalId: gid, ifcClass: itCls });
      for (const g of it.children ?? []) for (const sub of items(g)) collectElements(sub, (g.category ?? "").toUpperCase());
    };
    for (const group of item.children ?? []) {
      const gcls = (group.category ?? "").toUpperCase();
      for (const child of items(group)) {
        if (SPATIAL_CLASSES.has(gcls)) node.children.push(toNode(child, gcls));
        else collectElements(child, gcls);
      }
    }
    return node;
  };
  // Root is a class-group node ("IFCPROJECT") holding the project item.
  const rootCls = (root.category ?? "").toUpperCase();
  const project = root.localId !== null ? root : items(root)[0];
  return project ? toNode(project, rootCls || "IFCPROJECT") : null;
}

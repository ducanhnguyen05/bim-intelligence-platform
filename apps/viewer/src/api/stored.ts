/**
 * Stored element data (extracted on the server by IfcOpenShell) mapped to the viewer's ElementInfo,
 * and compared with what the viewer read from the same file locally (web-ifc / That Open).
 * Two independent IFC readers agreeing is the platform's built-in data check.
 *
 * The value comparison follows bench/compare.mjs, which reached 100 % agreement on the test corpus.
 */
import { absent, present, type ElementInfo, type PropertySet } from "../engine/ViewerEngine";
import type { StoredElement } from "./client";

type Sets = StoredElement["psets"];

function toSets(sets: Sets, source: "instance" | "type"): PropertySet[] {
  return Object.entries(sets).map(([name, props]) => ({
    name,
    source,
    properties: Object.entries(props).map(([n, value]) => ({ name: n, value })),
  }));
}

const opt = (v: string | null) => (v === null || v === "" ? absent<string>() : present(v));

export function storedToElementInfo(s: StoredElement): ElementInfo {
  return {
    globalId: present(s.global_id),
    ifcClass: present(s.ifc_class),
    name: opt(s.name),
    description: opt(s.description),
    psets: [...toSets(s.psets, "instance"), ...toSets(s.type_psets, "type")],
    qtos: [...toSets(s.qtos, "instance"), ...toSets(s.type_qtos, "type")],
    materials: [...new Set([...s.materials.instance, ...s.materials.type])],
    container:
      s.container_class === null ? absent() : present({ ifcClass: s.container_class, name: s.container_name }),
  };
}

const norm = (v: unknown) => (v === undefined || v === null || v === "" ? null : String(v).trim());

export function sameValue(a: unknown, b: unknown): boolean {
  if (a === null || a === undefined || b === null || b === undefined) return (a ?? null) === (b ?? null);
  if (typeof a === "number" && typeof b === "number") return Math.abs(a - b) <= 1e-6 * Math.max(1, Math.abs(a), Math.abs(b));
  if (typeof a === "boolean" || typeof b === "boolean") return String(a).toUpperCase() === String(b).toUpperCase();
  const na = Number(a);
  const nb = Number(b);
  if (String(a).trim() !== "" && String(b).trim() !== "" && Number.isFinite(na) && Number.isFinite(nb)) {
    return Math.abs(na - nb) <= 1e-6 * Math.max(1, Math.abs(na), Math.abs(nb));
  }
  return String(a).trim() === String(b).trim();
}

export interface Comparison {
  /** Number of stored values checked against the local reading. */
  checked: number;
  /** Human-readable descriptions of the values that differ. Empty = full agreement. */
  differences: string[];
}

/** Every stored value must be found, equal, in the locally read data (same rule as the benchmark). */
export function compareWithLocal(stored: ElementInfo, local: ElementInfo): Comparison {
  const differences: string[] = [];
  let checked = 0;
  const field = (label: string, a: { status: string; value?: unknown }, b: { status: string; value?: unknown }) => {
    checked++;
    const va = a.status === "present" ? a.value : null;
    const vb = b.status === "present" ? b.value : null;
    if (norm(va) !== norm(vb)) differences.push(label);
  };
  field("GlobalId", stored.globalId, local.globalId);
  checked++;
  const sc = stored.ifcClass.status === "present" ? stored.ifcClass.value.toUpperCase() : null;
  const lc = local.ifcClass.status === "present" ? local.ifcClass.value.toUpperCase() : null;
  if (sc !== lc) differences.push("IFC class");
  field("Name", stored.name, local.name);
  field("Description", stored.description, local.description);
  // The server stores the container resolved through aggregates; the viewer shows the direct one.
  // Compare only when the viewer reports a container.
  if (local.container.status === "present") {
    checked++;
    const s = stored.container.status === "present" ? stored.container.value : null;
    const l = local.container.value;
    if (!s || s.ifcClass.toUpperCase() !== l.ifcClass.toUpperCase() || norm(s.name) !== norm(l.name)) {
      differences.push("Container");
    }
  }
  checked++;
  const sm = [...new Set(stored.materials)].sort();
  const lm = [...new Set(local.materials)].sort();
  if (JSON.stringify(sm) !== JSON.stringify(lm)) differences.push("Materials");

  const compareSets = (kind: string, storedSets: PropertySet[], localSets: PropertySet[]) => {
    for (const source of ["instance", "type"] as const) {
      const merged = new Map<string, PropertySet["properties"]>();
      for (const s of localSets.filter((x) => x.source === source)) {
        merged.set(s.name, [...(merged.get(s.name) ?? []), ...s.properties]);
      }
      for (const s of storedSets.filter((x) => x.source === source)) {
        const local = merged.get(s.name) ?? [];
        for (const p of s.properties) {
          checked++;
          const lp = local.find((x) => x.name === p.name);
          if (!lp || !sameValue(lp.value, p.value)) differences.push(`${kind} ${s.name}.${p.name}`);
        }
      }
    }
  };
  compareSets("Property", stored.psets, local.psets);
  compareSets("Quantity", stored.qtos, local.qtos);
  return { checked, differences };
}

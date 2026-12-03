// Pure comparison helpers: viewer ElementInfo vs IfcOpenShell reference record.
// Kept separate from the browser harness so they can be unit-tested.

export function normName(v) {
  return v === undefined || v === null || v === "" ? null : String(v).trim();
}

export function sameValue(a, b) {
  if (a === null || a === undefined || b === null || b === undefined) return (a ?? null) === (b ?? null);
  if (typeof a === "number" && typeof b === "number") {
    return Math.abs(a - b) <= 1e-6 * Math.max(1, Math.abs(a), Math.abs(b));
  }
  if (typeof a === "boolean" || typeof b === "boolean") return String(a).toUpperCase() === String(b).toUpperCase();
  const na = Number(a), nb = Number(b);
  if (String(a).trim() !== "" && String(b).trim() !== "" && Number.isFinite(na) && Number.isFinite(nb)) {
    return Math.abs(na - nb) <= 1e-6 * Math.max(1, Math.abs(na), Math.abs(nb));
  }
  return String(a).trim() === String(b).trim();
}

const fieldValue = (f) => (f && f.status === "present" ? f.value : null);

/**
 * Reference sets {setName: {prop: value}} vs viewer PropertySet[] for one source.
 * An element may carry several sets with the same name (Revit exports e.g. two "Constraints"
 * sets); IfcOpenShell's get_psets merges them by name, so the viewer side is merged the same way.
 */
export function compareSets(refSets, viewerSets) {
  const byName = new Map();
  for (const s of viewerSets) byName.set(s.name, [...(byName.get(s.name) ?? []), ...s.properties]);
  let expected = 0, found = 0;
  for (const [setName, props] of Object.entries(refSets)) {
    const vs = byName.get(setName) ?? [];
    for (const [prop, value] of Object.entries(props)) {
      expected++;
      const vp = vs.find((p) => p.name === prop);
      if (vp && sameValue(vp.value, value)) found++;
    }
  }
  return { expected, found };
}

/** Returns per-field booleans + property counts for one sampled element. */
export function compareElement(ref, info) {
  if (!info) return { found: false };
  const container = info.container?.status === "present" ? info.container.value : null;
  const refC = ref.container_direct;
  const refMaterials = [...new Set([...(ref.materials_instance ?? []), ...(ref.materials_type ?? [])])].sort();
  const viewerMaterials = [...new Set(info.materials ?? [])].sort();
  const inst = (src) => info.psets.filter((s) => s.source === src);
  const qinst = (src) => info.qtos.filter((s) => s.source === src);
  return {
    found: true,
    globalId: fieldValue(info.globalId) === ref.globalId,
    ifcClass: (fieldValue(info.ifcClass) ?? "").toUpperCase() === ref.ifcClass,
    name: normName(fieldValue(info.name)) === normName(ref.name),
    description: normName(fieldValue(info.description)) === normName(ref.description),
    container:
      (refC === null && container === null) ||
      (refC !== null && container !== null && refC.ifcClass === container.ifcClass && normName(refC.name) === normName(container.name)),
    materials: JSON.stringify(refMaterials) === JSON.stringify(viewerMaterials),
    psetsInstance: compareSets(ref.psets_instance, inst("instance")),
    psetsType: compareSets(ref.psets_type, inst("type")),
    qtosInstance: compareSets(ref.qtos_instance, qinst("instance")),
    qtosType: compareSets(ref.qtos_type, qinst("type")),
  };
}

/** Aggregates element comparisons into percentages. */
export function summarize(rows) {
  const n = rows.length;
  const pct = (k) => (n ? +(100 * rows.filter((r) => r[k] === true).length / n).toFixed(1) : null);
  const ratio = (k) => {
    const e = rows.reduce((s, r) => s + (r[k]?.expected ?? 0), 0);
    const f = rows.reduce((s, r) => s + (r[k]?.found ?? 0), 0);
    return { expected: e, found: f, pct: e ? +((100 * f) / e).toFixed(1) : null };
  };
  return {
    sampled: n,
    globalIdLookup: pct("found"),
    ifcClass: pct("ifcClass"),
    name: pct("name"),
    description: pct("description"),
    container: pct("container"),
    materials: pct("materials"),
    psetsInstance: ratio("psetsInstance"),
    psetsType: ratio("psetsType"),
    qtosInstance: ratio("qtosInstance"),
    qtosType: ratio("qtosType"),
  };
}

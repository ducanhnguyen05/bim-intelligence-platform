/** Pure helpers over the engine-neutral spatial tree (no DOM, unit-tested). */
import type { SpatialNode, TreeElement } from "../engine/ViewerEngine";

/** GlobalId -> spatial node, for every node that has a GlobalId. */
export function indexSpatial(root: SpatialNode | null): Map<string, SpatialNode> {
  const map = new Map<string, SpatialNode>();
  const walk = (n: SpatialNode) => {
    if (n.globalId) map.set(n.globalId, n);
    n.children.forEach(walk);
  };
  if (root) walk(root);
  return map;
}

/** Every element contained in this node or any spatial node below it (de-duplicated, tree order). */
export function descendantElements(node: SpatialNode): string[] {
  const seen = new Set<string>();
  const walk = (n: SpatialNode) => {
    n.elements.forEach((e) => seen.add(e.globalId));
    n.children.forEach(walk);
  };
  walk(node);
  return [...seen];
}

/** Elements grouped by IFC class, classes sorted alphabetically. */
export function groupByClass(elements: readonly TreeElement[]): [string, TreeElement[]][] {
  const groups = new Map<string, TreeElement[]>();
  for (const e of elements) {
    const k = e.ifcClass || "(unknown class)";
    groups.set(k, [...(groups.get(k) ?? []), e]);
  }
  return [...groups.entries()].sort(([a], [b]) => a.localeCompare(b));
}

/** Total number of elements below a node (for the tree's counts). */
export function countElements(node: SpatialNode): number {
  return node.elements.length + node.children.reduce((s, c) => s + countElements(c), 0);
}

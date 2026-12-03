/**
 * Side-panel rendering: selected element's IFC data and the spatial tree.
 * Security: IFC strings are untrusted input (a file can contain "<script>"), so everything is
 * built with DOM APIs + textContent only, never innerHTML.
 */
import type { ElementInfo, Field, PropertySet, SpatialNode } from "../engine/ViewerEngine";
import { countElements, groupByClass } from "./tree-model";

export const ABSENT_TEXT = "not present in file";
/** Element lists longer than this are truncated in the tree (the 3D view still shows them all). */
export const TREE_GROUP_LIMIT = 300;

function el<K extends keyof HTMLElementTagNameMap>(tag: K, text?: string, cls?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

function fieldNode(f: Field<string>, cls?: string): HTMLElement {
  return f.status === "present" ? el("dd", f.value, cls) : el("dd", ABSENT_TEXT, "absent");
}

export function formatValue(v: string | number | boolean | null): string {
  if (v === null) return "—";
  if (typeof v === "number") return Number.isInteger(v) ? String(v) : String(Math.round(v * 1e6) / 1e6);
  if (typeof v === "boolean") return v ? "True" : "False";
  return v;
}

function setsSection(title: string, sets: PropertySet[], emptyText: string, testId: string): HTMLElement {
  const wrap = el("section");
  wrap.dataset.testid = testId;
  wrap.append(el("h3", `${title} (${sets.length})`));
  if (!sets.length) {
    wrap.append(el("p", emptyText, "absent"));
    return wrap;
  }
  for (const s of sets) {
    const d = el("details", undefined, "set");
    d.open = sets.length <= 3;
    const sum = el("summary", s.name);
    if (s.source === "type") sum.append(el("span", "from type", "tag type"));
    sum.append(el("span", `${s.properties.length}`, "tag"));
    d.append(sum);
    const table = el("table", undefined, "props");
    for (const p of s.properties) {
      const tr = el("tr");
      tr.append(el("td", p.name), el("td", formatValue(p.value)));
      table.append(tr);
    }
    d.append(table);
    wrap.append(d);
  }
  return wrap;
}

export interface SelectionExtras {
  /** For a spatial node: how many elements it contains (Hide/Isolate act on them). */
  containedElements?: number;
}

export function renderElementInfo(target: HTMLElement, info: ElementInfo | null, extras: SelectionExtras = {}): void {
  target.replaceChildren();
  if (!info) {
    target.append(el("p", "No IFC data found for this element.", "absent"));
    return;
  }
  const title = el("p", info.name.status === "present" ? info.name.value : "(unnamed)", "sel-title");
  if (info.ifcClass.status === "present") title.append(el("span", info.ifcClass.value, "cls"));
  const dl = el("dl", undefined, "kv");
  const container =
    info.container.status === "present"
      ? el("dd", `${info.container.value.name ?? "(unnamed)"} · ${info.container.value.ifcClass}`)
      : el("dd", ABSENT_TEXT, "absent");
  const materials = info.materials.length ? el("dd", info.materials.join(", ")) : el("dd", ABSENT_TEXT, "absent");
  dl.append(
    el("dt", "GlobalId"), fieldNode(info.globalId, "mono"),
    el("dt", "IFC class"), fieldNode(info.ifcClass),
    el("dt", "Name"), fieldNode(info.name),
    el("dt", "Description"), fieldNode(info.description),
    el("dt", "Container"), container,
    el("dt", "Materials"), materials,
  );
  if (extras.containedElements !== undefined) dl.append(el("dt", "Contains"), el("dd", `${extras.containedElements} elements`));
  target.append(
    title,
    dl,
    setsSection("Property sets", info.psets, "No property sets in file for this element.", "psets"),
    setsSection("Quantities", info.qtos, "No quantity sets in file for this element.", "qtos"),
  );
}

export interface TreeHandlers {
  onSelect: (globalId: string) => void;
  getNames: (globalIds: readonly string[]) => Promise<(string | null)[]>;
}

function nodeButton(label: string, globalId: string, onSelect: (g: string) => void): HTMLButtonElement {
  const b = el("button", label, "node");
  b.type = "button";
  b.dataset.gid = globalId;
  b.addEventListener("click", (e) => {
    e.preventDefault(); // inside <summary>: select without toggling the branch
    onSelect(globalId);
  });
  return b;
}

/** Renders the spatial tree. Element lists per class are filled lazily when first opened. */
export function renderTree(target: HTMLElement, root: SpatialNode | null, h: TreeHandlers): void {
  target.replaceChildren();
  if (!root) {
    target.append(el("p", "No spatial structure found in this file.", "absent"));
    return;
  }
  const build = (n: SpatialNode, depth: number): HTMLElement => {
    const d = el("details");
    d.open = depth < 4; // project / site / building / storey expanded
    const sum = el("summary");
    const label = n.name ?? "(unnamed)";
    sum.append(n.globalId ? nodeButton(label, n.globalId, h.onSelect) : el("span", label), el("span", n.ifcClass ?? "", "cls"));
    const total = countElements(n);
    if (total) sum.append(el("span", `· ${total}`, "count"));
    d.append(sum);
    n.children.forEach((c) => d.append(build(c, depth + 1)));
    for (const [cls, items] of groupByClass(n.elements)) {
      const g = el("details");
      const gs = el("summary", cls);
      gs.append(el("span", `${items.length}`, "count"));
      g.append(gs);
      let filled = false;
      g.addEventListener("toggle", async () => {
        if (!g.open || filled) return;
        filled = true;
        const shown = items.slice(0, TREE_GROUP_LIMIT);
        const names = await h.getNames(shown.map((i) => i.globalId));
        const ul = el("ul");
        shown.forEach((item, i) => {
          const li = el("li");
          li.append(nodeButton(names[i] ?? "(unnamed)", item.globalId, h.onSelect));
          ul.append(li);
        });
        if (items.length > shown.length) ul.append(el("li", `… ${items.length - shown.length} more (select them in the 3D view)`, "muted"));
        g.append(ul);
      });
      d.append(g);
    }
    return d;
  };
  const wrap = el("div", undefined, "tree");
  wrap.append(build(root, 0));
  target.append(wrap);
}

/** Marks the selected GlobalId in the tree (if its entry is rendered). */
export function markTreeSelection(target: HTMLElement, globalId: string | null): void {
  target.querySelectorAll(".node.selected").forEach((b) => b.classList.remove("selected"));
  if (!globalId) return;
  target.querySelectorAll<HTMLElement>(".node").forEach((b) => b.dataset.gid === globalId && b.classList.add("selected"));
}

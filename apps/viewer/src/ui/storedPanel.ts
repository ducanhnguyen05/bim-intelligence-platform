/**
 * "Stored in project" section of the property panel, shown for models opened from a project.
 * It shows the element's stable reference and whether the server's stored data (IfcOpenShell) agrees with
 * what the viewer read from the same file (web-ifc). textContent only.
 */
import type { ReviewReason, StoredElement } from "../api/client";
import type { Comparison } from "../api/stored";

function el<K extends keyof HTMLElementTagNameMap>(tag: K, text?: string, cls?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

export function describeReason(r: ReviewReason): string {
  if (r.code === "duplicate_global_id") return `v${r.version}: ${r.elements ?? "several"} elements in the file share this GlobalId`;
  if (r.code === "class_changed") return `v${r.version}: IFC class changed from ${r.from} to ${r.to}`;
  return `v${r.version}: ${r.code}`;
}

export function storedSection(stored: StoredElement | null, cmp: Comparison | null, error?: string): HTMLElement {
  const s = el("section", undefined, "stored");
  s.dataset.testid = "stored-section";
  s.append(el("h3", "Stored in project"));
  if (error) {
    s.append(el("p", error, "form-error"));
    return s;
  }
  if (!stored) {
    s.append(el("p", "This element is not in the project's stored data.", "absent"));
    return s;
  }
  const dl = el("dl", undefined, "kv");
  const row = (k: string, v: string, cls?: string) => dl.append(el("dt", k), el("dd", v, cls));
  row("Reference", stored.bim_object.id, "mono");
  row(
    "History",
    `in versions ${stored.bim_object.first_version}–${stored.bim_object.last_seen_version} · ${stored.bim_object.status}`,
  );
  row("STEP line", `#${stored.step_id}`, "mono");
  if (stored.storey_name) row("Storey", stored.storey_name);
  s.append(dl);
  if (stored.bim_object.needs_review) {
    const warn = el("div", undefined, "identity-review");
    warn.dataset.testid = "identity-review";
    warn.append(el("p", "⚠ Identity needs review: this reference may now stand for a different element."));
    const ul = el("ul", undefined, "small");
    for (const r of stored.bim_object.review_reasons) ul.append(el("li", describeReason(r)));
    warn.append(ul);
    s.append(warn);
  }
  if (cmp) {
    const ok = cmp.differences.length === 0;
    const p = el(
      "p",
      ok
        ? `✓ All ${cmp.checked} stored values match what the viewer reads from the file.`
        : `${cmp.differences.length} of ${cmp.checked} stored values differ from the viewer's reading:`,
      ok ? "agree" : "disagree",
    );
    p.dataset.testid = "stored-agreement";
    s.append(p);
    if (!ok) {
      const ul = el("ul", undefined, "small");
      for (const d of cmp.differences.slice(0, 20)) ul.append(el("li", d));
      s.append(ul);
    }
  }
  return s;
}

/**
 * The property panel of a model saved in a project: IFC / Tasks / Materials / Service, as the role allows.
 * A tab the role has no access to is not rendered at all. Files opened locally have no role and no tabs.
 */
import type { Role } from "../api/client";
import { t } from "../i18n";
import { hasService } from "../service/model";
import { hasTasks } from "../tasks/model";
import { el } from "./dom";

export type PropTab = "ifc" | "tasks" | "materials" | "service";

/** Content of a tab that loads by itself; `stop` ends its refreshes when another element is selected. */
export interface PanelSection {
  node: HTMLElement;
  stop: () => void;
}

export function propertyTabs(role: Role | null | undefined): PropTab[] {
  const tabs: PropTab[] = ["ifc"];
  if (hasTasks(role)) tabs.push("tasks");
  if (hasTasks(role) || role === "logistics") tabs.push("materials");
  if (hasService(role)) tabs.push("service");
  return tabs;
}

/** The tab to open: the one the user chose last, else the role's own work, else the IFC data. */
export function initialTab(tabs: PropTab[], chosen: PropTab | null): PropTab {
  if (chosen && tabs.includes(chosen)) return chosen;
  return tabs.includes("tasks") ? "tasks" : tabs.includes("service") ? "service" : "ifc";
}

/** Renders the tabs and their panels. All panels stay in the page; the inactive ones are hidden. */
export function renderPropertyTabs(panels: [PropTab, HTMLElement][], active: PropTab, onChoose: (tab: PropTab) => void): { nodes: HTMLElement[]; setCount: (tab: PropTab, n: number) => void } {
  const bar = el("div", undefined, "prop-tabs");
  bar.setAttribute("role", "tablist");
  bar.setAttribute("aria-label", t("ptab.aria"));
  bar.dataset.testid = "property-tabs";
  const buttons = new Map<PropTab, HTMLButtonElement>();
  const open = (tab: PropTab, focus = false) => {
    for (const [id, b] of buttons) {
      const on = id === tab;
      b.setAttribute("aria-selected", String(on));
      b.tabIndex = on ? 0 : -1;
      if (on && focus) b.focus();
    }
    for (const [id, node] of panels) node.hidden = id !== tab;
  };
  for (const [id, node] of panels) {
    const b = el("button");
    b.type = "button";
    b.id = `prop-tab-${id}`;
    b.dataset.tab = id;
    b.setAttribute("role", "tab");
    b.setAttribute("aria-controls", `prop-panel-${id}`);
    const text = el("span", t(`ptab.${id}`));
    text.dataset.i18n = `ptab.${id}`; // follows the language switch (translateStatic)
    b.append(text);
    b.addEventListener("click", () => {
      open(id);
      onChoose(id);
    });
    b.addEventListener("keydown", (e) => {
      const step = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
      if (!step) return;
      e.preventDefault();
      const next = panels[(panels.findIndex(([p]) => p === id) + step + panels.length) % panels.length][0];
      open(next, true);
      onChoose(next);
    });
    node.id = `prop-panel-${id}`;
    node.setAttribute("role", "tabpanel");
    node.setAttribute("aria-labelledby", b.id);
    buttons.set(id, b);
    bar.append(b);
  }
  open(active);
  return {
    nodes: [bar, ...panels.map(([, n]) => n)],
    setCount: (tab, n) => {
      const b = buttons.get(tab);
      if (!b) return;
      b.querySelector(".count")?.remove();
      if (n) b.append(el("span", String(n), "count"));
    },
  };
}

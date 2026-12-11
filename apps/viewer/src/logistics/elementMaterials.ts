/**
 * The Materials tab of the property panel: material readiness and requirements of the work on the selected element.
 * Owners, managers and workers reach it through the tasks they may see; Logistics through its requirement queue.
 * Read-only: changes are made on the task page and in the Logistics workspace. English, like those pages.
 */
import { api, ApiError, type Role, type StoredElement, type Version } from "../api/client";
import { logistics, type TaskMaterials } from "../api/logistics";
import { isManager } from "../tasks/model";
import { statusBadge } from "../tasks/taskViews";
import type { Workspace } from "../tasks/workspace";
import type { PanelSection } from "../ui/propertyTabs";
import { el, link, message } from "../ui/dom";
import { workerMaterials } from "./taskMaterials";
import { readinessBadge, requirementFigures, reviewChip } from "./views";

function queueItem(m: TaskMaterials, hash: string): HTMLElement {
  const li = el("li", undefined, "task-item");
  const top = el("div", undefined, "task-top");
  top.append(el("strong", m.task.title), readinessBadge(m.readiness));
  const ul = el("ul", undefined, "req-list compact");
  for (const r of m.requirements) {
    const item = el("li", undefined, "req-item");
    const title = el("div", undefined, "task-top");
    title.append(el("strong", r.material.code), r.material.name, reviewChip(r.status));
    item.append(title, requirementFigures(r));
    ul.append(item);
  }
  li.append(top, ul, link("Open in Logistics", hash, "small"));
  return li;
}

export function elementMaterials(ws: Workspace, role: Role, projectId: string, version: Version, globalId: string, stored: StoredElement | null): PanelSection {
  const node = el("section", undefined, "element-materials");
  node.dataset.testid = "element-materials";
  let stopped = false;
  let shown = "";

  async function load(): Promise<void> {
    try {
      const list = el("ul", undefined, "task-list");
      let stamp: string;
      let empty: string;
      if (role === "logistics") {
        const items = stored ? (await logistics.queue(projectId, { bim_object: stored.bim_object.id })).results : [];
        stamp = JSON.stringify(items);
        empty = "No open task on this element has material requirements.";
        list.append(...items.map((m) => queueItem(m, `#/projects/${projectId}/logistics/requirements`)));
      } else {
        const tasks = (await api.tasks(projectId, { model: version.model, global_id: globalId })).results;
        stamp = JSON.stringify(tasks);
        empty = isManager(role) ? "No tasks on this element, so no material requirements." : "No task of yours on this element.";
        for (const t of tasks) {
          const li = el("li", undefined, "task-item");
          const top = el("div", undefined, "task-top");
          top.append(statusBadge(t.status), el("strong", t.title), readinessBadge(t.readiness));
          li.append(top);
          // Only tasks with requirements have more to load.
          if (t.readiness && t.readiness.state !== "not_defined" && t.readiness.state !== "not_required") li.append(workerMaterials(t.id, async () => false));
          if (isManager(role)) li.append(link("Open the task", `#/projects/${projectId}/tasks/${t.id}`, "small"));
          list.append(li);
        }
      }
      if (stopped || stamp === shown) return;
      shown = stamp;
      node.replaceChildren(list.childElementCount ? list : el("p", empty, "muted"));
    } catch (e) {
      if (stopped) return;
      shown = "";
      node.replaceChildren(el("p", e instanceof ApiError && e.status === 403 ? "Your role does not include this element's materials." : `Materials unavailable: ${message(e)}`, "form-error"));
    }
  }

  const unsubscribe = ws.subscribe((event) => {
    if (event === "refresh") void load();
  });
  node.append(el("p", "Loading…", "muted small"));
  void load();
  return {
    node,
    stop: () => {
      stopped = true;
      unsubscribe();
    },
  };
}

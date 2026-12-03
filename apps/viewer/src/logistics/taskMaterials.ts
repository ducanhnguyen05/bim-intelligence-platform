/**
 * The Materials section of a task: the manager's drawer (define requirements, see review results, readiness and
 * estimates) and the worker's task card (their own task's requirements, what is missing and when it is expected).
 * Workers receive no stock figures and no commercial data from the server; nothing here hides anything.
 */
import { api, ApiError, type TaskDetail } from "../api/client";
import { logistics, type Material, type Requirement, type TaskMaterials } from "../api/logistics";
import { busy, button, el, labelled, message } from "../ui/dom";
import { estimateLine, qty, readinessBadge, requirementFigures, reviewChip, reviewCommentLine } from "./views";

const staleText = "Someone else changed this meanwhile. The latest version is shown; check it and try again.";

async function staleAware(onChanged: () => Promise<void>, fn: () => Promise<unknown>): Promise<void> {
  try {
    await fn();
  } catch (e) {
    if (e instanceof ApiError && e.code === "stale") {
      await onChanged();
      throw new Error(staleText);
    }
    throw e;
  }
  await onChanged();
}

function materialTitle(r: Requirement): HTMLElement {
  const t = el("div", undefined, "req-title");
  t.append(el("strong", r.material.code), ` ${r.material.name}`);
  if (r.material.archived) t.append(el("span", "archived", "flag"));
  return t;
}

/** Owners and managers: the Materials section of the task drawer. */
export function managerMaterials(projectId: string, task: TaskDetail, onChanged: () => Promise<void>, onRefused: (e: unknown) => Promise<boolean>): HTMLElement {
  const section = el("section", undefined, "task-materials");
  section.dataset.testid = "task-materials";
  section.append(el("h4", "Materials"), el("p", "Loading…", "muted small"));
  void logistics.taskMaterials(task.id).then(
    (m) => section.replaceChildren(...managerBody(projectId, task, m, onChanged)),
    async (e) => {
      if (!(await onRefused(e))) section.replaceChildren(el("h4", "Materials"), el("p", message(e), "form-error"));
    },
  );
  return section;
}

function managerBody(projectId: string, task: TaskDetail, m: TaskMaterials, onChanged: () => Promise<void>): HTMLElement[] {
  const open = task.status !== "completed";
  const head = el("div", undefined, "materials-head");
  head.append(el("h4", "Materials"), readinessBadge(m.readiness));
  const err = el("p", undefined, "form-error");
  const parts: HTMLElement[] = [head];

  if (!m.requirements.length) {
    const box = el("input");
    box.type = "checkbox";
    box.checked = m.materials_not_required;
    box.disabled = !open;
    box.dataset.testid = "no-materials";
    box.addEventListener("change", () => {
      err.textContent = "";
      void staleAware(onChanged, () => api.updateTask(task.id, task.row_version, { materials_not_required: box.checked })).catch((e) => {
        box.checked = !box.checked;
        err.textContent = message(e);
      });
    });
    const label = labelled(" No materials needed for this task", box, "check");
    label.prepend(box);
    parts.push(label);
    if (!m.materials_not_required) parts.push(el("p", "No materials defined yet. Add what the work needs; Logistics reviews each request.", "muted small"));
  }

  const list = el("ul", undefined, "req-list");
  for (const r of m.requirements) list.append(managerRequirement(r, open, onChanged, err));
  if (m.requirements.length) parts.push(list);
  parts.push(err);
  if (open) parts.push(addRequirementForm(projectId, task, onChanged));
  else parts.push(el("p", "The task is completed: its requirements are frozen. Reopen it to change them.", "muted small"));
  return parts;
}

function managerRequirement(r: Requirement, open: boolean, onChanged: () => Promise<void>, err: HTMLElement): HTMLLIElement {
  const li = el("li", undefined, "req-item");
  li.dataset.code = r.material.code;
  li.dataset.requirementId = r.id;
  const top = el("div", undefined, "task-top");
  top.append(materialTitle(r), reviewChip(r.status));
  li.append(top, requirementFigures(r));
  const est = estimateLine(r);
  if (est) li.append(est);
  const comment = reviewCommentLine(r);
  if (comment) li.append(comment);
  if (r.note) li.append(el("p", `Note: ${r.note}`, "small muted"));
  if (!open || r.row_version === undefined) return li;
  const rv = r.row_version;
  const actions = el("div", undefined, "card-actions");
  const edit = button("Change quantity", () => {
    const form = el("form", undefined, "inline-form");
    const q = el("input");
    q.value = r.required;
    q.inputMode = "decimal";
    q.setAttribute("aria-label", `New quantity of ${r.material.code}`);
    const save = el("button", "Save", "btn small primary");
    save.type = "submit";
    form.append(q, el("span", r.material.unit, "muted small"), save, button("Cancel", () => form.replaceWith(actions), "btn small"));
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      void busy(save, err, () => staleAware(onChanged, () => logistics.updateRequirement(r.id, rv, { quantity: q.value.trim() })));
    });
    actions.replaceWith(form);
    q.focus();
  }, "btn small");
  const cancel = button("Cancel requirement", () => {
    const box = el("span", undefined, "confirm-box");
    const reserved = r.reserved !== "0" ? ` Its reservation of ${qty(r.reserved, r.material.unit)} is released.` : "";
    const yes = button("Cancel it", () => busy(yes, err, () => staleAware(onChanged, () => logistics.cancelRequirement(r.id, rv))), "btn small danger");
    box.append(el("span", `Cancel the requirement for ${r.material.code}?${reserved} `, "small"), yes, button("Keep", () => box.replaceWith(actions), "btn small"));
    actions.replaceWith(box);
  }, "btn small");
  actions.append(edit, cancel);
  li.append(actions);
  if (r.status !== "pending_review") li.append(el("p", "Changing the quantity sends it back to Logistics for review.", "muted small"));
  return li;
}

/** Add a requirement: catalog search on code or name, quantity, note. */
function addRequirementForm(projectId: string, task: TaskDetail, onChanged: () => Promise<void>): HTMLElement {
  const details = el("details", undefined, "new-task");
  details.dataset.testid = "add-requirement";
  details.append(el("summary", "Add material"));
  const form = el("form", undefined, "task-form");
  const search = el("input");
  search.placeholder = "Code or name";
  search.setAttribute("aria-label", "Material");
  search.autocomplete = "off";
  const listId = `catalog-${task.id}`;
  search.setAttribute("list", listId);
  const options = el("datalist");
  options.id = listId;
  const picked = el("p", undefined, "muted small");
  const quantity = el("input");
  quantity.inputMode = "decimal";
  quantity.required = true;
  quantity.setAttribute("aria-label", "Quantity");
  const note = el("input");
  note.maxLength = 2000;
  note.setAttribute("aria-label", "Note");
  const add = el("button", "Add material", "btn primary");
  add.type = "submit";
  const err = el("p", undefined, "form-error");
  form.append(labelled("Material", search), options, picked, labelled("Quantity", quantity), labelled("Note (optional)", note), add, err);
  details.append(form);

  let found: Material[] = [];
  let seq = 0;
  const label = (m: Material) => `${m.code} — ${m.name}`;
  const current = () => found.find((m) => label(m) === search.value || m.code === search.value.trim().toUpperCase()) ?? null;
  const show = () => {
    const m = current();
    picked.textContent = m ? `${m.name} · counted in ${m.unit} · available now ${qty(m.available, m.unit)}${m.incoming !== "0" ? ` · ${qty(m.incoming, m.unit)} on order` : ""}` : "";
  };
  search.addEventListener("input", async () => {
    const q = search.value.includes(" — ") ? search.value.split(" — ")[0] : search.value.trim();
    const mine = ++seq;
    if (!q) return;
    try {
      const page = await logistics.materials(projectId, { q });
      if (mine !== seq) return;
      found = page.results;
      options.replaceChildren(...found.map((m) => Object.assign(el("option"), { value: label(m) })));
      show();
    } catch {
      // the list is only a help; submitting reports errors
    }
  });
  search.addEventListener("change", show);
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    void busy(add, err, async () => {
      const m = current();
      if (!m) throw new Error("Choose a material from the catalog list.");
      await staleAware(onChanged, () => logistics.addRequirement(task.id, { material_id: m.id, quantity: quantity.value.trim(), note: note.value }));
    });
  });
  return details;
}

/** Workers: their own task's materials. What is missing and when it is expected; no stock, no prices. */
export function workerMaterials(taskId: string, onRefused: (e: unknown) => Promise<boolean>): HTMLElement {
  const section = el("div", undefined, "task-materials worker");
  section.dataset.testid = "worker-materials";
  void logistics.taskMaterials(taskId).then(
    (m) => {
      if (!m.requirements.length) return section.replaceChildren();
      const ul = el("ul", undefined, "req-list compact");
      for (const r of m.requirements) {
        const li = el("li", undefined, "req-item");
        li.dataset.code = r.material.code;
        const top = el("div", undefined, "task-top");
        top.append(materialTitle(r));
        if (r.status !== "approved") top.append(reviewChip(r.status));
        li.append(top, requirementFigures(r));
        const est = estimateLine(r);
        if (est) li.append(est);
        const comment = reviewCommentLine(r);
        if (comment) li.append(comment);
        ul.append(li);
      }
      section.replaceChildren(el("div", "Materials for this task", "small strong"), ul);
    },
    async (e) => {
      if (!(await onRefused(e))) section.replaceChildren(el("p", `Materials unavailable: ${message(e)}`, "form-error"));
    },
  );
  return section;
}

/**
 * Project workspace pages: navigation, Tasks (management for owners and managers, "My tasks" for workers) and
 * Members. Rendered in the page overlay above the viewer, so the 3D model stays loaded while they are open.
 */
import { api, type IfcModelDto, type Member, type Priority, type Project, type ReadinessCounts, type Released, type Role, type Task, type TaskDetail, type TaskFilters } from "../api/client";
import { STATUS_LABEL, STATUSES, type TaskStatus } from "../tasks/colors";
import { isManager } from "../tasks/model";
import {
  deadlineText,
  elementLabel,
  elementWarningLine,
  historyList,
  PRIORITY_LABEL,
  statusBadge,
  statusControls,
  summaryCards,
} from "../tasks/taskViews";
import type { Workspace } from "../tasks/workspace";
import { managerMaterials, workerMaterials } from "../logistics/taskMaterials";
import { READINESS_LABEL, READINESS_STATES, readinessBadge } from "../logistics/views";
import { busy, button, el, errorLine, labelled, link, message, select } from "./dom";
import { hasService, managesService } from "../service/model";
import { t } from "../i18n";

export interface WorkspaceContext {
  ws: Workspace;
  navigate(hash: string): void;
  /** Opens the task's model (its current version) in the 3D view and selects and frames the element. */
  focusTask(task: Task): Promise<void>;
  /** The same for an element of a model (the Logistics workspace knows tasks only by their element). */
  focusElement(modelId: string, globalId: string): Promise<void>;
}

export type Tab = "overview" | "model" | "tasks" | "logistics" | "service" | "members";


/** Owners and Logistics members work in the Logistics workspace. */
export const hasLogistics = (role: Role | null | undefined) => role === "owner" || role === "logistics";

/** The role's name in the interface language (the navigation is translated; the pages are English for now). */
export function roleLabel(role: Role | null): string {
  return role ? t(`role.${role}`) : "";
}

/** Tabs of a project, per role. */
export function workspaceTabs(project: Project, active: Tab | null): HTMLElement {
  const nav = el("nav", undefined, "workspace-tabs");
  nav.setAttribute("aria-label", t("tab.aria"));
  const tab = (id: Tab, text: string, hash: string) => {
    const a = link(text, hash, id === active ? "active" : undefined);
    if (id === active) a.setAttribute("aria-current", "page");
    a.dataset.tab = id;
    nav.append(a);
  };
  const base = `#/projects/${project.id}`;
  tab("overview", t("tab.overview"), base);
  tab("model", t("tab.model"), `${base}/model`);
  if (isManager(project.role)) tab("tasks", t("tab.tasks"), `${base}/tasks`);
  else if (project.role === "worker") tab("tasks", t("tab.myTasks"), `${base}/tasks`);
  if (hasLogistics(project.role)) tab("logistics", t("tab.logistics"), `${base}/logistics`);
  if (hasService(project.role)) tab("service", t(managesService(project.role) ? "tab.service" : "tab.myWork"), `${base}/service`);
  if (isManager(project.role)) tab("members", t("tab.members"), `${base}/members`);
  return nav;
}

// ---- tasks ----------------------------------------------------------------------------------

/** Renders the Tasks page. Returns a cleanup function. */
export async function renderTasks(
  root: HTMLElement,
  ctx: WorkspaceContext,
  project: Project,
  head: HTMLElement,
  openTaskId: string | null,
): Promise<() => void> {
  if (isManager(project.role)) return renderManagement(root, ctx, project, head, openTaskId);
  if (project.role === "worker") return renderMyTasks(root, ctx, project, head);
  root.replaceChildren(head, el("p", "Your role in this project does not include tasks.", "muted"));
  return () => {};
}

function focusButton(ctx: WorkspaceContext, t: Task): HTMLButtonElement {
  const b = button("Show in 3D", () => ctx.focusTask(t), "btn small");
  if (t.element.status === "removed") {
    b.disabled = true;
    b.title = "The element is not in the model's current version.";
  }
  return b;
}

async function renderManagement(
  root: HTMLElement,
  ctx: WorkspaceContext,
  project: Project,
  head: HTMLElement,
  openTaskId: string | null,
): Promise<() => void> {
  let stopped = false;
  const err = errorLine();
  const summaryEl = el("div");
  const filters: TaskFilters = {};
  let page = 1;
  let drawerTaskId = openTaskId;

  const [members, models] = await Promise.all([api.members(project.id), api.models(project.id)]).catch((e) => {
    err.textContent = message(e);
    return [[] as Member[], [] as IfcModelDto[]] as const;
  });
  const workers = members.filter((m) => m.role === "worker");

  // Filters
  const bar = el("form", undefined, "filters");
  bar.dataset.testid = "task-filters";
  const status = select<string>([["", "Any status"], ...STATUSES.map((s): [string, string] => [s, STATUS_LABEL[s]])], "", "Status");
  const assignee = select<string>(
    [["", "Anyone"], ["none", "Unassigned"], ...workers.map((w): [string, string] => [String(w.user_id), w.username])],
    "",
    "Assignee",
  );
  const priority = select<string>([["", "Any priority"], ["high", "High"], ["normal", "Normal"], ["low", "Low"]], "", "Priority");
  const model = select<string>([["", "All models"], ...models.map((m): [string, string] => [m.id, m.name])], "", "Model");
  const storey = el("input");
  storey.placeholder = "Storey";
  storey.setAttribute("aria-label", "Storey");
  storey.setAttribute("list", "storey-options");
  const storeyOptions = el("datalist");
  storeyOptions.id = "storey-options";
  const overdue = el("input");
  overdue.type = "checkbox";
  const overdueLabel = labelled(" Overdue only", overdue, "check");
  overdueLabel.prepend(overdue);
  const readiness = select<string>(
    [["", "Any materials state"], ...READINESS_STATES.map((s): [string, string] => [s, READINESS_LABEL[s]])],
    "",
    "Materials",
  );
  const atRisk = el("input");
  atRisk.type = "checkbox";
  const atRiskLabel = labelled(" Materials at risk", atRisk, "check");
  atRiskLabel.prepend(atRisk);
  atRiskLabel.title = "Open tasks due within 7 days (or overdue) whose materials are not ready";
  for (const c of [status, assignee, priority, model, overdue, readiness, atRisk]) c.addEventListener("change", () => apply());
  storey.addEventListener("change", () => apply());
  bar.append(status, assignee, priority, model, storey, storeyOptions, overdueLabel, readiness, atRiskLabel);
  bar.addEventListener("submit", (e) => {
    e.preventDefault();
    apply();
  });

  const table = el("table", undefined, "task-table");
  table.dataset.testid = "task-table";
  const pager = el("div", undefined, "pager");
  const drawer = el("aside", undefined, "drawer");
  drawer.dataset.testid = "task-drawer";
  drawer.hidden = true;
  const layout = el("div", undefined, "management");
  const tableWrap = el("div", undefined, "table-wrap");
  tableWrap.append(table, pager);
  layout.append(tableWrap, drawer);
  root.replaceChildren(head, summaryEl, bar, err, layout);
  root.classList.add("wide");

  function apply() {
    filters.status = status.value || undefined;
    filters.assignee = assignee.value || undefined;
    filters.priority = priority.value || undefined;
    filters.model = model.value || undefined;
    filters.storey = storey.value.trim() || undefined;
    filters.overdue = overdue.checked ? "1" : undefined;
    filters.readiness = readiness.value || undefined;
    filters.at_risk = atRisk.checked ? "1" : undefined;
    page = 1;
    void load();
  }

  async function load() {
    if (stopped) return;
    err.textContent = "";
    try {
      const [summary, list] = await Promise.all([api.summary(project.id), api.tasks(project.id, { ...filters, page: String(page) })]);
      if (stopped) return;
      summaryEl.replaceChildren(summaryCards(summary));
      renderTable(list.results);
      const storeys = new Set(list.results.map((t) => t.element.storey).filter((s): s is string => !!s));
      for (const s of storeys) {
        if (![...storeyOptions.options].some((o) => o.value === s)) storeyOptions.append(Object.assign(el("option"), { value: s }));
      }
      pager.replaceChildren(el("span", `${list.count} task(s)`, "muted small"));
      if (list.previous) pager.append(button("← Previous", () => ((page -= 1), load()), "btn small"));
      if (list.next) pager.append(button("Next →", () => ((page += 1), load()), "btn small"));
      if (drawerTaskId) await openDrawer(drawerTaskId);
    } catch (e) {
      if (!stopped && !(await ctx.ws.onRefused(e))) err.textContent = message(e);
    }
  }

  function renderTable(tasks: Task[]) {
    const headRow = el("tr");
    for (const h of ["Task", "Element", "Storey", "Assignee", "Status", "Materials", "Priority", "Deadline", ""]) headRow.append(el("th", h));
    const thead = el("thead");
    thead.append(headRow);
    const tbody = el("tbody");
    if (!tasks.length) {
      const tr = el("tr");
      const td = el("td", Object.values(filters).some(Boolean) ? "No tasks match these filters." : "No tasks yet. Open a model, select an element and create a task.", "muted");
      td.colSpan = 9;
      tr.append(td);
      tbody.append(tr);
    }
    for (const t of tasks) {
      const tr = el("tr", undefined, t.id === drawerTaskId ? "selected" : undefined);
      tr.dataset.taskId = t.id;
      const titleCell = el("td");
      const open = button(t.title, () => openDrawer(t.id), "btn link task-title");
      titleCell.append(open);
      const elementCell = el("td", elementLabel(t));
      if (t.element.status === "removed") elementCell.append(el("span", "⚠ removed", "flag"));
      else if (t.element.needs_review) elementCell.append(el("span", "⚠ needs review", "flag"));
      const statusCell = el("td");
      statusCell.append(statusBadge(t.status));
      const deadline = el("td", deadlineText(t), t.overdue ? "overdue" : undefined);
      const actions = el("td");
      actions.append(focusButton(ctx, t));
      statusCell.className = "nowrap";
      actions.className = "nowrap";
      const materialsCell = el("td");
      materialsCell.append(readinessBadge(t.readiness));
      tr.append(titleCell, elementCell, el("td", t.element.storey ?? "—"), el("td", t.assignee?.username ?? "Unassigned", "nowrap"), statusCell, materialsCell, el("td", PRIORITY_LABEL[t.priority], "nowrap"), deadline, actions);
      tbody.append(tr);
    }
    table.replaceChildren(thead, tbody);
  }

  async function openDrawer(taskId: string) {
    drawerTaskId = taskId;
    let t: TaskDetail;
    try {
      t = await api.task(taskId);
    } catch (e) {
      if (await ctx.ws.onRefused(e)) return;
      drawer.hidden = false;
      drawer.replaceChildren(el("p", message(e), "form-error"));
      return;
    }
    if (stopped || drawerTaskId !== taskId) return;
    for (const tr of table.querySelectorAll("tr[data-task-id]")) tr.classList.toggle("selected", (tr as HTMLElement).dataset.taskId === taskId);
    drawer.hidden = false;
    drawer.replaceChildren(...taskDrawer(project.id, t, workers, ctx, async () => {
      await ctx.ws.changed();
    }, () => {
      drawerTaskId = null;
      drawer.hidden = true;
      history.replaceState(null, "", `#/projects/${project.id}/tasks`);
      for (const tr of table.querySelectorAll("tr.selected")) tr.classList.remove("selected");
    }));
  }

  const unsubscribe = ctx.ws.subscribe((event) => {
    if (event === "refresh") void load();
  });
  await load();
  return () => {
    stopped = true;
    unsubscribe();
    root.classList.remove("wide");
  };
}

function taskDrawer(
  projectId: string,
  t: TaskDetail,
  workers: Member[],
  ctx: WorkspaceContext,
  onChanged: () => Promise<void>,
  onClose: () => void,
): HTMLElement[] {
  const head = el("div", undefined, "drawer-head");
  head.append(el("h3", t.title), button("Close", onClose, "btn small"));
  const info = el("dl", undefined, "kv");
  const row = (k: string, v: string | HTMLElement) => {
    const dd = el("dd");
    dd.append(v);
    info.append(el("dt", k), dd);
  };
  row("Status", statusBadge(t.status));
  row("Element", elementLabel(t));
  row("GlobalId", t.element.global_id);
  row("Model", t.model.name);
  row("Storey", t.element.storey ?? "—");
  row("Created by", t.created_by ?? "—");
  const warn = elementWarningLine(t);

  // Edit form (row_version-aware)
  const form = el("form", undefined, "task-form");
  form.dataset.testid = "task-edit";
  const title = el("input");
  title.value = t.title;
  title.maxLength = 200;
  title.required = true;
  const instructions = el("textarea");
  instructions.value = t.instructions;
  instructions.rows = 3;
  const assignee = select<string>([["", "Unassigned"], ...workers.map((w): [string, string] => [String(w.user_id), w.username])], t.assignee ? String(t.assignee.id) : "");
  if (t.assignee && !workers.some((w) => w.user_id === t.assignee!.id)) {
    const o = el("option", `${t.assignee.username} (no longer a worker)`);
    o.value = String(t.assignee.id);
    assignee.append(o);
    assignee.value = o.value;
  }
  const deadline = el("input");
  deadline.type = "date";
  deadline.value = t.deadline ?? "";
  const priority = select<Priority>([["normal", "Normal"], ["high", "High"], ["low", "Low"]], t.priority);
  const save = el("button", "Save changes", "btn primary");
  save.type = "submit";
  const err = el("p", undefined, "form-error");
  form.append(labelled("Title", title), labelled("Instructions", instructions), labelled("Assignee", assignee), labelled("Deadline", deadline), labelled("Priority", priority), save, err);
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    void busy(save, err, async () => {
      const edit: Record<string, unknown> = {};
      if (title.value !== t.title) edit.title = title.value;
      if (instructions.value !== t.instructions) edit.instructions = instructions.value;
      if ((deadline.value || null) !== t.deadline) edit.deadline = deadline.value || null;
      if (priority.value !== t.priority) edit.priority = priority.value;
      const newAssignee = assignee.value ? Number(assignee.value) : null;
      if (newAssignee !== (t.assignee?.id ?? null)) edit.assignee_id = newAssignee;
      try {
        await api.updateTask(t.id, t.row_version, edit);
      } catch (ex) {
        if ((ex as { code?: string }).code === "stale") {
          await onChanged();
          throw new Error("Someone else changed this task meanwhile. The latest version is shown; check it and save again.");
        }
        throw ex;
      }
      await onChanged();
    });
  });

  const statusSection = el("section");
  statusSection.append(el("h4", "Change status"), statusControls(t, () => onChanged()));
  const actions = el("div", undefined, "card-actions");
  actions.append(focusButton(ctx, t));
  const materials = managerMaterials(projectId, t, onChanged, (e) => ctx.ws.onRefused(e));
  return [head, info, ...(warn ? [warn] : []), actions, statusSection, materials, el("h4", "Edit"), form, historyList(t)];
}

/** " · Materials: 2 ready, 1 not ready" for the worker's open tasks. */
function materialsLine(r: ReadinessCounts | undefined): string {
  if (!r) return "";
  const parts = (["ready", "partial", "not_ready", "awaiting_review"] as const)
    .filter((s) => r.by_state[s])
    .map((s) => `${r.by_state[s]} ${READINESS_LABEL[s].replace(/^Materials /, "").toLowerCase()}`);
  return parts.length ? ` · Materials: ${parts.join(", ")}` : "";
}

async function renderMyTasks(root: HTMLElement, ctx: WorkspaceContext, project: Project, head: HTMLElement): Promise<() => void> {
  let stopped = false;
  const err = errorLine();
  const summaryEl = el("p", undefined, "my-summary");
  summaryEl.dataset.testid = "my-summary";
  const status = select<string>([["open", "Open tasks"], ["", "All"], ...STATUSES.map((s): [string, string] => [s, STATUS_LABEL[s]])], "open", "Status");
  const priority = select<string>([["", "Any priority"], ["high", "High"], ["normal", "Normal"], ["low", "Low"]], "", "Priority");
  const overdue = el("input");
  overdue.type = "checkbox";
  const overdueLabel = labelled(" Overdue only", overdue, "check");
  overdueLabel.prepend(overdue);
  for (const c of [status, priority, overdue]) c.addEventListener("change", () => void load());
  const bar = el("div", undefined, "filters");
  bar.append(status, priority, overdueLabel, button("Show my tasks in 3D", () => ctx.navigate(`#/projects/${project.id}/model`), "btn"));
  const list = el("div", undefined, "task-cards");
  list.dataset.testid = "my-tasks";
  root.replaceChildren(head, summaryEl, bar, err, list);

  async function load() {
    if (stopped) return;
    err.textContent = "";
    const s = status.value;
    const filters: TaskFilters = {
      status: s === "open" ? "not_started,in_progress,blocked" : s || undefined,
      priority: priority.value || undefined,
      overdue: overdue.checked ? "1" : undefined,
    };
    try {
      const [summary, page] = await Promise.all([api.mySummary(project.id), api.tasks(project.id, filters)]);
      if (stopped) return;
      summaryEl.textContent =
        `${summary.total} task(s) assigned to you: ` +
        STATUSES.map((st) => `${summary.by_status[st]} ${STATUS_LABEL[st].toLowerCase()}`).join(", ") +
        (summary.overdue ? ` · ${summary.overdue} overdue` : "") +
        materialsLine(summary.readiness);
      list.replaceChildren(...page.results.map((t) => taskCard(t)));
      if (!page.results.length) list.append(el("p", s === "open" ? "No open tasks. Well done!" : "No tasks match.", "muted"));
    } catch (e) {
      if (!stopped && !(await ctx.ws.onRefused(e))) err.textContent = message(e);
    }
  }

  function taskCard(t: Task): HTMLElement {
    const card = el("article", undefined, "task-card");
    card.dataset.taskId = t.id;
    const top = el("div", undefined, "task-top");
    top.append(statusBadge(t.status), el("strong", t.title));
    card.append(top, el("p", `${elementLabel(t)} · ${t.element.storey ?? "no storey"} · ${t.model.name}`, "small"), el("p", `${deadlineText(t)} · ${PRIORITY_LABEL[t.priority]} priority`, t.overdue ? "small overdue" : "muted small"));
    const warn = elementWarningLine(t);
    if (warn) card.append(warn);
    if (t.readiness && t.readiness.state !== "not_defined") {
      const r = el("div", undefined, "card-readiness");
      r.append(readinessBadge(t.readiness));
      card.append(r);
      if (t.status !== "completed" && t.readiness.state !== "not_required") card.append(workerMaterials(t.id, (e) => ctx.ws.onRefused(e)));
    }
    card.append(statusControls(t, () => ctx.ws.changed()));
    const actions = el("div", undefined, "card-actions");
    const details = el("details");
    details.append(el("summary", "Instructions and history"));
    details.addEventListener("toggle", async () => {
      if (!details.open || details.dataset.loaded) return;
      details.dataset.loaded = "1";
      try {
        const d = await api.task(t.id);
        details.append(el("p", d.instructions || "No instructions.", "small"), historyList(d));
      } catch (e) {
        if (!(await ctx.ws.onRefused(e))) details.append(el("p", message(e), "form-error"));
      }
    });
    actions.append(focusButton(ctx, t));
    card.append(actions, details);
    return card;
  }

  const unsubscribe = ctx.ws.subscribe((event) => {
    if (event === "refresh") void load();
  });
  await load();
  return () => {
    stopped = true;
    unsubscribe();
  };
}

// ---- members --------------------------------------------------------------------------------

const ROLES: [Role, string][] = [["worker", "Worker"], ["manager", "Manager"], ["logistics", "Logistics"], ["viewer", "Viewer"], ["facility_manager", "Facility Manager"], ["technician", "Service Technician"], ["owner", "Owner"]];

/** "2 open task(s), 1 work order(s)": what the server released when somebody left a role, or null. */
function releasedText(r: Released): string | null {
  const parts = [
    r.unassigned_tasks ? `${r.unassigned_tasks} open task(s)` : "",
    r.unassigned_work_orders ? `${r.unassigned_work_orders} service work order(s)` : "",
    r.cleared_responsibilities ? `the responsibility for ${r.cleared_responsibilities} asset(s)` : "",
  ].filter(Boolean);
  return parts.length ? parts.join(", ") : null;
}

export async function renderMembers(root: HTMLElement, ctx: WorkspaceContext, project: Project, head: HTMLElement): Promise<() => void> {
  let stopped = false;
  const owner = project.role === "owner";
  const err = errorLine();
  const tableEl = el("table", undefined, "members");
  tableEl.dataset.testid = "member-table";
  const form = el("form", undefined, "inline-form");
  const username = el("input");
  username.placeholder = "Username";
  username.setAttribute("aria-label", "Username to add");
  username.required = true;
  const role = select<Role>(ROLES, "worker", "Role of the new member");
  const add = el("button", "Add member", "btn primary");
  add.type = "submit";
  form.append(username, role, add);
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    void busy(add, err, async () => {
      await api.addMember(project.id, username.value.trim(), role.value as Role);
      username.value = "";
      await ctx.ws.changed();
    });
  });
  const intro = owner
    ? el("p", "Add people who already have an account, by their exact username. Workers receive tasks; managers create and assign them; Logistics manages materials, stock and deliveries. Facility managers run service work on registered equipment; service technicians do the work assigned to them. Approving service work takes two people: a facility manager or owner other than the one who did or submitted it.", "muted")
    : el("p", "Only the project owner can change members.", "muted");
  root.replaceChildren(head, intro, ...(owner ? [form] : []), err, tableEl);

  async function load() {
    try {
      const members = await api.members(project.id);
      if (stopped) return;
      const tbody = el("tbody");
      const hr = el("tr");
      const service = members.some((m) => m.open_work_order_count !== undefined);
      for (const h of ["Member", "Role", "Open tasks", ...(service ? ["Open work orders"] : []), ""]) hr.append(el("th", h));
      for (const m of members) tbody.append(memberRow(m));
      const thead = el("thead");
      thead.append(hr);
      tableEl.replaceChildren(thead, tbody);
    } catch (e) {
      if (!stopped && !(await ctx.ws.onRefused(e))) err.textContent = message(e);
    }
  }

  function memberRow(m: Member): HTMLTableRowElement {
    const tr = el("tr");
    tr.dataset.username = m.username;
    const roleCell = el("td");
    const actions = el("td");
    if (owner) {
      const sel = select<Role>(ROLES, m.role, `Role of ${m.username}`);
      sel.addEventListener("change", async () => {
        err.textContent = "";
        try {
          const r = await api.changeRole(project.id, m.user_id, sel.value as Role);
          const released = releasedText(r);
          if (released) err.textContent = `${released} of ${m.username} are now unassigned.`;
          await ctx.ws.changed();
        } catch (e) {
          sel.value = m.role;
          err.textContent = message(e);
        }
      });
      roleCell.append(sel);
      actions.append(
        button("Remove…", () => {
          const confirmBox = el("span", undefined, "confirm-box");
          const work = releasedText({ unassigned_tasks: m.open_task_count, unassigned_work_orders: m.open_work_order_count });
          const warn = work ? ` Their ${work} will become unassigned.` : "";
          confirmBox.append(
            el("span", `Remove ${m.username}?${warn} `, "small"),
            button("Remove", async () => {
              err.textContent = "";
              try {
                await api.removeMember(project.id, m.user_id);
                await ctx.ws.changed();
              } catch (e) {
                err.textContent = message(e);
              }
            }, "btn small danger"),
            button("Cancel", () => void load(), "btn small"),
          );
          actions.replaceChildren(confirmBox);
        }, "btn small"),
      );
    } else roleCell.append(roleLabel(m.role));
    const orders = m.open_work_order_count === undefined ? [] : [el("td", String(m.open_work_order_count))];
    tr.append(el("td", m.username), roleCell, el("td", String(m.open_task_count)), ...orders, actions);
    return tr;
  }

  const unsubscribe = ctx.ws.subscribe((event) => {
    if (event === "refresh") void load();
  });
  await load();
  return () => {
    stopped = true;
    unsubscribe();
  };
}

export type { TaskStatus };

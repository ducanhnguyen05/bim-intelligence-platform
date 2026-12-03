/**
 * The Logistics workspace (owners and Logistics members): overview, requirement review and stock movements,
 * materials and inventory, deliveries and receipts, Excel import.
 *
 * Every figure comes from the server and every change is a server operation that checks the role, the row
 * version and the stock under locks; the page only offers what the server would accept and shows its answer.
 * Stock movements carry a request id created when the form opens, so a double click is recorded once.
 */
import { ApiError, type Page, type Project } from "../api/client";
import {
  type Delivery,
  type DeliveryLine,
  type ImportIssue,
  logistics,
  type Material,
  type MaterialImport,
  type Movement,
  type MovementBody,
  requestId,
  type Requirement,
  type TaskMaterials,
  type Txn,
  type TxnKind,
  UNITS,
  type Unit,
} from "../api/logistics";
import { formatDate } from "../tasks/model";
import { PRIORITY_LABEL, statusBadge } from "../tasks/taskViews";
import type { WorkspaceContext } from "../ui/workspacePages";
import { busy, button, el, errorLine, labelled, link, message, select } from "../ui/dom";
import { estimateLine, qty, READINESS_LABEL, READINESS_STATES, readinessBadge, requirementFigures, reviewChip, reviewCommentLine } from "./views";

type View = "overview" | "requirements" | "materials" | "deliveries" | "import";
const VIEWS: [View, string][] = [
  ["overview", "Overview"],
  ["requirements", "Requirements"],
  ["materials", "Materials and stock"],
  ["deliveries", "Deliveries"],
  ["import", "Excel import"],
];

interface Ctx extends WorkspaceContext {
  project: Project;
  base: string;
}

/** Renders the Logistics tab. `path` is what follows /logistics/ in the address. Returns a cleanup function. */
export async function renderLogistics(root: HTMLElement, ctx: WorkspaceContext, project: Project, head: HTMLElement, path: string[]): Promise<() => void> {
  const view = (VIEWS.some(([v]) => v === path[0]) ? path[0] : "overview") as View;
  const c: Ctx = { ...ctx, project, base: `#/projects/${project.id}/logistics` };
  const nav = el("nav", undefined, "subtabs");
  nav.setAttribute("aria-label", "Logistics");
  for (const [v, text] of VIEWS) {
    const a = link(text, v === "overview" ? c.base : `${c.base}/${v}`, v === view ? "active" : undefined);
    if (v === view) a.setAttribute("aria-current", "page");
    a.dataset.view = v;
    nav.append(a);
  }
  const body = el("div", undefined, "logistics");
  body.dataset.testid = `logistics-${view}`;
  root.replaceChildren(head, nav, body);
  root.classList.add("wide");
  let cleanup: () => void;
  if (view === "requirements") cleanup = await requirementsView(body, c, path[1] ?? null);
  else if (view === "materials") cleanup = path[1] ? await materialDetailView(body, c, path[1]) : await materialsView(body, c, path[1] ?? null);
  else if (view === "deliveries") cleanup = path[1] && path[1] !== "open" && path[1] !== "overdue" ? await deliveryDetailView(body, c, path[1]) : await deliveriesView(body, c, path[1] ?? null);
  else if (view === "import") cleanup = path[1] ? await importDetailView(body, c, path[1]) : await importView(body, c);
  else cleanup = await overviewView(body, c);
  return () => {
    cleanup();
    root.classList.remove("wide");
  };
}

/** Loads now, again on every workspace refresh (30 s poll, after changes); reports refusals to the workspace. */
async function live(ctx: Ctx, err: HTMLElement, load: () => Promise<void>): Promise<() => void> {
  let stopped = false;
  const run = async () => {
    if (stopped) return;
    try {
      await load();
      if (!stopped) err.textContent = "";
    } catch (e) {
      if (!stopped && !(await ctx.ws.onRefused(e))) err.textContent = message(e);
    }
  };
  const unsubscribe = ctx.ws.subscribe((event) => {
    if (event === "refresh") void run();
  });
  await run();
  return () => {
    stopped = true;
    unsubscribe();
  };
}

function table(headers: string[], rows: HTMLTableRowElement[], empty: string, testid?: string): HTMLTableElement {
  const t = el("table", undefined, "task-table");
  if (testid) t.dataset.testid = testid;
  const hr = el("tr");
  for (const h of headers) hr.append(el("th", h));
  const thead = el("thead");
  thead.append(hr);
  const tbody = el("tbody");
  if (!rows.length) {
    const tr = el("tr");
    const td = el("td", empty, "muted");
    td.colSpan = headers.length;
    tr.append(td);
    tbody.append(tr);
  }
  tbody.append(...rows);
  t.append(thead, tbody);
  return t;
}

function row(...cells: (string | HTMLElement)[]): HTMLTableRowElement {
  const tr = el("tr");
  for (const c of cells) {
    const td = el("td");
    td.append(c);
    tr.append(td);
  }
  return tr;
}

function pager(page: Page<unknown>, current: number, go: (p: number) => void): HTMLElement {
  const p = el("div", undefined, "pager");
  p.append(el("span", `${page.count} in total`, "muted small"));
  if (page.previous) p.append(button("← Previous", () => go(current - 1), "btn small"));
  if (page.next) p.append(button("Next →", () => go(current + 1), "btn small"));
  return p;
}

function card(label: string, value: number | string, hash: string | null, cls = "", testid?: string): HTMLElement {
  const c = el(hash ? "a" : "div", undefined, `summary-card ${cls}`);
  if (hash) (c as HTMLAnchorElement).href = hash;
  c.append(el("div", String(value), "value"), el("div", label, "label"));
  if (testid) c.dataset.testid = testid;
  return c;
}

/** A stock movement form: quantity (+ reason), posted once with the request id created when it opened. */
function movementForm(opts: {
  label: string;
  quantity: string;
  unit: string;
  reason: "required" | "optional" | "none";
  signed?: boolean;
  body: (quantity: string, reason: string) => MovementBody;
  project: string;
  done: (m: Movement) => Promise<void>;
  onCancel: () => void;
}): HTMLFormElement {
  const form = el("form", undefined, "inline-form movement");
  form.dataset.testid = "movement-form";
  const id = requestId();
  const q = el("input");
  q.value = opts.quantity;
  q.inputMode = "decimal";
  q.required = true;
  q.setAttribute("aria-label", "Quantity");
  q.className = "qty";
  const reason = el("input");
  reason.placeholder = opts.reason === "required" ? "Reason (required)" : "Reason (optional)";
  reason.setAttribute("aria-label", "Reason");
  reason.maxLength = 500;
  const ok = el("button", opts.label, "btn small primary");
  ok.type = "submit";
  const err = el("p", undefined, "form-error");
  form.append(q, el("span", opts.unit + (opts.signed ? " (+ adds, − removes)" : ""), "muted small"));
  if (opts.reason !== "none") form.append(reason);
  form.append(ok, button("Cancel", opts.onCancel, "btn small"), err);
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    void busy(ok, err, async () => {
      const m = await logistics.move(opts.project, opts.body(q.value.trim(), reason.value.trim()), id);
      await opts.done(m);
    });
  });
  setTimeout(() => q.focus());
  return form;
}

// ---- overview -----------------------------------------------------------------------------------------------

async function overviewView(body: HTMLElement, ctx: Ctx): Promise<() => void> {
  const err = errorLine();
  const cards = el("div", undefined, "summary-cards");
  cards.dataset.testid = "logistics-summary";
  const readiness = el("div", undefined, "summary-cards readiness-cards");
  body.append(
    err,
    el("h3", "Work to do"),
    cards,
    el("h3", "Open tasks with material requirements"),
    readiness,
    el("p", "Only stock reserved or issued for a task makes it ready. Estimates of when missing material becomes available are shown on each requirement; they are not reservations.", "muted small"),
  );
  return live(ctx, err, async () => {
    const s = await logistics.summary(ctx.project.id);
    const b = ctx.base;
    cards.replaceChildren(
      card("Requirements awaiting review", s.pending_reviews, `${b}/requirements/pending`, s.pending_reviews ? "alert" : "", "card-pending"),
      card("Changes requested (with the manager)", s.changes_requested, null),
      card("Materials short of approved demand", s.shortages, `${b}/materials/shortage`, s.shortages ? "alert" : "", "card-shortages"),
      card("Open delivery lines", s.incoming_lines, `${b}/deliveries/open`, "", "card-incoming"),
      card("Overdue delivery lines", s.overdue_lines, `${b}/deliveries/overdue`, s.overdue_lines ? "alert" : "", "card-overdue"),
      card("Reservations on completed tasks", s.reservations_on_completed_tasks, `${b}/requirements/completed`, s.reservations_on_completed_tasks ? "alert" : ""),
      card("Active materials", s.materials, `${b}/materials`),
    );
    readiness.replaceChildren(
      ...READINESS_STATES.filter((st) => st !== "not_defined" && st !== "not_required").map((st) =>
        card(READINESS_LABEL[st], s.tasks.by_state[st], `${b}/requirements/${st}`, `readiness ${st}`, `card-${st}`),
      ),
      card("Materials at risk", s.tasks.at_risk, `${b}/requirements/at-risk`, s.tasks.at_risk ? "alert" : "", "card-at-risk"),
    );
  });
}

// ---- requirements -------------------------------------------------------------------------------------------

const PRESETS: Record<string, { review?: string; readiness?: string; missing?: boolean; at_risk?: boolean; completed?: boolean }> = {
  pending: { review: "pending_review" },
  missing: { missing: true },
  "at-risk": { at_risk: true },
  completed: { completed: true },
  ...Object.fromEntries(READINESS_STATES.map((s) => [s, { readiness: s }])),
};

async function requirementsView(body: HTMLElement, ctx: Ctx, preset: string | null): Promise<() => void> {
  const p = PRESETS[preset ?? ""] ?? {};
  const err = errorLine();
  const bar = el("div", undefined, "filters");
  const review = select<string>(
    [["", "Any review state"], ["pending_review", "Awaiting review"], ["approved", "Approved"], ["changes_requested", "Changes requested"]],
    p.review ?? "",
    "Review",
  );
  const readiness = select<string>([["", "Any readiness"], ...READINESS_STATES.filter((s) => s !== "not_defined" && s !== "not_required").map((s): [string, string] => [s, READINESS_LABEL[s]])], p.readiness ?? "", "Readiness");
  const check = (text: string, on: boolean) => {
    const box = el("input");
    box.type = "checkbox";
    box.checked = on;
    const l = labelled(` ${text}`, box, "check");
    l.prepend(box);
    return [box, l] as const;
  };
  const [missing, missingL] = check("Missing material", !!p.missing);
  const [atRisk, atRiskL] = check("At risk", !!p.at_risk);
  const [completed, completedL] = check("Reservations on completed tasks", !!p.completed);
  bar.append(review, readiness, missingL, atRiskL, completedL);
  const list = el("div", undefined, "queue");
  list.dataset.testid = "requirement-queue";
  const pagerEl = el("div");
  body.append(
    el("p", "Requirements by task. Approve or ask for changes, then reserve available stock, issue reserved material at hand-out, release or take back what is not used.", "muted small"),
    bar,
    err,
    list,
    pagerEl,
  );
  let page = 1;
  for (const c of [review, readiness, missing, atRisk, completed]) c.addEventListener("change", () => ((page = 1), void reload()));
  const load = async () => {
    const res = await logistics.queue(ctx.project.id, {
      review: review.value || undefined,
      readiness: readiness.value || undefined,
      missing: missing.checked,
      at_risk: atRisk.checked,
      reserved_on_completed: completed.checked,
      page,
    });
    list.replaceChildren(...res.results.map((t) => queueTask(ctx, t)));
    if (!res.results.length) list.append(el("p", "No requirements match.", "muted"));
    pagerEl.replaceChildren(pager(res, page, (n) => ((page = n), void reload())));
  };
  const reload = () => load().catch(async (e) => !(await ctx.ws.onRefused(e)) && (err.textContent = message(e)));
  return live(ctx, err, load);
}

function queueTask(ctx: Ctx, m: TaskMaterials): HTMLElement {
  const t = m.task;
  const art = el("article", undefined, "task-card queue-task");
  art.dataset.taskId = t.id;
  const top = el("div", undefined, "task-top");
  top.append(statusBadge(t.status), el("strong", t.title), readinessBadge(m.readiness));
  const e = t.element;
  const where = `${e.name ?? "(unnamed)"} · ${e.ifc_class} · ${e.storey ?? "no storey"} · ${e.model.name}`;
  const meta = `${t.deadline ? `Due ${formatDate(t.deadline)}${t.overdue ? " (overdue)" : ""}` : "No deadline"} · ${PRIORITY_LABEL[t.priority]} priority · ${t.assignee ?? "Unassigned"}`;
  art.append(top, el("p", where, "small"), el("p", meta, t.overdue ? "small overdue" : "muted small"));
  if (e.status === "removed") art.append(el("p", "⚠ Element removed from the current model: no reservations or issues until the task is moved or cancelled.", "task-warning"));
  else if (e.needs_review) art.append(el("p", "⚠ Element identity needs review: no reservations or issues until a manager confirms it.", "task-warning"));
  const show = button("Show in 3D", () => ctx.focusElement(e.model.id, e.global_id), "btn small");
  show.disabled = e.status === "removed";
  const actions = el("div", undefined, "card-actions");
  actions.append(show);
  art.append(actions);
  const ul = el("ul", undefined, "req-list");
  const open = t.status !== "completed";
  const elementOk = e.status !== "removed" && !e.needs_review;
  for (const r of m.requirements) ul.append(queueRequirement(ctx, r, open && elementOk));
  art.append(ul);
  return art;
}

const num = (s: string | null | undefined) => (s ? Number(s) : 0);

function queueRequirement(ctx: Ctx, r: Requirement, canCommit: boolean): HTMLLIElement {
  const li = el("li", undefined, "req-item");
  li.dataset.code = r.material.code;
  li.dataset.requirementId = r.id;
  const top = el("div", undefined, "task-top");
  const title = el("div", undefined, "req-title");
  title.append(el("strong", r.material.code), ` ${r.material.name}`);
  top.append(title, reviewChip(r.status));
  li.append(top, requirementFigures(r));
  const unit = r.material.unit;
  if (r.available !== undefined && r.available !== null) {
    const p = el("p", `Available in stock now (not reserved for any task): ${qty(r.available, unit)}`, "small");
    p.dataset.testid = "available";
    li.append(p);
  }
  const est = estimateLine(r);
  if (est) li.append(est);
  const comment = reviewCommentLine(r);
  if (comment) li.append(comment);
  if (r.note) li.append(el("p", `Manager's note: ${r.note}`, "small muted"));
  const rv = r.row_version!;
  const actions = el("div", undefined, "card-actions");
  const err = el("p", undefined, "form-error");
  const slot = el("div");
  const reset = () => {
    slot.replaceChildren();
    actions.hidden = false;
  };
  const open = (form: HTMLElement) => {
    slot.replaceChildren(form);
    actions.hidden = true;
  };
  const after = async () => {
    reset();
    await ctx.ws.changed();
  };
  const move = (kind: TxnKind, label: string, quantity: string, reason: "required" | "optional" | "none") =>
    button(label, () =>
      open(
        movementForm({
          label,
          quantity,
          unit,
          reason,
          project: ctx.project.id,
          body: (q, why) => ({ kind, quantity: q, requirement_id: r.id, row_version: rv, reason: why }),
          done: after,
          onCancel: reset,
        }),
      ), "btn small");
  if (r.status === "pending_review") {
    const approve = button("Approve", () => busy(approve, err, async () => {
      await logistics.reviewRequirement(r.id, rv, "approve");
      await after();
    }), "btn small primary");
    approve.dataset.action = "approve";
    const changes = button("Request changes…", () => {
      const form = el("form", undefined, "inline-form");
      const text = el("input");
      text.placeholder = "What should the manager change? (shared with the task's manager and worker)";
      text.required = true;
      text.maxLength = 2000;
      text.setAttribute("aria-label", "Comment");
      const send = el("button", "Request changes", "btn small primary");
      send.type = "submit";
      form.append(text, send, button("Cancel", reset, "btn small"));
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        void busy(send, err, async () => {
          await logistics.reviewRequirement(r.id, rv, "request_changes", text.value);
          await after();
        });
      });
      open(form);
    }, "btn small");
    actions.append(approve, changes);
  }
  if (r.status === "approved" && canCommit && num(r.missing) > 0 && num(r.available) > 0) {
    const suggested = String(Math.min(num(r.missing), num(r.available)));
    const b = move("reserve", "Reserve", suggested, "optional");
    b.dataset.action = "reserve";
    actions.append(b);
  }
  if (num(r.reserved) > 0) {
    if (r.status === "approved" && canCommit) {
      const b = move("issue", "Issue", r.reserved, "optional");
      b.dataset.action = "issue";
      actions.append(b);
    }
    const b = move("release", "Release", r.reserved, "optional");
    b.dataset.action = "release";
    actions.append(b);
  }
  if (num(r.issued) > 0) {
    const b = move("return", "Return…", r.issued, "required");
    b.dataset.action = "return";
    actions.append(b);
  }
  if (r.status !== "approved" && num(r.reserved) > 0) li.append(el("p", "Reserved stock stays reserved, but it cannot be issued until the requirement is approved again.", "muted small"));
  if (actions.childElementCount) li.append(actions, slot, err);
  return li;
}

// ---- materials and stock ------------------------------------------------------------------------------------

async function materialsView(body: HTMLElement, ctx: Ctx, preset: string | null): Promise<() => void> {
  const err = errorLine();
  const bar = el("form", undefined, "filters");
  const q = el("input");
  q.placeholder = "Search code or name";
  q.setAttribute("aria-label", "Search materials");
  const shortage = el("input");
  shortage.type = "checkbox";
  shortage.checked = preset === "shortage";
  const shortageL = labelled(" Short of approved demand", shortage, "check");
  shortageL.prepend(shortage);
  const archived = el("input");
  archived.type = "checkbox";
  const archivedL = labelled(" Include archived", archived, "check");
  archivedL.prepend(archived);
  bar.append(q, shortageL, archivedL);
  const tableSlot = el("div", undefined, "table-wrap");
  const pagerEl = el("div");
  body.append(
    newMaterialForm(ctx),
    bar,
    el("p", "On hand is physically in stock; reserved is set aside for tasks; available = on hand − reserved. Incoming is ordered and not yet received: it never counts as stock.", "muted small"),
    err,
    tableSlot,
    pagerEl,
  );
  let page = 1;
  const reload = () => load().catch((e) => (err.textContent = message(e)));
  bar.addEventListener("submit", (e) => {
    e.preventDefault();
    page = 1;
    void reload();
  });
  for (const c of [shortage, archived]) c.addEventListener("change", () => ((page = 1), void reload()));
  let timer: number | undefined;
  q.addEventListener("input", () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => ((page = 1), void reload()), 250);
  });
  const load = async () => {
    const res = await logistics.materials(ctx.project.id, { q: q.value.trim() || undefined, shortage: shortage.checked, include_archived: archived.checked, page });
    const rows = res.results.map((m) => {
      const tr = row(
        link(m.code, `${ctx.base}/materials/${m.id}`),
        m.name + (m.archived ? " (archived)" : ""),
        m.unit,
        m.category || "—",
        m.on_hand,
        m.reserved,
        m.available,
        m.incoming === "0" ? "—" : `${m.incoming}${m.overdue_incoming !== "0" ? ` (${m.overdue_incoming} overdue)` : ""}`,
        m.next_expected ? formatDate(m.next_expected) : "—",
        m.open_demand,
        m.shortage === "0" ? "—" : el("strong", m.shortage, "overdue"),
      );
      tr.dataset.code = m.code;
      return tr;
    });
    tableSlot.replaceChildren(
      table(["Code", "Name", "Unit", "Category", "On hand", "Reserved", "Available", "Incoming", "Next expected", "Open demand", "Shortage"], rows, "No materials. Add one above or import the catalog from Excel.", "material-table"),
    );
    pagerEl.replaceChildren(pager(res, page, (n) => ((page = n), void reload())));
  };
  const stop = await live(ctx, err, load);
  return () => {
    window.clearTimeout(timer);
    stop();
  };
}

function materialInputs(m?: Material) {
  const input = (value = "", max = 200) => {
    const i = el("input");
    i.value = value;
    i.maxLength = max;
    return i;
  };
  return {
    name: input(m?.name, 200),
    category: input(m?.category, 100),
    description: input(m?.description ?? "", 2000),
    manufacturer: input(m?.manufacturer ?? "", 200),
    manufacturer_code: input(m?.manufacturer_code ?? "", 64),
  };
}

function newMaterialForm(ctx: Ctx): HTMLElement {
  const details = el("details", undefined, "new-task");
  details.dataset.testid = "new-material";
  details.append(el("summary", "New material"));
  const form = el("form", undefined, "task-form grid-form");
  const code = el("input");
  code.required = true;
  code.maxLength = 64;
  code.placeholder = "e.g. HINGE-01";
  const unit = select<Unit>(UNITS.map((u): [Unit, string] => [u, u]), "pcs");
  const f = materialInputs();
  f.name.required = true;
  const ok = el("button", "Create material", "btn primary");
  ok.type = "submit";
  const err = el("p", undefined, "form-error");
  form.append(
    labelled("Product code", code),
    labelled("Name", f.name),
    labelled("Unit (cannot change once used)", unit),
    labelled("Category", f.category),
    labelled("Description", f.description),
    labelled("Manufacturer", f.manufacturer),
    labelled("Manufacturer code", f.manufacturer_code),
    ok,
    err,
  );
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    void busy(ok, err, async () => {
      await logistics.createMaterial(ctx.project.id, {
        code: code.value,
        unit: unit.value as Unit,
        name: f.name.value,
        category: f.category.value,
        description: f.description.value,
        manufacturer: f.manufacturer.value,
        manufacturer_code: f.manufacturer_code.value,
      });
      form.reset();
      await ctx.ws.changed();
    });
  });
  details.append(form);
  return details;
}

async function materialDetailView(body: HTMLElement, ctx: Ctx, id: string): Promise<() => void> {
  const err = errorLine();
  const head = el("div");
  const figures = el("dl", undefined, "kv figures");
  figures.dataset.testid = "material-figures";
  const correction = el("div");
  const incoming = el("div");
  const edit = el("div");
  const ledger = el("div");
  const ledgerPager = el("div");
  body.append(link("← All materials", `${ctx.base}/materials`), head, err, figures, correction, incoming, edit, el("h3", "Ledger"), ledger, ledgerPager);
  let page = 1;
  let editing = false;
  const load = async () => {
    const [m, txns] = await Promise.all([logistics.material(id), logistics.transactions(ctx.project.id, { material: id, page })]);
    const title = el("h3", `${m.code} · ${m.name}${m.archived ? " (archived)" : ""}`);
    head.replaceChildren(title, el("p", `${m.category || "No category"} · counted in ${m.unit}${m.manufacturer ? ` · ${m.manufacturer} ${m.manufacturer_code ?? ""}` : ""}`, "muted small"));
    const kv = (k: string, v: string) => figures.append(el("dt", k), el("dd", v));
    figures.replaceChildren();
    kv("On hand", qty(m.on_hand, m.unit));
    kv("Reserved for tasks", qty(m.reserved, m.unit));
    kv("Available", qty(m.available, m.unit));
    kv("Issued so far", qty(m.issued ?? "0", m.unit));
    kv("Incoming (not stock)", `${qty(m.incoming, m.unit)}${m.overdue_incoming !== "0" ? ` · ${qty(m.overdue_incoming, m.unit)} overdue` : ""}`);
    kv("Next expected", m.next_expected ? formatDate(m.next_expected) : "—");
    kv("Open approved demand", qty(m.open_demand, m.unit));
    kv("Shortage", qty(m.shortage, m.unit));
    if (!correction.childElementCount) correction.append(correctionBox(ctx, m));
    incoming.replaceChildren(
      el("h3", "Incoming delivery lines"),
      table(
        ["Delivery", "Supplier", "Ordered", "Received", "Remaining", "Expected"],
        (m.incoming_lines ?? []).map((l) => row(link(l.delivery.reference, `${ctx.base}/deliveries/${l.delivery.id}`), l.delivery.supplier.name, l.ordered, l.received, l.remaining, `${formatDate(l.expected_date)}${l.overdue ? " · overdue" : ""}`)),
        "Nothing on order.",
      ),
    );
    if (!editing) edit.replaceChildren(materialEditForm(ctx, m, (on) => (editing = on)));
    ledger.replaceChildren(ledgerTable(txns.results));
    ledgerPager.replaceChildren(pager(txns, page, (n) => ((page = n), void load())));
  };
  return live(ctx, err, load);
}

const KIND_LABEL: Record<string, string> = {
  opening: "Opening stock",
  receipt: "Receipt",
  correction: "Correction",
  reserve: "Reserve",
  release: "Release",
  issue: "Issue",
  return: "Return",
};

export function ledgerTable(txns: Txn[]): HTMLTableElement {
  const signed = (v: string) => (v === "0" ? "" : v.startsWith("-") ? v : `+${v}`);
  return table(
    ["When", "Movement", "On hand", "Reserved", "Issued", "For", "Reason", "By"],
    txns.map((t) => {
      const tr = row(
        new Date(t.at).toLocaleString(),
        KIND_LABEL[t.kind] ?? t.kind,
        signed(t.on_hand_delta),
        signed(t.reserved_delta),
        signed(t.issued_delta),
        t.requirement ? `Task: ${t.requirement.task.title}` : t.delivery_line ? `Delivery ${t.delivery_line.delivery_reference}` : "—",
        t.reason || "—",
        t.actor,
      );
      tr.dataset.kind = t.kind;
      return tr;
    }),
    "No stock movements yet.",
    "ledger",
  );
}

function correctionBox(ctx: Ctx, m: Material): HTMLElement {
  const wrap = el("div", undefined, "card-actions");
  const start = button("Record a stock correction…", () => {
    wrap.replaceChildren(
      el("p", "For a stock count or a mistaken receipt. Enter the difference: positive adds stock, negative removes it. A reason is required. Reserved stock cannot be removed: release it first.", "muted small"),
      movementForm({
        label: "Record correction",
        quantity: "",
        unit: m.unit,
        reason: "required",
        signed: true,
        project: ctx.project.id,
        body: (q, why) => ({ kind: "correction", quantity: q, material_id: m.id, reason: why }),
        done: async () => {
          wrap.replaceChildren(start);
          await ctx.ws.changed();
        },
        onCancel: () => wrap.replaceChildren(start),
      }),
    );
  }, "btn small");
  wrap.append(start);
  return wrap;
}

function materialEditForm(ctx: Ctx, m: Material, editing: (on: boolean) => void): HTMLElement {
  const details = el("details", undefined, "new-task");
  details.append(el("summary", "Edit or archive"));
  details.addEventListener("toggle", () => editing(details.open));
  const form = el("form", undefined, "task-form grid-form");
  const f = materialInputs(m);
  const ok = el("button", "Save changes", "btn primary");
  ok.type = "submit";
  const err = el("p", undefined, "form-error");
  form.append(labelled("Name", f.name), labelled("Category", f.category), labelled("Description", f.description), labelled("Manufacturer", f.manufacturer), labelled("Manufacturer code", f.manufacturer_code), ok, err);
  const done = async () => {
    editing(false);
    details.open = false;
    await ctx.ws.changed();
  };
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    void busy(ok, err, async () => {
      const changed = Object.fromEntries(Object.entries(f).filter(([k, i]) => i.value !== ((m as unknown as Record<string, string>)[k] ?? "")).map(([k, i]) => [k, i.value]));
      if (Object.keys(changed).length) await logistics.updateMaterial(m.id, m.row_version!, changed);
      await done();
    });
  });
  const archive = button(m.archived ? "Restore material" : "Archive material", () => busy(archive, err, async () => {
    await logistics.updateMaterial(m.id, m.row_version!, { archived: !m.archived });
    await done();
  }), "btn small");
  details.append(form, el("p", "Archiving keeps the stock and lets existing requirements and deliveries finish; it blocks new requirements, delivery lines and import rows.", "muted small"), archive);
  return details;
}

// ---- deliveries ---------------------------------------------------------------------------------------------

const LINE_STATUS: Record<DeliveryLine["status"], string> = {
  open: "Expected",
  partially_received: "Partly received",
  received: "Received",
  closed: "Closed",
};

async function deliveriesView(body: HTMLElement, ctx: Ctx, preset: string | null): Promise<() => void> {
  const err = errorLine();
  const filter = select<string>([["", "All deliveries"], ["open", "Still expected"], ["overdue", "Overdue"]], preset ?? "", "Show");
  const bar = el("div", undefined, "filters");
  bar.append(filter);
  const list = el("div", undefined, "table-wrap");
  const pagerEl = el("div");
  body.append(newDeliveryForm(ctx), bar, err, list, pagerEl);
  let page = 1;
  filter.addEventListener("change", () => ((page = 1), void load().catch((e) => (err.textContent = message(e)))));
  const load = async () => {
    const res = await logistics.deliveries(ctx.project.id, { open: filter.value === "open", overdue: filter.value === "overdue", page });
    const rows = res.results.map((d) => {
      const next = d.lines.filter((l) => l.status === "open" || l.status === "partially_received").map((l) => l.expected_date).sort()[0];
      const lines = d.lines.map((l) => `${l.material.code} ${l.received}/${l.ordered}`).join(", ");
      const status = el("span", LINE_STATUS[d.status]);
      if (d.overdue) status.append(el("span", "overdue", "flag"));
      const tr = row(link(d.reference, `${ctx.base}/deliveries/${d.id}`), d.supplier.name, status, lines, next ? formatDate(next) : "—", d.value ? `${d.value} ${d.currency}` : "—");
      tr.dataset.reference = d.reference;
      return tr;
    });
    list.replaceChildren(table(["Reference", "Supplier", "Status", "Lines (received/ordered)", "Next expected", "Value"], rows, "No deliveries.", "delivery-table"));
    pagerEl.replaceChildren(pager(res, page, (n) => ((page = n), void load())));
  };
  return live(ctx, err, load);
}

function newDeliveryForm(ctx: Ctx): HTMLElement {
  const details = el("details", undefined, "new-task");
  details.dataset.testid = "new-delivery";
  details.append(el("summary", "New delivery"));
  const form = el("form", undefined, "task-form");
  const supplier = select<string>([["", "Choose a supplier…"]], "", "Supplier");
  const newSupplier = el("input");
  newSupplier.placeholder = "…or a new supplier's name";
  newSupplier.maxLength = 200;
  newSupplier.setAttribute("aria-label", "New supplier");
  const reference = el("input");
  reference.required = true;
  reference.maxLength = 64;
  const note = el("input");
  note.maxLength = 2000;
  const lines = el("div", undefined, "delivery-lines");
  const catalog = el("datalist");
  catalog.id = "delivery-catalog";
  let materials: Material[] = [];
  const lineRow = () => {
    const r = el("div", undefined, "inline-form line");
    const code = el("input");
    code.placeholder = "Product code";
    code.setAttribute("list", catalog.id);
    code.setAttribute("aria-label", "Product code");
    code.required = true;
    const q = el("input");
    q.placeholder = "Ordered";
    q.inputMode = "decimal";
    q.required = true;
    q.setAttribute("aria-label", "Ordered quantity");
    q.className = "qty";
    const date = el("input");
    date.type = "date";
    date.required = true;
    date.setAttribute("aria-label", "Expected date");
    const price = el("input");
    price.placeholder = "Unit price (optional)";
    price.inputMode = "decimal";
    price.setAttribute("aria-label", "Unit price");
    r.append(code, q, date, price, button("Remove", () => r.remove(), "btn small"));
    return r;
  };
  lines.append(lineRow());
  const ok = el("button", "Create delivery", "btn primary");
  ok.type = "submit";
  const err = el("p", undefined, "form-error");
  const supplierRow = el("div", undefined, "inline-form");
  supplierRow.append(supplier, newSupplier);
  form.append(labelled("Supplier", supplierRow), labelled("Delivery reference", reference), labelled("Note (internal)", note), el("div", "Lines", "small strong"), lines, catalog, button("Add line", () => lines.append(lineRow()), "btn small"), ok, err);
  details.append(form);
  details.addEventListener("toggle", async () => {
    if (!details.open) return;
    try {
      const [sup, mats] = await Promise.all([logistics.suppliers(ctx.project.id), logistics.materials(ctx.project.id, {})]);
      supplier.replaceChildren(...[["", "Choose a supplier…"], ...sup.map((s) => [s.id, s.name])].map(([v, t]) => Object.assign(el("option", t), { value: v })));
      materials = mats.results;
      catalog.replaceChildren(...materials.map((m) => Object.assign(el("option", m.name), { value: m.code })));
    } catch (e) {
      err.textContent = message(e);
    }
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    void busy(ok, err, async () => {
      const body = [];
      for (const r of lines.querySelectorAll<HTMLElement>(".line")) {
        const [code, q, date, price] = [...r.querySelectorAll("input")].map((i) => i.value.trim());
        // The list offers the first page of the catalog; any code is looked up on the server.
        const wanted = code.toUpperCase();
        const m = materials.find((x) => x.code === wanted) ?? (await logistics.materials(ctx.project.id, { q: wanted })).results.find((x) => x.code === wanted);
        if (!m) throw new Error(`${code}: not in the catalog. Create the material first.`);
        body.push({ material_id: m.id, ordered_quantity: q, expected_date: date, unit_price: price || null });
      }
      if (!body.length) throw new Error("Add at least one line.");
      let supplierId = supplier.value;
      if (!supplierId) {
        if (!newSupplier.value.trim()) throw new Error("Choose a supplier or enter a new one.");
        supplierId = (await logistics.createSupplier(ctx.project.id, newSupplier.value.trim())).id;
      }
      const d = await logistics.createDelivery(ctx.project.id, { supplier_id: supplierId, reference: reference.value.trim(), note: note.value, lines: body });
      ctx.navigate(`${ctx.base}/deliveries/${d.id}`);
    });
  });
  return details;
}

async function deliveryDetailView(body: HTMLElement, ctx: Ctx, id: string): Promise<() => void> {
  const err = errorLine();
  const head = el("div");
  const lines = el("div", undefined, "delivery-detail");
  lines.dataset.testid = "delivery-lines";
  body.append(link("← All deliveries", `${ctx.base}/deliveries`), head, err, lines);
  let busyLine: string | null = null; // a line with an open form is not redrawn by the refresh
  const load = async () => {
    const d: Delivery = await logistics.delivery(id);
    head.replaceChildren(
      el("h3", `Delivery ${d.reference}`),
      el("p", `${d.supplier.name} · ${LINE_STATUS[d.status]}${d.overdue ? " · overdue" : ""}${d.value ? ` · value ${d.value} ${d.currency} (ex VAT)` : ""}`, "small"),
      ...(d.note ? [el("p", `Note: ${d.note}`, "muted small")] : []),
      el("p", "Receive what physically arrived. Goods count as stock only once received; the rest stays incoming until it arrives or the line is closed.", "muted small"),
    );
    const existing = new Map([...lines.querySelectorAll<HTMLElement>("[data-line-id]")].map((n) => [n.dataset.lineId!, n]));
    lines.replaceChildren(...d.lines.map((l) => (l.id === busyLine && existing.get(l.id)) || deliveryLine(ctx, l, (on) => (busyLine = on ? l.id : null))));
  };
  return live(ctx, err, load);
}

function deliveryLine(ctx: Ctx, l: DeliveryLine, formOpen: (on: boolean) => void): HTMLElement {
  const box = el("article", undefined, "task-card line-card");
  box.dataset.lineId = l.id;
  box.dataset.code = l.material.code;
  const top = el("div", undefined, "task-top");
  top.append(el("strong", l.material.code), ` ${l.material.name}`, el("span", LINE_STATUS[l.status], `chip line-status ${l.status}`));
  if (l.overdue) top.append(el("span", "overdue", "flag"));
  const unit = l.material.unit;
  const figs = el("p", `Ordered ${qty(l.ordered, unit)} · received ${qty(l.received, unit)} · remaining ${qty(l.remaining, unit)} · expected ${formatDate(l.expected_date)}${l.unit_price ? ` · ${l.unit_price} ${l.currency}/${unit}` : ""}`, "small");
  figs.dataset.testid = "line-figures";
  box.append(top, figs);
  if (l.closed_at) box.append(el("p", `Closed: ${l.close_reason || "no reason given"}`, "muted small"));
  const actions = el("div", undefined, "card-actions");
  const slot = el("div");
  const err = el("p", undefined, "form-error");
  const reset = () => {
    slot.replaceChildren();
    actions.hidden = false;
    formOpen(false);
  };
  const open = (f: HTMLElement) => {
    slot.replaceChildren(f);
    actions.hidden = true;
    formOpen(true);
  };
  const after = async () => {
    reset();
    await ctx.ws.changed();
  };
  const remaining = Number(l.remaining) > 0 && !l.closed_at;
  if (remaining) {
    const receive = button("Receive…", () =>
      open(movementForm({
        label: "Record receipt",
        quantity: l.remaining,
        unit,
        reason: "optional",
        project: ctx.project.id,
        body: (q, why) => ({ kind: "receipt", quantity: q, delivery_line_id: l.id, row_version: l.row_version, reason: why }),
        done: after,
        onCancel: reset,
      })), "btn small primary");
    receive.dataset.action = "receive";
    const date = button("Change expected date…", () => {
      const f = el("form", undefined, "inline-form");
      const d = el("input");
      d.type = "date";
      d.value = l.expected_date;
      d.required = true;
      d.setAttribute("aria-label", "Expected date");
      const ok = el("button", "Save date", "btn small primary");
      ok.type = "submit";
      f.append(d, ok, button("Cancel", reset, "btn small"));
      f.addEventListener("submit", (e) => {
        e.preventDefault();
        void busy(ok, err, async () => {
          await logistics.updateLine(l.id, l.row_version, { expected_date: d.value });
          await after();
        });
      });
      open(f);
    }, "btn small");
    const close = button("Close remainder…", () => {
      const f = el("form", undefined, "inline-form");
      const why = el("input");
      why.placeholder = "Why will the rest not come?";
      why.maxLength = 500;
      why.setAttribute("aria-label", "Reason");
      const ok = el("button", "Close line", "btn small danger");
      ok.type = "submit";
      f.append(el("span", `${qty(l.remaining, unit)} will no longer count as incoming.`, "small"), why, ok, button("Cancel", reset, "btn small"));
      f.addEventListener("submit", (e) => {
        e.preventDefault();
        void busy(ok, err, async () => {
          await logistics.updateLine(l.id, l.row_version, { closed: true, close_reason: why.value });
          await after();
        });
      });
      open(f);
    }, "btn small");
    actions.append(receive, date, close);
  }
  if (Number(l.received) > 0) {
    const correct = button("Correct receipt…", () =>
      open(movementForm({
        label: "Take back",
        quantity: "",
        unit: `${unit} to take back from the received quantity`,
        reason: "required",
        project: ctx.project.id,
        body: (q, why) => ({ kind: "correction", quantity: q.startsWith("-") ? q : `-${q}`, delivery_line_id: l.id, row_version: l.row_version, reason: why }),
        done: after,
        onCancel: reset,
      })), "btn small");
    actions.append(correct);
  }
  box.append(actions, slot, err);
  return box;
}

// ---- Excel import -------------------------------------------------------------------------------------------

const IMPORT_STATUS: Record<MaterialImport["status"], string> = {
  preview: "Preview – not applied",
  rejected: "Rejected – has errors",
  applied: "Applied",
  expired: "Expired – not applied",
};

async function importView(body: HTMLElement, ctx: Ctx): Promise<() => void> {
  const err = errorLine();
  const template = el("a", "Download the template (.xlsx)", "btn");
  template.href = logistics.templateUrl(ctx.project.id);
  template.setAttribute("download", "logistics-import-template.xlsx");
  template.dataset.testid = "import-template";
  const file = el("input");
  file.type = "file";
  file.accept = ".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
  file.setAttribute("aria-label", "Workbook to import");
  file.dataset.testid = "import-file";
  const uploadErr = el("p", undefined, "form-error");
  uploadErr.dataset.testid = "import-error";
  file.addEventListener("change", async () => {
    const f = file.files?.[0];
    file.value = "";
    if (!f) return;
    uploadErr.textContent = "";
    if (f.size > 1024 * 1024) {
      uploadErr.textContent = "The workbook is larger than 1 MB.";
      return;
    }
    try {
      const imp = await logistics.uploadImport(ctx.project.id, new Uint8Array(await f.arrayBuffer()), f.name);
      ctx.navigate(`${ctx.base}/import/${imp.id}`);
    } catch (e) {
      if (!(await ctx.ws.onRefused(e))) uploadErr.textContent = message(e);
    }
  });
  const history = el("div", undefined, "table-wrap");
  const pagerEl = el("div");
  const steps = el("ol", undefined, "small");
  for (const s of [
    "Download the template and fill in any of its sheets: Materials (the catalog), OpeningStock (only for materials without stock history), Deliveries (planned incoming goods; receipts are always recorded in the app).",
    "Upload it. Nothing changes yet: you get a preview with every error located by sheet, row and column.",
    "Confirm the preview. It is applied completely or not at all, and only if the project data has not changed in a way that affects it.",
  ]) steps.append(el("li", s));
  const upload = el("div", undefined, "card-actions");
  upload.append(template, labelled("Upload a filled workbook (max 1 MB) ", file, "upload"));
  body.append(steps, upload, uploadErr, el("h3", "Import history"), err, history, pagerEl);
  let page = 1;
  const load = async () => {
    const res = await logistics.imports(ctx.project.id, page);
    history.replaceChildren(
      table(
        ["File", "Uploaded", "By", "Status", "Contents"],
        res.results.map((i) => row(link(i.file_name, `${ctx.base}/import/${i.id}`), new Date(i.created_at).toLocaleString(), i.created_by ?? "—", IMPORT_STATUS[i.status], summaryText(i))),
        "No imports yet.",
        "import-history",
      ),
    );
    pagerEl.replaceChildren(pager(res, page, (n) => ((page = n), void load())));
  };
  return live(ctx, err, load);
}

function summaryText(i: MaterialImport): string {
  const s = i.summary;
  const parts = [
    s.materials_new && `${s.materials_new} new material(s)`,
    s.materials_updated && `${s.materials_updated} updated`,
    s.opening_stock && `${s.opening_stock} opening stock row(s)`,
    s.deliveries && `${s.deliveries} deliveries (${s.delivery_lines} lines)`,
    s.errors && `${s.errors} error(s)`,
  ].filter(Boolean);
  return parts.join(" · ") || "Nothing to import";
}

function issueTable(issues: ImportIssue[], testid: string): HTMLTableElement {
  return table(["Sheet", "Row", "Column", "Problem"], issues.map((i) => row(i.sheet, i.row === null ? "—" : String(i.row), i.column ?? "—", i.message)), "None.", testid);
}

async function importDetailView(body: HTMLElement, ctx: Ctx, id: string): Promise<() => void> {
  const err = errorLine();
  const content = el("div");
  body.append(link("← Excel import", `${ctx.base}/import`), err, content);
  let shownStatus: string | null = null;
  const load = async () => {
    const imp = await logistics.importDetail(id);
    if (shownStatus === imp.status) return; // a preview's rows never change; only its status does
    shownStatus = imp.status;
    content.replaceChildren(...importPreview(imp, async () => {
      shownStatus = null;
      await ctx.ws.changed();
    }));
  };
  return live(ctx, err, load);
}

function importPreview(imp: MaterialImport, reload: () => Promise<void>): HTMLElement[] {
  const s = imp.summary;
  const out: HTMLElement[] = [];
  const status = el("p", undefined, `import-status ${imp.status}`);
  status.dataset.testid = "import-status";
  status.dataset.status = imp.status;
  status.append(el("strong", IMPORT_STATUS[imp.status]), ` · ${imp.file_name} · uploaded by ${imp.created_by ?? "—"} ${new Date(imp.created_at).toLocaleString()}`);
  if (imp.applied_at) status.append(` · applied by ${imp.applied_by ?? "—"} ${new Date(imp.applied_at).toLocaleString()}`);
  out.push(el("h3", "Import preview"), status);
  const cards = el("div", undefined, "summary-cards");
  cards.dataset.testid = "import-summary";
  cards.append(
    card("New materials", s.materials_new, null),
    card("Updated materials", s.materials_updated, null),
    card("Unchanged materials", s.materials_unchanged, null),
    card("Opening stock rows", s.opening_stock, null),
    card("Deliveries", s.deliveries, null),
    card("Delivery lines", s.delivery_lines, null),
    card("New suppliers", s.suppliers_new, null),
    card("Errors", s.errors, null, s.errors ? "alert" : "", "import-errors-count"),
  );
  out.push(cards);
  if (imp.errors?.length) {
    out.push(el("h4", `Errors (${s.errors}${s.errors > imp.errors.length ? `, first ${imp.errors.length} shown` : ""}) – fix them in the workbook and upload it again`), issueTable(imp.errors, "import-errors"));
  }
  if (imp.warnings?.length) out.push(el("h4", "Warnings"), issueTable(imp.warnings, "import-warnings"));

  const rows = imp.rows;
  if (rows) {
    if (rows.materials.length) {
      out.push(
        el("h4", "Master data: materials"),
        table(
          ["Row", "Code", "Name", "Unit", "Action"],
          rows.materials.map((m) => {
            const changes = m.changes ? Object.entries(m.changes).map(([f, [a, b]]) => `${f}: “${a}” → “${b}”`).join("; ") : "";
            return row(String(m.row), m.code, m.name, m.unit, m.action === "create" ? "Create" : m.action === "update" ? `Update – ${changes}` : "No change");
          }),
          "",
          "import-materials",
        ),
      );
    }
    if (rows.opening.length) {
      out.push(
        el("h4", "Opening stock (changes stock on hand)"),
        table(["Row", "Code", "Quantity"], rows.opening.map((o) => row(String(o.row), o.code, o.quantity)), "", "import-opening"),
      );
    }
    if (rows.deliveries.length) {
      out.push(
        el("h4", "Deliveries (planned incoming, not stock until received)"),
        table(
          ["Reference", "Supplier", "Lines"],
          rows.deliveries.map((d) =>
            row(d.reference, `${d.supplier}${d.new_supplier ? " (new)" : ""}`, d.lines.map((l) => `${l.code}: ${l.ordered}, expected ${l.expected_date ? formatDate(l.expected_date) : "—"}${l.unit_price ? `, ${l.unit_price} ${imp.currency ?? ""}` : ""}`).join("; ")),
          ),
          "",
          "import-deliveries",
        ),
      );
    }
  }
  if (imp.status === "preview") {
    const err = el("p", undefined, "form-error");
    err.dataset.testid = "confirm-error";
    const confirm = button("Confirm and apply", () =>
      busy(confirm, err, async () => {
        try {
          // Only the preview's id and digest are sent: the server applies the rows it stored, re-checked under locks.
          await logistics.confirmImport(imp.id, imp.digest);
        } catch (e) {
          if (e instanceof ApiError && e.code === "preview_outdated") {
            throw new Error(`${e.message} Nothing was applied. Upload the workbook again for a fresh preview.`);
          }
          throw e;
        }
        await reload();
      }), "btn primary");
    confirm.dataset.testid = "import-confirm";
    out.push(
      el("p", `Applying creates or updates the materials, records opening stock and adds the deliveries listed above, all in one transaction. It is checked again against the current project data first. Expires ${new Date(imp.expires_at).toLocaleString()}.`, "muted small"),
      confirm,
      err,
    );
  }
  return out;
}

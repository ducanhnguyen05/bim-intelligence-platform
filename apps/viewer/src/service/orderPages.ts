/** Work orders: the manager's list and review queue, the technician's "My work", and the page of one order. */
import type { Page } from "../api/client";
import { type DocItem, documents } from "../api/documents";
import { type AssetDetail, type AssetLocation, type HeldReason, type PastWork, requestId, type RequestKind, type ServicePeople, service, type WorkOrder, type WorkOrderDetail } from "../api/service";
import { t, tv } from "../i18n";
import { formatDate } from "../tasks/model";
import { button, el, labelled, link, select } from "../ui/dom";
import type { Ctx } from "./pages";
import { askThen, completionForm, draftForm, orderFields, textArea } from "./forms";
import { changedFields, isEditable, ORDER_KINDS, ORDER_STATUSES, orderNumber, planNumber, workSteps } from "./model";
import { orderDocumentSection } from "./documentPages";
import { type Live, livePage } from "./page";
import { assetBadge, conditionBadge, elementText, eventList, facts, fold, locationWarning, nowrap, orderBadge, orderLink, pager, pastWorkCard, prose, recordCard, row, section, table } from "./views";

const dueText = (o: Pick<WorkOrder, "due_date" | "overdue">) => {
  const s = el("span", undefined, o.overdue ? "overdue" : undefined);
  s.append(o.due_date ? nowrap(formatDate(o.due_date)) : t("svc.noDueDate"));
  if (o.overdue) s.append(` · ${t("svc.overdue")}`);
  return s;
};

let heldNoteSeq = 0;

/** Turns the "Show in 3D" control into a disabled one with a visible reason (CP3-D11). */
function holdShow3D(wrap: HTMLElement, b: HTMLButtonElement, reason: HeldReason | null | undefined) {
  b.disabled = true;
  const text = reason ? t(`svc.held.${reason}`) : t("svc.show3dUnknown");
  b.title = text;
  wrap.querySelector(".show3d-held")?.remove();
  const note = el("span", `${t("svc.show3dHeld")}`, "show3d-held muted small");
  note.id = `show3d-held-${++heldNoteSeq}`;
  note.title = text;
  note.dataset.testid = "show3d-held";
  b.setAttribute("aria-describedby", note.id);
  wrap.append(note);
}

/**
 * "Show in 3D" for an asset: focuses its element only while its location is confirmed. Any held reason (removed,
 * identity to review, came back after missing) or an unknown location disables it with a visible reason. The click
 * reads the asset again, so a page opened before the location became uncertain cannot focus it either.
 */
export function show3D(c: Ctx, a: { id: string; element?: { model: { id: string }; global_id: string }; location?: AssetLocation }): HTMLElement | null {
  const e = a.element;
  if (!e) return null;
  const wrap = el("span", undefined, "show3d");
  const b = button(t("svc.show3d"), async () => {
    let now: AssetDetail;
    try {
      now = await service.asset(a.id);
    } catch {
      return holdShow3D(wrap, b, null);
    }
    if (now.location.held || now.element?.global_id !== e.global_id || now.element?.model.id !== e.model.id) return holdShow3D(wrap, b, now.location.reason);
    await c.focusElement(e.model.id, e.global_id);
  }, "btn small");
  b.dataset.testid = "show3d";
  wrap.append(b);
  if (!a.location || a.location.held) holdShow3D(wrap, b, a.location?.reason);
  return wrap;
}

// --- managers: the list -------------------------------------------------------------------------------------------

const PRESETS: Record<string, { status?: string; assignee?: string; overdue?: boolean }> = {
  review: { status: "awaiting_review" },
  overdue: { overdue: true },
  unassigned: { status: "open", assignee: "none" },
};

export async function ordersPage(root: HTMLElement, c: Ctx, preset: string | null): Promise<() => void> {
  const start = PRESETS[preset ?? ""] ?? {};
  let page = 1;
  const status = select<string>(
    [["active", t("svc.filter.active")], ["", t("svc.filter.anyStatus")], ...ORDER_STATUSES.map((s): [string, string] => [s, t(`svc.order.${s}`)])],
    start.status ?? "active",
    t("svc.f.status"),
  );
  const kind = select<string>([["", t("svc.filter.anyKind")], ...ORDER_KINDS.map((k): [string, string] => [k, t(`svc.kind.${k}`)])], "", t("svc.f.kind"));
  const people = await service.people(c.project.id).catch(() => ({ technicians: [], responsible: [] }) as ServicePeople);
  const assignee = select<string>(
    [["", t("svc.filter.anyone")], ["none", t("svc.unassigned")], ...people.technicians.map((p): [string, string] => [String(p.id), p.username])],
    start.assignee ?? "",
    t("svc.f.assignee"),
  );
  const overdue = el("input");
  overdue.type = "checkbox";
  overdue.checked = start.overdue ?? false;
  const overdueLabel = labelled(` ${t("svc.filter.overdue")}`, overdue, "check");
  overdueLabel.prepend(overdue);
  const q = el("input");
  q.type = "search";
  q.placeholder = t("svc.filter.search");
  q.setAttribute("aria-label", t("svc.filter.search"));
  const bar = el("div", undefined, "filters");
  bar.dataset.testid = "order-filters";
  bar.append(status, kind, assignee, overdueLabel, q);
  const body = el("div");
  root.replaceChildren(bar, body);
  let live: Live | null = null;
  const apply = () => {
    page = 1;
    void live?.reload();
  };
  for (const f of [status, kind, assignee, overdue, q]) f.addEventListener("change", apply);

  return livePage(
    c.ws,
    body,
    () =>
      service.orders(c.project.id, {
        status: status.value === "active" ? undefined : status.value,
        active: status.value === "active" ? "1" : undefined,
        kind: kind.value,
        assignee: assignee.value,
        overdue: overdue.checked ? "1" : undefined,
        q: q.value.trim(),
        page: String(page),
      }),
    (list: Page<WorkOrder>, l) => {
      live = l;
      const rows = list.results.map((o) => {
        const tr = row(orderLink(c.base, o), `${o.asset.code} · ${o.asset.name}`, tv("svc.kind.", o.kind), orderBadge(o), nowrap(o.assignee?.username ?? t("svc.unassigned")), tv("svc.priority.", o.priority), dueText(o));
        tr.dataset.orderId = o.id;
        if (o.asset.location?.held) tr.children[1].append(el("span", `⚠ ${t("svc.held.short")}`, "flag"));
        return tr;
      });
      const filtered = preset !== null || status.value !== "active" || !!(kind.value || assignee.value || overdue.checked || q.value.trim());
      return [
        table(
          [t("svc.f.order"), t("svc.f.asset"), t("svc.f.kind"), t("svc.f.status"), t("svc.f.assignee"), t("svc.f.priority"), t("svc.f.due")],
          rows,
          filtered ? t("svc.empty.filtered") : t("svc.empty.orders"),
          "order-table",
        ),
        pager(list, page, (p) => {
          page = p;
          void l.reload();
        }),
      ];
    },
  );
}

// --- technicians: the list ----------------------------------------------------------------------------------------

export async function myWorkPage(root: HTMLElement, c: Ctx): Promise<() => void> {
  return livePage(
    c.ws,
    root,
    async () => {
      const [active, done] = await Promise.all([
        service.orders(c.project.id, { active: "1", page_size: "200" }),
        service.orders(c.project.id, { status: "completed", page_size: "20" }),
      ]);
      return { active: active.results, done: done.results, doneCount: done.count };
    },
    ({ active, done, doneCount }) => {
      const cards = el("div", undefined, "task-cards");
      cards.dataset.testid = "my-orders";
      for (const o of active) {
        const card = el("article", undefined, "task-card");
        card.dataset.orderId = o.id;
        const top = el("div", undefined, "task-top");
        top.append(orderBadge(o), orderLink(c.base, o));
        const when = el("p", undefined, "small");
        when.append(dueText(o), ` · ${tv("svc.priority.", o.priority)} · ${tv("svc.kind.", o.kind)}`);
        card.append(top, el("p", `${o.asset.code} · ${o.asset.name}`, "small strong"), el("p", elementText(o.asset.element), "small"), when);
        const held = locationWarning(o.asset.location);
        if (held) card.append(held);
        const actions = el("div", undefined, "card-actions");
        const open = link(t("svc.openOrder"), `${c.base}/orders/${o.id}`, "btn small");
        const show = show3D(c, o.asset);
        actions.append(open, ...(show ? [show] : []));
        card.append(actions);
        cards.append(card);
      }
      if (!active.length) {
        const empty = el("p", t("svc.empty.myWork"), "muted");
        empty.dataset.testid = "empty";
        cards.append(empty);
      }
      const rows = done.map((o) => row(orderLink(c.base, o), `${o.asset.code} · ${o.asset.name}`, o.completed_at ? formatDate(o.completed_at) : "—"));
      const finished = section(t("svc.myCompleted"), "my-completed", table([t("svc.f.order"), t("svc.f.asset"), t("svc.f.completed")], rows, t("svc.empty.myCompleted"), "completed-table"));
      if (doneCount > done.length) finished.append(el("p", t("svc.showing", { n: done.length, total: doneCount }), "muted small"));
      return [cards, finished];
    },
  );
}

// --- one order ----------------------------------------------------------------------------------------------------

/** Start, block, resume and submit: for the assigned technician, or for a manager acting for them (`behalf`). */
function workControls(o: WorkOrderDetail, live: Live, pageErr: HTMLElement, behalf?: number): HTMLElement[] {
  const steps = workSteps(o);
  const out: HTMLElement[] = [];
  const buttons = el("div", undefined, "card-actions");
  const move = (to: "in_progress" | "blocked") => (b: HTMLButtonElement, err: HTMLElement, comment = "") =>
    live.act(b, err, () => service.setOrderStatus(o.id, o.row_version, to, comment, behalf));
  if (steps.includes("start")) {
    const b = button(t("svc.start"), () => move("in_progress")(b, pageErr), "btn primary");
    b.dataset.testid = "start-work";
    buttons.append(b);
  }
  if (steps.includes("resume")) {
    const b = button(t("svc.resume"), () => move("in_progress")(b, pageErr), "btn primary");
    b.dataset.testid = "resume-work";
    buttons.append(b);
  }
  if (steps.includes("block")) buttons.append(askThen(t("svc.block"), t("svc.block.ask"), { testid: "block-work", required: true }, move("blocked")));
  if (buttons.children.length) out.push(buttons, pageErr);
  if (steps.includes("submit")) out.push(fold(t("svc.complete"), "complete-work", completionForm(o, (b, err, body) => live.act(b, err, () => service.submitOrder(o.id, o.row_version, body, behalf)))));
  return out;
}

function reportForm(c: Ctx, o: WorkOrderDetail, live: Live): HTMLElement {
  const kind = select<RequestKind>([["defect", t("svc.requestKind.defect")], ["clarification", t("svc.requestKind.clarification")]]);
  const priority = select<"low" | "normal" | "high">([["normal", t("svc.priority.normal")], ["high", t("svc.priority.high")], ["low", t("svc.priority.low")]]);
  const text = textArea("", { required: true, rows: 3, placeholder: t("svc.report.hint") });
  const id = requestId(); // one per form: a double click or a retry is recorded once
  const grid = el("div", undefined, "svc-grid");
  grid.append(labelled(t("svc.f.kind"), kind), labelled(t("svc.f.priority"), priority));
  const form = draftForm("report-form", t("svc.report.send"), [grid, labelled(t("svc.f.description"), text), el("p", t("svc.report.note"), "muted small")], (b, err) =>
    live.act(b, err, () =>
      service.report(c.project.id, id, { work_order_id: o.id, kind: kind.value as RequestKind, description: text.value.trim(), priority: priority.value as "low" | "normal" | "high" }),
    ),
  );
  return fold(t("svc.report"), "report", form);
}

function reviewPanel(o: WorkOrderDetail, live: Live): HTMLElement {
  const s = section(t("svc.reviewTitle"), "review-panel");
  const pending = o.records.find((r) => r.review === "pending");
  if (!pending) return s;
  if (!o.can_review) {
    const p = el("p", t("svc.anotherReviewer"), "task-warning");
    p.dataset.testid = "another-reviewer";
    s.append(p);
    return s;
  }
  const decide = (decision: "approve" | "reject") => (b: HTMLButtonElement, err: HTMLElement, note: string) => live.act(b, err, () => service.reviewOrder(o.id, o.row_version, decision, note));
  const buttons = el("div", undefined, "card-actions");
  buttons.append(
    askThen(t("svc.approve"), t("svc.approve.ask"), { testid: "approve", required: false, cls: "btn primary" }, decide("approve")),
    askThen(t("svc.reject"), t("svc.reject.ask"), { testid: "reject", required: true }, decide("reject")),
  );
  s.append(el("p", t("svc.review.intro", { n: pending.sequence, date: formatDate(pending.performed_on) }), "small"), buttons);
  return s;
}

interface OrderData {
  order: WorkOrderDetail;
  asset: AssetDetail | null;
  people: ServicePeople | null;
  /** Documents linked to the order, its asset, the asset's type or the building, as the caller may see them. */
  docs: DocItem[] | null;
}

/** The order's documents. A list that cannot be loaded leaves the section out rather than the whole order. */
const orderDocs = (id: string) =>
  documents
    .forOrder(id)
    .then((r) => r.documents)
    .catch(() => null);

export async function orderPage(root: HTMLElement, c: Ctx, id: string): Promise<() => void> {
  return livePage(
    c.ws,
    root,
    async (): Promise<OrderData> => {
      const order = await service.order(id);
      if (c.manager) {
        const [people, docs] = await Promise.all([service.people(c.project.id), orderDocs(id)]);
        return { order, asset: null, people, docs };
      }
      // A technician sees the asset and its earlier work while the order is active, and not afterwards.
      const [asset, docs] = await Promise.all([order.asset.element ? service.asset(order.asset.id).catch(() => null) : null, orderDocs(id)]);
      return { order, asset, people: null, docs };
    },
    (d, live) => (c.manager ? managerOrder(c, d.order, d.people!, d.docs, live) : technicianOrder(c, d.order, d.asset, d.docs, live)),
  );
}

function orderHead(c: Ctx, o: WorkOrderDetail): HTMLElement[] {
  const head = el("div", undefined, "svc-head");
  head.dataset.testid = "order-head";
  head.append(el("h3", `${orderNumber(o.number)} · ${o.title}`), orderBadge(o));
  const assetText = `${o.asset.code} · ${o.asset.name}`;
  const held = locationWarning(o.asset.location);
  const info = facts([
    [t("svc.f.asset"), c.manager ? link(assetText, `${c.base}/assets/${o.asset.id}`) : assetText],
    [t("svc.f.element"), o.asset.element ? elementText(o.asset.element) : null],
    [t("svc.f.kind"), tv("svc.kind.", o.kind)],
    [t("svc.f.priority"), tv("svc.priority.", o.priority)],
    [t("svc.f.due"), dueText(o)],
    [t("svc.f.occurrence"), o.occurrence_date ? formatDate(o.occurrence_date) : null],
    [t("svc.f.plan"), c.manager && o.plan ? link(`${planNumber(o.plan.number)} · ${o.plan.title}`, `${c.base}/plans/${o.plan.id}`, "nowrap-id") : null],
    [t("svc.f.assignee"), c.manager ? (o.assignee?.username ?? t("svc.unassigned")) : null],
    [t("svc.f.review"), o.review_required ? t("svc.review.byAnother") : t("svc.review.not_required")],
    [t("svc.f.createdBy"), o.created_by],
    [t("svc.f.request"), o.request ? link(`${o.request.requester}: ${o.request.description}`, `${c.base}/requests/${o.request.id}`) : null],
    [t("svc.f.completed"), o.completed_at ? formatDate(o.completed_at) : null],
  ]);
  const show = show3D(c, o.asset);
  return [link(t(c.manager ? "svc.back.orders" : "svc.back.myWork"), c.manager ? `${c.base}/orders` : c.base, "small"), head, ...(held ? [held] : []), info, ...(show ? [show] : [])];
}

/** The latest submission first; earlier ones (rejected) stay readable below it. */
function submissions(c: Ctx, o: WorkOrderDetail): HTMLElement | null {
  if (!o.records.length) return null;
  return section(t("svc.submissions"), "submissions", ...[...o.records].reverse().map((r) => recordCard(r, { href: `${c.base}/history/${r.id}` })));
}

function instructions(o: WorkOrderDetail): HTMLElement | null {
  if (!o.instructions && !o.checklist.length) return null;
  const s = section(t(o.instructions ? "svc.f.instructions" : "svc.f.checklist"), "instructions", o.instructions ? prose(o.instructions) : null);
  if (o.checklist.length) {
    const ul = el("ul", undefined, "small");
    for (const i of o.checklist) ul.append(el("li", i.mandatory ? i.text : `${i.text} (${t("svc.optional")})`));
    if (o.instructions) s.append(el("h4", t("svc.f.checklist")));
    s.append(ul);
  }
  return s;
}

function managerOrder(c: Ctx, o: WorkOrderDetail, people: ServicePeople, docs: DocItem[] | null, live: Live): HTMLElement[] {
  const out = orderHead(c, o);
  if (o.status === "awaiting_review") out.push(reviewPanel(o, live));
  const plan = instructions(o);
  if (plan) out.push(plan);
  if (docs) out.push(orderDocumentSection(c, docs));
  const done = submissions(c, o);
  if (done) out.push(done);
  if (isEditable(o.status)) {
    const f = orderFields(people, o, { kind: o.kind });
    const before = { title: o.title, instructions: o.instructions, checklist: o.checklist.map(({ text, mandatory }) => ({ text, mandatory })), priority: o.priority, due_date: o.due_date, assignee_id: o.assignee?.id ?? null, review_required: o.review_required };
    const started = o.status !== "open";
    const edit = draftForm("order-edit", t("svc.save"), [...f.nodes, ...(started ? [el("p", t("svc.reassign.note"), "muted small")] : [])], (b, err) => {
      const changed = changedFields(before, f.value());
      if (!Object.keys(changed).length) {
        err.textContent = t("svc.nothingChanged");
        return;
      }
      return live.act(b, err, () => service.updateOrder(o.id, o.row_version, changed));
    });
    const fold1 = fold(t(o.assignee ? "svc.editOrder" : "svc.assignOrder"), "edit-order", edit);
    fold1.open = !o.assignee;
    out.push(fold1);
    if (o.assignee) {
      const err = el("p", undefined, "form-error");
      const others = people.responsible.length > 1;
      out.push(
        fold(
          t("svc.actFor", { name: o.assignee.username }),
          "act-for",
          el("p", t("svc.actFor.note", { name: o.assignee.username }), "task-warning"),
          others ? null : el("p", t("svc.noOtherReviewer"), "task-warning"),
          ...workControls(o, live, err, o.assignee.id),
        ),
      );
    }
    out.push(askThen(t("svc.cancelOrder"), t("svc.cancelOrder.ask"), { testid: "cancel-order", required: true, cls: "btn danger" }, (b, err, reason) => live.act(b, err, () => service.setOrderStatus(o.id, o.row_version, "cancelled", reason))));
  }
  out.push(section(t("svc.history"), "order-history", eventList(o.events)));
  return out;
}

function technicianOrder(c: Ctx, o: WorkOrderDetail, asset: AssetDetail | null, docs: DocItem[] | null, live: Live): HTMLElement[] {
  const out = orderHead(c, o);
  const last = o.records.at(-1);
  if (last?.review === "rejected" && o.status !== "completed") {
    const p = el("p", t("svc.wasRejected", { note: last.review_note }), "task-warning");
    p.dataset.testid = "rejected-note";
    out.push(p);
  }
  if (o.status === "awaiting_review") {
    const p = el("p", t("svc.waitingReview"), "muted");
    p.dataset.testid = "waiting-review";
    out.push(p);
  }
  const plan = instructions(o);
  if (plan) out.push(plan);
  // Published documents for unfinished work only (the server sends none once the work is done).
  if (docs?.length) out.push(orderDocumentSection(c, docs));
  const err = el("p", undefined, "form-error");
  err.setAttribute("role", "alert");
  out.push(...workControls(o, live, err));
  if (asset) out.push(reportForm(c, o, live));
  const done = submissions(c, o);
  if (done) out.push(done);
  if (asset) {
    out.push(
      section(
        t("svc.aboutAsset"),
        "asset-details",
        facts([
          [t("svc.f.status"), assetBadge(asset.status)],
          [t("svc.f.condition"), conditionBadge(asset.condition)],
          [t("svc.f.responsible"), asset.responsible?.username],
          [t("svc.f.manufacturer"), asset.manufacturer],
          [t("svc.f.modelNumber"), asset.model_number],
          [t("svc.f.serialNumber"), asset.serial_number],
          [t("svc.f.installedOn"), asset.installed_on && formatDate(asset.installed_on)],
          [t("svc.f.warrantyUntil"), asset.warranty_until && formatDate(asset.warranty_until)],
          [t("svc.f.notes"), asset.notes && prose(asset.notes)],
        ]),
      ),
      section(t("svc.earlierWork"), "earlier-work", ...(asset.history.length ? (asset.history as PastWork[]).map(pastWorkCard) : [el("p", t("svc.empty.earlierWork"), "muted")])),
    );
  }
  out.push(section(t("svc.history"), "order-history", eventList(o.events)));
  return out;
}

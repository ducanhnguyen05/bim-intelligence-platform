/**
 * Recurring maintenance (v0.6.0 CP2), for owners and facility managers: the due list, the plans, the page of one
 * plan, the new-plan form on an asset and the location confirmation. Technicians never get here: the server answers
 * 403 to every plan route, and their orders only carry the date they were created for.
 *
 * Dates come from the server. The forms ask it for a preview (the same arithmetic the scheduler uses) before a plan
 * is created or its dates change; nothing here computes a schedule.
 */
import { api, type Page, type Priority } from "../api/client";
import {
  type AssetDetail,
  DUE_FLAGS,
  type DueFlag,
  type DueList,
  type DueRow,
  type NewPlan,
  type Plan,
  type PlanBasis,
  type PlanDetail,
  type PlanKind,
  type PlanPreview,
  type PlanState,
  type PlanUnit,
  type ServicePeople,
  service,
} from "../api/service";
import { t, tv } from "../i18n";
import { formatDate } from "../tasks/model";
import { el, labelled, link, message, select } from "../ui/dom";
import { askThen, checkbox, checklistEditor, draftForm, textArea, textInput } from "./forms";
import { firstFlag, intervalKey, planNumber, reviewIsOptional, today } from "./model";
import { show3D } from "./orderPages";
import { type Live, livePage } from "./page";
import type { Ctx } from "./pages";
import { eventList, facts, fold, orderBadge, orderLink, pager, prose, row, section, table } from "./views";

// --- small pieces -------------------------------------------------------------------------------------------------

export const intervalText = (unit: PlanUnit, count: number) => {
  const k = intervalKey(unit, count);
  return t(k.key, { n: k.count });
};

export function scheduleText(p: Pick<Plan, "basis" | "interval" | "lead_days">): string {
  return `${t(`svc.basis.${p.basis}`)} · ${intervalText(p.interval.unit, p.interval.count)} · ${t("svc.plan.leadShort", { n: p.lead_days })}`;
}

function badge(text: string, cls: string, testid: string, value: string): HTMLElement {
  const b = el("span", text, `svc-badge ${cls}`);
  b.dataset.testid = testid;
  b.dataset.value = value;
  return b;
}
export const planStateBadge = (s: PlanState) => badge(tv("svc.planState.", s), `plan-${s}`, "plan-state", s);
export const flagBadge = (f: DueFlag) => badge(tv("svc.flag.", f), `flag-${f}`, "due-flag", f);

function flags(list: DueFlag[]): HTMLElement {
  const span = el("span", undefined, "svc-flags");
  for (const f of list) span.append(flagBadge(f));
  return span;
}

export const planLink = (base: string, p: { id: string; number: number; title?: string }) =>
  link(p.title ? `${planNumber(p.number)} · ${p.title}` : planNumber(p.number), `${base}/plans/${p.id}`, "nowrap-id");

const dueCell = (iso: string | null, overdue: boolean) => {
  const s = el("span", iso ? formatDate(iso) : "—", overdue ? "overdue nowrap" : "nowrap");
  return s;
};

const assetCell = (base: string, a: { id: string; code: string; name: string }) => link(`${a.code} · ${a.name}`, `${base}/assets/${a.id}`);

/** "Show in 3D" for a due-list row or a plan: disabled while the location is held (see show3D). */
function show3DFor(c: Ctx, a: DueRow["asset"]): HTMLElement | null {
  return show3D(c, { id: a.id, element: { model: { id: a.model }, global_id: a.global_id }, location: a.location });
}

// --- the due list -------------------------------------------------------------------------------------------------

export async function duePage(root: HTMLElement, c: Ctx, flag: string | null): Promise<() => void> {
  const wanted = DUE_FLAGS.includes(flag as DueFlag) ? (flag as DueFlag) : null;
  return livePage(c.ws, root, () => service.due(c.project.id, wanted ?? undefined), (d) => dueView(c, d, wanted));
}

function dueView(c: Ctx, d: DueList, wanted: DueFlag | null): HTMLElement[] {
  const chips = el("nav", undefined, "svc-chips");
  chips.dataset.testid = "due-chips";
  chips.setAttribute("aria-label", t("svc.due.groups"));
  const chip = (text: string, hash: string, active: boolean, value: string) => {
    const a = link(text, hash, active ? "chip active" : "chip");
    a.dataset.flag = value;
    if (active) a.setAttribute("aria-current", "true");
    chips.append(a);
  };
  chip(t("svc.due.all"), `${c.base}/due`, !wanted, "all");
  for (const f of DUE_FLAGS) chip(`${tv("svc.flag.", f)} ${d.counts[f]}`, `${c.base}/due/${f}`, wanted === f, f);
  const rows = d.results.map((r) => {
    const tr = row(
      dueCell(r.due, r.flags.includes("overdue")),
      assetCell(c.base, r.asset),
      r.plan ? planLink(c.base, r.plan) : r.order ? orderLink(c.base, { id: r.order.id, number: r.order.number, title: r.order.title }) : "—",
      flags(r.flags),
      orderCell(c, r),
      show3DFor(c, r.asset),
    );
    tr.dataset.flag = firstFlag(r.flags) ?? "";
    tr.dataset.type = r.type;
    return tr;
  });
  const intro = el("p", t("svc.due.intro", { n: d.soon_days }), "muted small");
  return [chips, intro, table([t("svc.f.due"), t("svc.f.asset"), t("svc.due.work"), t("svc.due.state"), t("svc.due.order"), ""], rows, t("svc.empty.due"), "due-table")];
}

function orderCell(c: Ctx, r: DueRow): HTMLElement | string {
  const orders = r.plan ? r.plan.orders : r.order ? [r.order] : [];
  if (!orders.length) return r.plan?.state === "paused" ? t("svc.planState.paused") : t("svc.due.noOrderYet");
  const wrap = el("div", undefined, "svc-stack");
  for (const o of orders) {
    const line = el("div");
    line.append(orderLink(c.base, o), " ", orderBadge(o), ` ${o.assignee?.username ?? t("svc.unassigned")}`);
    wrap.append(line);
  }
  return wrap;
}

// --- the plans ----------------------------------------------------------------------------------------------------

export async function plansPage(root: HTMLElement, c: Ctx): Promise<() => void> {
  let page = 1;
  const state = select<string>([["enabled,paused", t("svc.plans.current")], ["enabled", t("svc.planState.enabled")], ["paused", t("svc.planState.paused")], ["retired", t("svc.planState.retired")], ["", t("svc.plans.all")]], "enabled,paused", t("svc.f.state"));
  const q = textInput("", { placeholder: t("svc.plans.search") });
  q.setAttribute("aria-label", t("svc.plans.search"));
  const bar = el("div", undefined, "svc-filters");
  bar.append(state, q);
  const body = el("div");
  root.replaceChildren(bar, body);
  let live: Live | null = null;
  const stop = await livePage(c.ws, body, () => service.plans(c.project.id, { state: state.value || undefined, q: q.value.trim() || undefined, page: String(page) }), (p, l) => {
    live = l;
    return plansView(c, p, page, (n) => {
      page = n;
      void live?.reload();
    });
  });
  state.addEventListener("change", () => {
    page = 1;
    void live?.reload();
  });
  let timer: number | undefined;
  q.addEventListener("input", () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => {
      page = 1;
      void live?.reload();
    }, 300);
  });
  return () => {
    window.clearTimeout(timer);
    stop();
  };
}

function plansView(c: Ctx, p: Page<Plan>, current: number, go: (n: number) => void): HTMLElement[] {
  const rows = p.results.map((x) => {
    const tr = row(planLink(c.base, x), assetCell(c.base, x.asset), scheduleText(x), dueCell(x.due, x.flags.includes("overdue")), x.default_assignee?.username ?? t("svc.unassigned"), planStateBadge(x.state), flags(x.flags));
    tr.dataset.planId = x.id;
    return tr;
  });
  return [
    el("p", t("svc.plans.intro"), "muted small"),
    table([t("svc.f.plan"), t("svc.f.asset"), t("svc.f.schedule"), t("svc.f.nextDue"), t("svc.f.defaultTechnician"), t("svc.f.state"), ""], rows, t("svc.empty.plans"), "plan-table"),
    pager(p, current, go),
  ];
}

// --- one plan -----------------------------------------------------------------------------------------------------

export async function planPage(root: HTMLElement, c: Ctx, id: string): Promise<() => void> {
  return livePage(
    c.ws,
    root,
    async () => {
      const [plan, people] = await Promise.all([service.plan(id), service.people(c.project.id)]);
      return { plan, people };
    },
    ({ plan, people }, live) => planView(c, plan, people, live),
  );
}

function planView(c: Ctx, p: PlanDetail, people: ServicePeople, live: Live): HTMLElement[] {
  const head = el("div", undefined, "svc-head");
  head.dataset.testid = "plan-head";
  head.append(el("h3", `${planNumber(p.number)} · ${p.title}`), planStateBadge(p.state), flags(p.flags));
  const out: HTMLElement[] = [link(t("svc.back.plans"), `${c.base}/plans`, "small"), head];
  if (p.needs_reset) out.push(warning(t("svc.plan.resetNeeded"), "plan-reset-needed"));
  if (p.asset.location.held && p.asset.location.reason) out.push(warning(`${t(`svc.held.${p.asset.location.reason}`)} ${t("svc.plan.heldStillDue")}`, "location-held"));
  out.push(
    facts([
      [t("svc.f.asset"), assetCell(c.base, p.asset)],
      [t("svc.f.kind"), t(`svc.kind.${p.kind}`)],
      [t("svc.f.schedule"), `${t(`svc.basis.${p.basis}`)} · ${intervalText(p.interval.unit, p.interval.count)}`],
      [p.basis === "calendar" ? t("svc.f.firstDue") : t("svc.f.firstDueCompletion"), formatDate(p.first_due)],
      [t("svc.f.leadDays"), t("svc.plan.lead", { n: p.lead_days })],
      [t("svc.f.nextDue"), p.due ? formatDate(p.due) : p.state === "paused" ? t("svc.planState.paused") : "—"],
      [t("svc.f.defaultTechnician"), p.default_assignee?.username ?? t("svc.unassigned")],
      [t("svc.f.priority"), t(`svc.priority.${p.priority}`)],
      [t("svc.f.review"), t(p.review_required ? "svc.reviewBy" : "svc.noReview")],
      [t("svc.f.missed"), p.missed_total ? t("svc.plan.missedTotal", { n: p.missed_total }) : null],
      [t("svc.f.instructions"), p.instructions && prose(p.instructions)],
      [t("svc.f.checklist"), p.checklist.length ? p.checklist.map((i) => `${i.text}${i.mandatory ? " *" : ""}`).join("; ") : null],
      [t("svc.f.created"), `${formatDate(p.created_at)}${p.created_by ? ` · ${p.created_by}` : ""}`],
    ]),
  );
  const show = show3DFor(c, p.asset);
  if (show) out.push(show);
  if (p.next_dates.length) out.push(section(t("svc.plan.nextDates"), "plan-next-dates", previewList({ dates: p.next_dates, skipped: { count: 0, dates: [], more: 0 } })));
  if (p.state !== "retired") out.push(...planActions(p, people, live));
  const history = p.history.map((o) => row(orderLink(c.base, o), o.occurrence_date ? formatDate(o.occurrence_date) : "—", dueCell(o.due_date, o.overdue && ["open", "in_progress", "blocked", "awaiting_review"].includes(o.status)), orderBadge(o), o.assignee?.username ?? t("svc.unassigned")));
  out.push(section(t("svc.plan.orders"), "plan-orders", table([t("svc.f.order"), t("svc.f.occurrence"), t("svc.f.due"), t("svc.f.status"), t("svc.f.assignee")], history, t("svc.empty.planOrders"), "plan-order-table")));
  out.push(section(t("svc.history"), "plan-events", eventList(p.events, "plan-events-list")));
  return out;
}

function warning(text: string, testid: string): HTMLElement {
  const w = el("p", `⚠ ${text}`, "task-warning");
  w.dataset.testid = testid;
  return w;
}

function planActions(p: PlanDetail, people: ServicePeople, live: Live): HTMLElement[] {
  const out: HTMLElement[] = [];
  const box = el("div", undefined, "svc-actions");
  box.dataset.testid = "plan-actions";
  if (p.state === "enabled") {
    box.append(askThen(t("svc.plan.pause"), t("svc.plan.pauseWhy"), { testid: "plan-pause", required: true }, (b, err, reason) =>
      live.act(b, err, () => service.setPlanState(p.id, p.row_version, "paused", reason))));
  } else {
    box.append(askThen(t("svc.plan.resume"), t("svc.plan.resumeWhy"), { testid: "plan-resume", required: false, cls: "btn primary" }, (b, err, reason) =>
      live.act(b, err, () => service.setPlanState(p.id, p.row_version, "enabled", reason))));
  }
  box.append(askThen(t("svc.plan.retire"), t("svc.plan.retireWhy"), { testid: "plan-retire", required: true }, (b, err, reason) =>
    live.act(b, err, () => service.setPlanState(p.id, p.row_version, "retired", reason))));
  out.push(box);
  out.push(fold(p.needs_reset ? t("svc.plan.chooseNext") : t("svc.plan.reschedule"), "plan-reschedule", rescheduleForm(p, live)));
  if (p.needs_reset) out[out.length - 1].setAttribute("open", "");
  out.push(fold(t("svc.plan.edit"), "plan-edit", editForm(p, people, live)));
  return out;
}

function editForm(p: PlanDetail, people: ServicePeople, live: Live): HTMLElement {
  const title = textInput(p.title, { required: true });
  const instructions = textArea(p.instructions);
  const checks = checklistEditor(p.checklist);
  const lead = numberInput(p.lead_days, 0, 90);
  const who = technicianSelect(people, p.default_assignee?.id ?? null);
  const priority = prioritySelect(p.priority);
  const review = checkbox(t("svc.reviewRequired"), p.review_required);
  review.label.hidden = !reviewIsOptional(p.kind);
  const grid = el("div", undefined, "svc-grid");
  grid.append(labelled(t("svc.f.defaultTechnician"), who), labelled(t("svc.f.leadDays"), lead), labelled(t("svc.f.priority"), priority));
  return draftForm("plan-edit-form", t("svc.save"), [labelled(t("svc.f.title"), title), grid, labelled(t("svc.f.instructions"), instructions), checks.node, review.label, el("p", t("svc.plan.editNote"), "muted small")], (b, err) =>
    live.act(b, err, () =>
      service.updatePlan(p.id, p.row_version, {
        title: title.value.trim(),
        instructions: instructions.value.trim(),
        checklist: checks.value(),
        lead_days: Number(lead.value),
        default_assignee_id: who.value ? Number(who.value) : null,
        priority: priority.value as Priority,
        ...(reviewIsOptional(p.kind) ? { review_required: review.input.checked } : {}),
      }),
    ),
  );
}

function rescheduleForm(p: PlanDetail, live: Live): HTMLElement {
  const first = dateInput(p.needs_reset ? today() : (p.next_due ?? today()));
  first.min = today();
  const count = numberInput(p.interval.count, 1, 120);
  const unit = unitSelect(p.interval.unit);
  const reason = textArea("", { max: 2000 });
  reason.required = true;
  const shown = el("div");
  shown.dataset.testid = "schedule-preview";
  const body = () => ({ first_due: first.value, interval_unit: unit.value as PlanUnit, interval_count: Number(count.value), reason: reason.value.trim() });
  const grid = el("div", undefined, "svc-grid");
  grid.append(labelled(p.basis === "calendar" ? t("svc.f.firstDue") : t("svc.f.nextDue"), first), labelled(t("svc.f.every"), count), labelled(t("svc.f.unit"), unit));
  const fields = [el("p", t(`svc.plan.rescheduleNote.${p.basis}`), "muted small"), grid, labelled(t("svc.f.reason"), reason), shown];
  return previewFirst("plan-schedule-form", fields, shown, t("svc.plan.saveDates"), {
    key: () => JSON.stringify([first.value, unit.value, count.value]),
    preview: async () => (await service.previewSchedule(p.id, p.row_version, body())).preview,
    save: (b, err) => live.act(b, err, () => service.reschedule(p.id, p.row_version, body())),
  });
}

/**
 * A form that shows the server's preview of the dates before it saves: the button reads "Check dates" until the
 * dates on show match the inputs, then it saves. Changing a date field asks for a new preview.
 */
function previewFirst(
  testid: string,
  fields: HTMLElement[],
  shown: HTMLElement,
  saveText: string,
  o: { key: () => string; preview: () => Promise<PlanPreview>; save: (b: HTMLButtonElement, err: HTMLElement) => unknown },
): HTMLFormElement {
  let checked: string | null = null;
  const form = draftForm(testid, t("svc.plan.checkDates"), fields, async (b, err) => {
    if (checked === o.key()) return o.save(b, err);
    b.disabled = true;
    err.textContent = "";
    try {
      shown.replaceChildren(previewList(await o.preview()), el("p", t("svc.plan.previewed"), "muted small"));
      checked = o.key();
      b.textContent = saveText;
    } catch (e) {
      err.textContent = message(e);
    } finally {
      b.disabled = false;
    }
  });
  const sync = () => {
    if (checked !== null && checked !== o.key()) {
      checked = null;
      shown.replaceChildren();
      form.querySelector<HTMLButtonElement>("button[type=submit]")!.textContent = t("svc.plan.checkDates");
    }
  };
  form.addEventListener("input", sync);
  form.addEventListener("change", sync);
  return form;
}

// --- the asset page: its plans, a new plan, the location ----------------------------------------------------------

export function assetPlansSection(c: Ctx, a: AssetDetail, people: ServicePeople, live: Live): HTMLElement {
  const plans = a.plans ?? [];
  const rows = plans.map((p) => row(planLink(c.base, p), scheduleText(p), dueCell(p.due, p.flags.includes("overdue")), planStateBadge(p.state), flags(p.flags)));
  const s = section(t("svc.tab.plans"), "asset-plans", table([t("svc.f.plan"), t("svc.f.schedule"), t("svc.f.nextDue"), t("svc.f.state"), ""], rows, t("svc.empty.assetPlans"), "asset-plan-table"));
  if (a.status !== "retired") s.append(fold(t("svc.plan.new"), "new-plan", newPlanForm(c, a, people, live)));
  return s;
}

export function newPlanForm(c: Ctx, a: AssetDetail, people: ServicePeople, live: Live): HTMLElement {
  const kind = select<PlanKind>([["preventive", t("svc.kind.preventive")], ["inspection", t("svc.kind.inspection")]], "preventive");
  const basis = select<PlanBasis>([["calendar", t("svc.basis.calendar")], ["completion", t("svc.basis.completion")]], "calendar");
  const title = textInput("", { required: true });
  const count = numberInput(1, 1, 120);
  const unit = unitSelect("month");
  const first = dateInput(today());
  const lead = numberInput(14, 0, 90);
  const who = technicianSelect(people, null);
  const priority = prioritySelect("normal");
  const review = checkbox(t("svc.reviewRequired"), true);
  const instructions = textArea("");
  const checks = checklistEditor([]);
  const basisNote = el("p", undefined, "muted small");
  const sync = () => {
    review.label.hidden = !reviewIsOptional(kind.value as PlanKind);
    if (review.label.hidden) review.input.checked = true;
    basisNote.textContent = t(`svc.basis.${basis.value as PlanBasis}.note`);
  };
  kind.addEventListener("change", sync);
  basis.addEventListener("change", sync);
  sync();
  const shown = el("div");
  shown.dataset.testid = "plan-preview";
  const body = (): NewPlan => ({
    kind: kind.value as PlanKind,
    basis: basis.value as PlanBasis,
    title: title.value.trim(),
    interval_unit: unit.value as PlanUnit,
    interval_count: Number(count.value),
    first_due: first.value,
    lead_days: Number(lead.value),
    default_assignee_id: who.value ? Number(who.value) : null,
    priority: priority.value as Priority,
    review_required: review.input.checked,
    instructions: instructions.value.trim(),
    checklist: checks.value(),
  });
  const grid = el("div", undefined, "svc-grid");
  grid.append(labelled(t("svc.f.kind"), kind), labelled(t("svc.f.basis"), basis), labelled(t("svc.f.every"), count), labelled(t("svc.f.unit"), unit), labelled(t("svc.f.firstDue"), first), labelled(t("svc.f.leadDays"), lead), labelled(t("svc.f.defaultTechnician"), who), labelled(t("svc.f.priority"), priority));
  let made = "";
  const fields = [labelled(t("svc.f.title"), title), grid, basisNote, labelled(t("svc.f.instructions"), instructions), checks.node, review.label, shown];
  return previewFirst("new-plan-form", fields, shown, t("svc.plan.create"), {
    key: () => JSON.stringify([basis.value, unit.value, count.value, first.value, lead.value]),
    preview: async () => (await service.previewPlan(a.id, body())).preview,
    save: (b, err) =>
      live.act(b, err, async () => {
        made = (await service.createPlan(a.id, body())).id;
      }, () => c.navigate(`${c.base}/plans/${made}`)),
  });
}

/** The dates a plan will create orders for, with the day each order appears, and the dates that count as missed. */
export function previewList(p: PlanPreview): HTMLElement {
  const wrap = el("div", undefined, "svc-preview");
  const ol = el("ol", undefined, "svc-dates");
  for (const d of p.dates) {
    const li = el("li", t(d.past ? "svc.plan.datePast" : "svc.plan.date", { due: formatDate(d.due), created: formatDate(d.created_on) }));
    li.dataset.due = d.due;
    ol.append(li);
  }
  wrap.append(ol);
  if (p.skipped.count) {
    const w = el("p", `⚠ ${t("svc.plan.willSkip", { n: p.skipped.count, dates: p.skipped.dates.map(formatDate).join(", ") })}`, "task-warning");
    w.dataset.testid = "preview-skipped";
    wrap.append(w);
  }
  return wrap;
}

/** The location of an asset whose element came back: a manager checks it and confirms it in the current version. */
export function confirmLocationSection(a: AssetDetail, live: Live): HTMLElement | null {
  const reason = a.location.reason;
  if (!a.location.held || a.status === "retired") return null;
  const s = section(t("svc.location.title"), "asset-location");
  if (reason === "element_needs_review") {
    s.append(el("p", t("svc.location.identityFirst"), "muted"));
    return s;
  }
  if (!a.location_confirmable) {
    s.append(el("p", t("svc.location.removed"), "muted"));
    return s;
  }
  s.append(el("p", t("svc.location.howTo"), "muted small"));
  s.append(askThen(t("svc.location.confirm"), t("svc.location.why"), { testid: "confirm-location", required: true, cls: "btn primary" }, (b, err, why) =>
    live.act(b, err, async () => {
      const model = await api.model(a.element.model.id);
      if (!model.current_version) throw new Error(t("svc.location.noVersion"));
      await service.confirmLocation(a.id, a.row_version!, model.current_version.id, why);
    })));
  return s;
}

// --- inputs -------------------------------------------------------------------------------------------------------

function numberInput(value: number, min: number, max: number): HTMLInputElement {
  const i = el("input");
  i.type = "number";
  i.min = String(min);
  i.max = String(max);
  i.step = "1";
  i.required = true;
  i.value = String(value);
  return i;
}

function dateInput(value: string): HTMLInputElement {
  const i = el("input");
  i.type = "date";
  i.required = true;
  i.value = value;
  return i;
}

const unitSelect = (value: PlanUnit) => select<PlanUnit>((["day", "week", "month", "year"] as const).map((u): [PlanUnit, string] => [u, t(`svc.unit.${u}`)]), value);
const prioritySelect = (value: Priority) => select<Priority>([["normal", t("svc.priority.normal")], ["high", t("svc.priority.high")], ["low", t("svc.priority.low")]], value);

function technicianSelect(people: ServicePeople, current: number | null): HTMLSelectElement {
  const s = select<string>([["", t("svc.plan.noDefault")], ...people.technicians.map((p): [string, string] => [String(p.id), p.username])]);
  s.value = current && people.technicians.some((p) => p.id === current) ? String(current) : "";
  return s;
}

/** Pieces shared by the service pages and the Service tab of the property panel. textContent only. */
import type { Page } from "../api/client";
import type {
  AssetLocation,
  AssetStatus,
  ChecklistAnswer,
  CompletionRecord,
  Condition,
  OrderStatus,
  PastWork,
  RequestStatus,
  Review,
  ServiceElement,
  ServiceEventDto,
} from "../api/service";
import { t, tv } from "../i18n";
import { formatDate } from "../tasks/model";
import { button, el } from "../ui/dom";
import { displayStatus, orderNumber } from "./model";

export const dateTime = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });

/** A text badge: the words carry the meaning, the colour only helps. */
function badge(text: string, value: string, testid: string): HTMLElement {
  const b = el("span", text, `svc-badge ${value}`);
  b.dataset.testid = testid;
  b.dataset.value = value;
  return b;
}

export const orderBadge = (o: { status: OrderStatus; assignee: unknown }) => {
  const s = displayStatus(o);
  return badge(tv("svc.order.", s), s, "order-status");
};
export const assetBadge = (s: AssetStatus) => badge(tv("svc.asset.", s), s, "asset-status");
export const conditionBadge = (c: Condition) => badge(tv("svc.condition.", c), `cond-${c}`, "condition");
export const requestBadge = (s: RequestStatus) => badge(tv("svc.request.", s), s, "request-status");
export const reviewBadge = (r: Review) => badge(tv("svc.review.", r), `review-${r}`, "review-state");

export function elementText(e: ServiceElement | undefined): string {
  return e ? `${e.name ?? t("svc.unnamed")} · ${e.ifc_class}${e.storey ? ` · ${e.storey}` : ""}` : "—";
}

/** Why the asset's place in the current model is uncertain, or null. */
export function locationWarning(l: AssetLocation | undefined): HTMLElement | null {
  if (!l?.held || !l.reason) return null;
  const p = el("p", `⚠ ${t(`svc.held.${l.reason}`)}`, "task-warning");
  p.dataset.testid = "location-held";
  return p;
}

type Cell = string | HTMLElement | null | undefined;

/** A definition list; rows without a value are left out. */
export function facts(rows: [string, Cell][], cls = "kv svc-facts"): HTMLElement {
  const dl = el("dl", undefined, cls);
  for (const [k, v] of rows) {
    if (v === null || v === undefined || v === "") continue;
    const dd = el("dd");
    dd.append(v);
    dl.append(el("dt", k), dd);
  }
  return dl;
}

export function table(headers: string[], rows: HTMLTableRowElement[], empty: string, testid: string): HTMLElement {
  const wrap = el("div", undefined, "table-wrap");
  const tbl = el("table", undefined, "task-table");
  tbl.dataset.testid = testid;
  const hr = el("tr");
  for (const h of headers) hr.append(el("th", h));
  const thead = el("thead");
  thead.append(hr);
  const tbody = el("tbody");
  tbody.append(...rows);
  if (!rows.length) {
    const tr = el("tr");
    const td = el("td", empty, "muted");
    td.dataset.testid = "empty";
    td.colSpan = headers.length;
    tr.append(td);
    tbody.append(tr);
  }
  tbl.append(thead, tbody);
  wrap.append(tbl);
  return wrap;
}

export function row(...cells: Cell[]): HTMLTableRowElement {
  const tr = el("tr");
  for (const c of cells) {
    const td = el("td");
    td.append(c ?? "—");
    tr.append(td);
  }
  return tr;
}

export function pager(page: Page<unknown>, current: number, go: (p: number) => void): HTMLElement {
  const p = el("div", undefined, "pager");
  p.append(el("span", t("svc.total", { n: page.count }), "muted small"));
  if (page.previous) p.append(button(t("svc.previous"), () => go(current - 1), "btn small"));
  if (page.next) p.append(button(t("svc.next"), () => go(current + 1), "btn small"));
  return p;
}

/** A section that opens on click (forms, history). */
export function fold(title: string, testid: string, ...content: (HTMLElement | null)[]): HTMLDetailsElement {
  const d = el("details", undefined, "svc-fold");
  d.dataset.testid = testid;
  d.append(el("summary", title), ...content.filter((c): c is HTMLElement => c !== null));
  return d;
}

export function section(title: string, testid: string, ...content: (HTMLElement | null)[]): HTMLElement {
  const s = el("section", undefined, "svc-section");
  s.dataset.testid = testid;
  s.append(el("h3", title), ...content.filter((c): c is HTMLElement => c !== null));
  return s;
}

/** Text written by people, with its line breaks. */
export const prose = (text: string) => el("p", text, "svc-prose");

// --- completion records -------------------------------------------------------------------------------------------

function checklistTable(items: ChecklistAnswer[]): HTMLElement {
  const ul = el("ul", undefined, "svc-checklist");
  for (const i of items) {
    const li = el("li");
    li.append(el("span", i.text), el("strong", i.result ? t(`svc.result.${i.result}`) : t("svc.result.none"), `res-${i.result ?? "none"}`));
    if (i.note) li.append(el("div", i.note, "small muted"));
    ul.append(li);
  }
  return ul;
}

/**
 * One submission exactly as it was sent, then the review, then any corrections. A correction never changes what
 * stands above it: it is listed below with its own date (and author, for managers).
 */
export function recordCard(r: CompletionRecord, opts: { href?: string } = {}): HTMLElement {
  const card = el("article", undefined, "svc-record");
  card.dataset.testid = "record";
  card.dataset.recordId = r.id;
  const head = el("div", undefined, "task-top");
  const title = t("svc.record.title", { n: r.sequence, date: formatDate(r.performed_on) });
  if (opts.href) {
    const a = el("a", title);
    a.href = opts.href;
    head.append(a);
  } else head.append(el("strong", title));
  head.append(reviewBadge(r.review));
  const original = el("div", undefined, "svc-original");
  original.dataset.testid = "record-original";
  original.append(
    facts([
      [t("svc.f.performedBy"), r.performed_by],
      [t("svc.f.submitted"), r.submitted_by && r.submitted_by !== r.performed_by ? `${dateTime(r.submitted_at)} · ${r.submitted_by}` : dateTime(r.submitted_at)],
      [t("svc.f.workDone"), prose(r.work_done)],
      [t("svc.f.condition"), conditionBadge(r.condition)],
      [t("svc.f.checklist"), r.checklist.length ? checklistTable(r.checklist) : null],
      [t("svc.f.defects"), r.defects && prose(r.defects)],
      [t("svc.f.parts"), r.parts_text && prose(r.parts_text)],
      [t("svc.f.minutes"), r.minutes === null ? null : t("svc.minutes", { n: r.minutes })],
      [t("svc.f.followUp"), r.follow_up && prose(r.follow_up)],
    ]),
  );
  card.append(head, original);
  if (r.review === "approved" || r.review === "rejected") {
    const when = r.reviewed_at ? dateTime(r.reviewed_at) : "";
    const line = el("p", `${tv("svc.review.", r.review)} · ${when}${r.reviewed_by ? ` · ${r.reviewed_by}` : ""}`, "small");
    line.dataset.testid = "record-review";
    card.append(line);
    if (r.review_note) card.append(prose(r.review_note));
  }
  if (r.amendments.length) {
    const box = el("div", undefined, "svc-amendments");
    box.dataset.testid = "amendments";
    box.append(el("h4", t("svc.amendments")));
    for (const a of r.amendments) {
      box.append(el("p", `${dateTime(a.at)}${a.author ? ` · ${a.author}` : ""}`, "small muted"), prose(a.text));
      if (a.reason) box.append(el("p", t("svc.amendment.reason", { text: a.reason }), "small muted"));
    }
    card.append(box);
  }
  return card;
}

/** Earlier accepted work on an asset as a technician may see it: what was done, not by whom. */
export function pastWorkCard(p: PastWork): HTMLElement {
  const card = el("article", undefined, "svc-record");
  card.dataset.testid = "past-work";
  card.append(
    el("strong", `${formatDate(p.performed_on)} · ${tv("svc.kind.", p.kind)} · ${p.title}`),
    facts([
      [t("svc.f.workDone"), prose(p.work_done)],
      [t("svc.f.condition"), conditionBadge(p.condition)],
      [t("svc.f.defects"), p.defects && prose(p.defects)],
      [t("svc.f.followUp"), p.follow_up && prose(p.follow_up)],
    ]),
    ...p.amendments.map((a) => prose(t("svc.correction", { date: dateTime(a.at), text: a.text }))),
  );
  return card;
}

// --- history ------------------------------------------------------------------------------------------------------

/** A changed value in words: known values translated, people by name, everything else as it is. */
export function valueText(field: string, v: unknown): string {
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "boolean") return t(v ? "svc.yes" : "svc.no");
  if (field === "skipped" && typeof v === "object" && "count" in (v as object)) {
    const x = v as { count: number; dates: string[]; more: number };
    return t("svc.skippedDates", { n: x.count, dates: x.dates.map(formatDate).join(", ") + (x.more ? ` +${x.more}` : "") });
  }
  if (field === "plan" && typeof v === "number") return `MP-${v}`;
  if (field === "work_order" && typeof v === "number") return orderNumber(v);
  if (field === "confirmed_version" && typeof v === "number") return `v${v}`;
  if (/(_due|_on|^occurrence)$/.test(field) && typeof v === "string" && /^\d{4}-\d{2}-\d{2}$/.test(v)) return formatDate(v);
  if (Array.isArray(v)) return t("svc.items", { n: v.length });
  if (typeof v === "object") return (v as { username?: string }).username ?? "—";
  const prefixes: Record<string, string[]> = {
    status: ["svc.order.", "svc.asset.", "svc.request."],
    condition: ["svc.condition."],
    asset_condition: ["svc.condition."],
    asset_condition_kept: ["svc.condition."],
    criticality: ["svc.criticality."],
    priority: ["svc.priority."],
    kind: ["svc.kind.", "svc.requestKind."],
    review: ["svc.review."],
  };
  const s = String(v);
  for (const p of prefixes[field] ?? []) {
    const text = tv(p, s);
    if (text !== s) return text;
  }
  return s;
}

export function changeText(changes: ServiceEventDto["changes"]): string {
  return Object.entries(changes)
    .filter(([f, c]) => Array.isArray(c) && f !== "request") // an id; the order's page links the request
    .map(([f, [from, to]]) => {
      const name = tv("svc.field.", f);
      return from === null || JSON.stringify(from) === JSON.stringify(to) ? `${name}: ${valueText(f, to)}` : `${name}: ${valueText(f, from)} → ${valueText(f, to)}`;
    })
    .join("; ");
}

export function eventList(events: ServiceEventDto[], testid = "events"): HTMLElement {
  const ol = el("ol", undefined, "svc-events");
  ol.dataset.testid = testid;
  for (const e of [...events].reverse()) {
    const li = el("li");
    li.dataset.kind = e.kind;
    const who = e.actor ?? (e.operation ? t("svc.scheduler") : t("svc.someone"));
    const behalf = e.on_behalf_of ? ` ${t("svc.onBehalf", { name: e.on_behalf_of })}` : "";
    li.append(el("span", `${dateTime(e.at)} · ${who}${behalf}`, "muted small"), el("div", tv("svc.event.", e.kind)));
    const changed = changeText(e.changes);
    if (changed) li.append(el("div", changed, "small"));
    if (e.comment) li.append(el("div", `“${e.comment}”`, "comment"));
    ol.append(li);
  }
  return ol;
}

/** A short identifier (a code, a user name, a date) that must not be broken across lines in a table. */
export const nowrap = (text: string): HTMLElement => el("span", text, "nowrap");

export const orderLink = (base: string, o: { id: string; number: number; title?: string }) => {
  const a = el("a", o.title ? `${orderNumber(o.number)} · ${o.title}` : orderNumber(o.number));
  a.href = `${base}/orders/${o.id}`;
  return a;
};

/**
 * The Service tab of a project. Owners and facility managers get assets, work orders, requests and history; a
 * service technician gets their own work, requests and completed records under the same addresses.
 * The server scopes every answer to the role; nothing here hides data that was sent.
 */
import type { Project } from "../api/client";
import { service, type ServiceSummary } from "../api/service";
import { type Key, t } from "../i18n";
import { el, link } from "../ui/dom";
import type { WorkspaceContext } from "../ui/workspacePages";
import { assetPage, assetsPage, registerPage } from "./assetPages";
import { documentPage, libraryPage, typePage, typesPage, uploadPage } from "./documentPages";
import { hasService, managesService } from "./model";
import { myWorkPage, orderPage, ordersPage } from "./orderPages";
import { duePage, planPage, plansPage } from "./planPages";
import { historyPage, recordPage, requestPage, requestsPage } from "./requestPages";

export interface Ctx extends WorkspaceContext {
  project: Project;
  /** "#/projects/<id>/service" */
  base: string;
  manager: boolean;
}

type View = "assets" | "due" | "plans" | "orders" | "requests" | "history" | "documents" | "types";
const MANAGER_VIEWS: [View, Key][] = [
  ["assets", "svc.tab.assets"],
  ["due", "svc.tab.due"],
  ["plans", "svc.tab.plans"],
  ["orders", "svc.tab.orders"],
  ["requests", "svc.tab.requests"],
  ["history", "svc.tab.history"],
  ["documents", "doc.tab.library"],
  ["types", "doc.tab.types"],
];
const TECHNICIAN_VIEWS: [View, Key][] = [["orders", "svc.tab.myWork"], ["requests", "svc.tab.myRequests"], ["history", "svc.tab.myHistory"], ["documents", "doc.tab.mine"]];
const UUID = /^[0-9a-f]{8}-[0-9a-f-]{27}$/i;

/** Renders the Service tab. `path` is what follows /service/ in the address. Returns a cleanup function. */
export async function renderService(root: HTMLElement, ctx: WorkspaceContext, project: Project, head: HTMLElement, path: string[]): Promise<() => void> {
  if (!hasService(project.role)) {
    const p = el("p", t("svc.noAccess"), "muted");
    p.dataset.testid = "no-service";
    root.replaceChildren(head, p);
    return () => undefined;
  }
  const manager = managesService(project.role);
  const c: Ctx = { ...ctx, project, base: `#/projects/${project.id}/service`, manager };
  const views = manager ? MANAGER_VIEWS : TECHNICIAN_VIEWS;
  const known = views.find(([v]) => v === path[0])?.[0];
  const view = known ?? views[0][0];
  const item = known ? (path[1] ?? null) : null;
  const id = item && UUID.test(item) ? item : null;

  const nav = el("nav", undefined, "subtabs");
  nav.setAttribute("aria-label", t(manager ? "tab.service" : "tab.myWork"));
  for (const [v, key] of views) {
    const a = link(t(key), v === views[0][0] ? c.base : `${c.base}/${v}`, v === view ? "active" : undefined);
    if (v === view) a.setAttribute("aria-current", "page");
    a.dataset.view = v;
    nav.append(a);
  }
  const figures = el("div");
  const body = el("div", undefined, "service");
  body.dataset.testid = `service-${view}${id ? "-item" : ""}`;
  root.replaceChildren(head, nav, figures, body);
  root.classList.add("wide");

  let stopped = false;
  const loadFigures = async () => {
    try {
      const s = await service.summary(project.id);
      if (!stopped) figures.replaceChildren(summaryCards(s, c.base));
    } catch {
      // the page below reports what went wrong; figures are only a summary of it
    }
  };
  const unsubscribe = ctx.ws.subscribe((event) => {
    if (event === "refresh" && figures.childElementCount) void loadFigures();
  });
  if (!id && item !== "register" && item !== "upload" && view !== "documents" && view !== "types") void loadFigures();

  let cleanup: () => void;
  if (view === "assets") cleanup = item === "register" ? await registerPage(body, c) : id ? await assetPage(body, c, id) : await assetsPage(body, c, item);
  else if (view === "due") cleanup = await duePage(body, c, item);
  else if (view === "plans") cleanup = id ? await planPage(body, c, id) : await plansPage(body, c);
  else if (view === "orders") cleanup = id ? await orderPage(body, c, id) : manager ? await ordersPage(body, c, item) : await myWorkPage(body, c);
  else if (view === "requests") cleanup = id ? await requestPage(body, c, id) : await requestsPage(body, c);
  else if (view === "documents") cleanup = id ? await documentPage(body, c, id) : item === "upload" && manager ? await uploadPage(body, c) : await libraryPage(body, c, item);
  else if (view === "types") cleanup = id ? await typePage(body, c, id) : await typesPage(body, c);
  else cleanup = id ? await recordPage(body, c, id) : await historyPage(body, c);
  return () => {
    stopped = true;
    unsubscribe();
    cleanup(); // "wide" is removed by the next route: by now it may belong to the next page
  };
}

/** The figures that need attention, each a link to the list behind it. */
export function summaryCards(s: ServiceSummary, base: string): HTMLElement {
  const wrap = el("section", undefined, "summary");
  wrap.dataset.testid = "service-summary";
  const cards = el("div", undefined, "summary-cards");
  const card = (key: Key, n: number, hash: string, testid: string, alert = false) => {
    const a = link("", hash, `summary-card${alert && n ? " alert" : ""}`);
    a.dataset.testid = testid;
    a.append(el("div", String(n), "value"), el("div", t(key), "label"));
    cards.append(a);
  };
  const o = s.orders;
  const active = (o.open ?? 0) + (o.in_progress ?? 0) + (o.blocked ?? 0) + (o.awaiting_review ?? 0);
  card("svc.sum.active", active, `${base}/orders`, "sum-active");
  if (s.assets) {
    card("svc.sum.review", o.awaiting_review ?? 0, `${base}/orders/review`, "sum-review");
    card("svc.sum.overdue", s.overdue, `${base}/orders/overdue`, "sum-overdue", true);
    card("svc.sum.unassigned", s.unassigned ?? 0, `${base}/orders/unassigned`, "sum-unassigned");
    card("svc.sum.toDecide", s.requests.submitted, `${base}/requests`, "sum-requests");
    card("svc.sum.outOfService", s.assets.out_of_service, `${base}/assets/out_of_service`, "sum-out");
    card("svc.sum.held", s.assets.location_held, `${base}/assets/held`, "sum-held", true);
    if (s.due) {
      card("svc.sum.dueSoon", s.due.due_soon, `${base}/due/due_soon`, "sum-due-soon");
      card("svc.sum.resetNeeded", s.due.reset_needed, `${base}/due/reset_needed`, "sum-reset", true);
    }
  } else {
    card("svc.sum.overdue", s.overdue, `${base}/orders`, "sum-overdue", true);
    card("svc.sum.waiting", o.awaiting_review ?? 0, `${base}/orders`, "sum-review");
    card("svc.sum.yourReply", s.requests.needs_clarification, `${base}/requests`, "sum-requests", true);
  }
  wrap.append(cards);
  if (s.scheduler) wrap.append(schedulerLine(s.scheduler));
  return wrap;
}

/** When the scheduler last ran, and a warning when it is late (the worker is not running). */
function schedulerLine(h: NonNullable<ServiceSummary["scheduler"]>): HTMLElement {
  const p = el("p", undefined, h.late ? "task-warning small" : "muted small");
  p.dataset.testid = "scheduler-health";
  p.dataset.late = String(h.late);
  if (!h.last_tick) p.textContent = `⚠ ${t("svc.scheduler.never")}`;
  else {
    const when = new Date(h.last_tick).toLocaleString();
    p.textContent = h.late ? `⚠ ${t("svc.scheduler.late", { when })}` : t("svc.scheduler.ok", { when, n: h.orders_created ?? 0 });
    if (h.failures) p.append(` ${t("svc.scheduler.failures", { n: h.failures })}`);
  }
  return p;
}

/** The project overview for facility managers and technicians (owners see the construction summary there). */
export async function serviceOverview(project: Project): Promise<HTMLElement> {
  const base = `#/projects/${project.id}/service`;
  const wrap = summaryCards(await service.summary(project.id), base);
  wrap.append(link(t(managesService(project.role) ? "svc.openWorkspace" : "svc.openMyWork"), base));
  return wrap;
}

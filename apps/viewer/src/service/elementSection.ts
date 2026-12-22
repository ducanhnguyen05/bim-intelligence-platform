/**
 * The Service tab of the property panel: the asset registered on the selected element, with a way into its work.
 * Managers can register the element here; a technician sees the asset only while they have active work on it.
 */
import type { StoredElement, Version } from "../api/client";
import { type DocItem, documents } from "../api/documents";
import { type Asset, type Plan, type ServicePeople, service, type WorkOrder } from "../api/service";
import { t } from "../i18n";
import { formatDate } from "../tasks/model";
import type { Workspace } from "../tasks/workspace";
import type { PanelSection } from "../ui/propertyTabs";
import { el, link } from "../ui/dom";
import { documentList } from "./documentPages";
import { assetFields, draftForm } from "./forms";
import { codePrefix, isPlace, managesService, planNumber } from "./model";
import { type Live, livePage } from "./page";
import { assetBadge, conditionBadge, facts, fold, locationWarning, orderBadge, orderLink } from "./views";

interface Data {
  assets: Asset[];
  orders: WorkOrder[];
  people: ServicePeople | null;
  plans: Plan[];
  /** Published (and, for managers, unpublished) documents of the asset; null when they could not be loaded. */
  docs: DocItem[] | null;
}

export function elementService(ws: Workspace, projectId: string, version: Version, globalId: string, stored: StoredElement | null, onCount: (n: number) => void): PanelSection {
  const node = el("section", undefined, "element-service");
  node.dataset.testid = "element-service";
  const manager = managesService(ws.role);
  const base = `#/projects/${projectId}/service`;
  if (!stored) {
    node.append(el("p", t("svc.el.notStored"), "muted"));
    return { node, stop: () => undefined };
  }
  const objectId = stored.bim_object.id;
  const load = async (): Promise<Data> => {
    const assets = (await service.assets(projectId, { bim_object: objectId })).results;
    const current = assets.find((a) => a.status !== "retired");
    const orders = current ? (await service.orders(projectId, { asset: current.id, active: "1" })).results : [];
    // Plans are for the facility manager and owner only; a technician sees the dates on their own orders.
    const plans = manager && current ? (await service.assetPlans(current.id)).results.filter((p) => p.state === "enabled") : [];
    const docs = current
      ? await documents
          .forAsset(current.id)
          .then((r) => r.documents)
          .catch(() => null)
      : null;
    return { assets, orders, people: manager && !current ? await service.people(projectId) : null, plans, docs };
  };
  const render = (d: Data, live: Live): HTMLElement[] => {
    const current = d.assets.find((a) => a.status !== "retired");
    onCount(d.orders.length);
    const out: HTMLElement[] = [];
    if (!version.is_current) {
      const p = el("p", t("svc.el.historical", { n: version.number }), "task-warning");
      p.dataset.testid = "service-historical";
      out.push(p);
    }
    if (current) out.push(...assetSummary(base, current, d.orders, manager, d.plans));
    if (current && d.docs && (manager || d.docs.length)) out.push(el("h4", t("doc.documents")), documentList({ base, manager }, d.docs, "element-docs"));
    else out.push(el("p", t(manager ? "svc.el.none" : "svc.el.noneOfYours"), "muted"));
    const earlier = d.assets.filter((a) => a.status === "retired");
    if (earlier.length) {
      const ul = el("ul", undefined, "small");
      for (const a of earlier) {
        const li = el("li");
        li.append(link(`${a.code} · ${a.name}`, `${base}/assets/${a.id}`));
        ul.append(li);
      }
      out.push(el("h4", t("svc.el.earlier")), ul);
    }
    if (manager && !current) out.push(register(d.people!, live));
    return out;
  };

  const register = (people: ServicePeople, live: Live): HTMLElement => {
    const blocked = !version.is_current || stored.bim_object.status !== "active" ? null : stored.bim_object.needs_review ? "svc.el.needsReview" : undefined;
    if (isPlace(stored.ifc_class)) return el("p", t("svc.el.place"), "muted small");
    if (blocked === null) return el("p", t("svc.el.currentOnly"), "muted small");
    if (blocked) return el("p", t(blocked), "task-warning");
    const f = assetFields(people, { code: `${codePrefix(stored.ifc_class)}-`, name: stored.name ?? "" });
    return fold(
      t("svc.el.register"),
      "register-asset",
      draftForm("register-form", t("svc.register"), f.nodes, (b, err) => live.act(b, err, () => service.registerAsset(projectId, { ...f.value(), version_id: version.id, global_id: globalId }))),
    );
  };

  let stop: () => void = () => undefined;
  let stopped = false;
  void livePage(ws, node, load, render).then((s) => {
    if (stopped) s();
    else stop = s;
  });
  return {
    node,
    stop: () => {
      stopped = true;
      stop();
    },
  };
}

/** The plan whose work is due first, read-only: "Next due 12 Mar 2027 · MP-3 Filter change". */
function nextDue(base: string, plans: Plan[]): HTMLElement | null {
  const due = plans.filter((p) => p.due).sort((a, b) => a.due!.localeCompare(b.due!))[0];
  if (!due) return null;
  const span = el("span");
  span.dataset.testid = "element-next-due";
  span.append(`${formatDate(due.due!)} · `, link(`${planNumber(due.number)} ${due.title}`, `${base}/plans/${due.id}`));
  if (due.needs_reset) span.append(` (${t("svc.flag.reset_needed")})`);
  return span;
}

function assetSummary(base: string, a: Asset, orders: WorkOrder[], manager: boolean, plans: Plan[]): HTMLElement[] {
  const head = el("p", undefined, "svc-head");
  head.dataset.testid = "element-asset";
  const title = `${a.code} · ${a.name}`;
  head.append(manager ? link(title, `${base}/assets/${a.id}`, "strong") : el("strong", title), assetBadge(a.status));
  const held = locationWarning(a.location);
  const condition = el("span");
  condition.append(conditionBadge(a.condition), a.condition_on ? ` ${t("svc.conditionOn", { date: formatDate(a.condition_on) })}` : "");
  const out: HTMLElement[] = [
    head,
    ...(held ? [held] : []),
    facts([
      [t("svc.f.condition"), condition],
      [t("svc.f.criticality"), t(`svc.criticality.${a.criticality}`)],
      [t("svc.f.responsible"), a.responsible?.username],
      [t("svc.f.nextDue"), manager ? (nextDue(base, plans) ?? (plans.length ? null : t("svc.el.noPlan"))) : null],
    ]),
    el("h4", t(manager ? "svc.el.activeOrders" : "svc.el.yourOrders")),
  ];
  if (orders.length) {
    const ul = el("ul", undefined, "task-list");
    for (const o of orders) {
      const li = el("li", undefined, "task-item");
      li.dataset.orderId = o.id;
      const top = el("div", undefined, "task-top");
      top.append(orderBadge(o), orderLink(base, o));
      const due = o.due_date ? formatDate(o.due_date) : t("svc.noDueDate");
      li.append(top, el("div", `${due}${o.overdue ? ` · ${t("svc.overdue")}` : ""}${manager ? ` · ${o.assignee?.username ?? t("svc.unassigned")}` : ""}`, o.overdue ? "small overdue" : "small muted"));
      ul.append(li);
    }
    out.push(ul);
  } else out.push(el("p", t("svc.el.noOrders"), "muted small"));
  if (manager) out.push(link(t("svc.el.openAsset"), `${base}/assets/${a.id}`, "btn small"));
  return out;
}

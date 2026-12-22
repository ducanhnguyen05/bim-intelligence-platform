/** Assets (managers): the register, registering several elements at once, and the page of one asset. */
import { api, ApiError, type Page } from "../api/client";
import { documents } from "../api/documents";
import { type Asset, type AssetDetail, type BulkResult, type CompletionRecord, type ElementRow, type ServicePeople, service } from "../api/service";
import { t } from "../i18n";
import { formatDate } from "../tasks/model";
import { busy, button, el, labelled, link, select } from "../ui/dom";
import type { Ctx } from "./pages";
import { assetFields, draftForm, orderFields, textArea, textInput } from "./forms";
import { changedFields, codePrefix, suggestItems } from "./model";
import { assetDocumentSections } from "./documentPages";
import { show3D } from "./orderPages";
import { type Live, livePage } from "./page";
import { assetPlansSection, confirmLocationSection } from "./planPages";
import { assetBadge, conditionBadge, elementText, eventList, facts, fold, locationWarning, nowrap, orderBadge, orderLink, pager, prose, recordCard, row, section, table } from "./views";

export async function assetsPage(root: HTMLElement, c: Ctx, preset: string | null): Promise<() => void> {
  let page = 1;
  const status = select<string>(
    [["current", t("svc.filter.current")], ["in_service", t("svc.asset.in_service")], ["out_of_service", t("svc.asset.out_of_service")], ["retired", t("svc.asset.retired")], ["", t("svc.filter.anyStatus")]],
    preset === "out_of_service" ? "out_of_service" : "current",
    t("svc.f.status"),
  );
  const condition = select<string>(
    [["", t("svc.filter.anyCondition")], ...(["good", "fair", "poor", "unknown"] as const).map((v): [string, string] => [v, t(`svc.condition.${v}`)])],
    "",
    t("svc.f.condition"),
  );
  const held = el("input");
  held.type = "checkbox";
  held.checked = preset === "held";
  const heldLabel = labelled(` ${t("svc.filter.held")}`, held, "check");
  heldLabel.prepend(held);
  const q = el("input");
  q.type = "search";
  q.placeholder = t("svc.filter.searchAssets");
  q.setAttribute("aria-label", t("svc.filter.searchAssets"));
  const bar = el("div", undefined, "filters");
  bar.dataset.testid = "asset-filters";
  bar.append(status, condition, heldLabel, q, link(t("svc.registerSeveral"), `${c.base}/assets/register`, "btn primary"));
  const body = el("div");
  root.replaceChildren(bar, body);
  let live: Live | null = null;
  for (const f of [status, condition, held, q])
    f.addEventListener("change", () => {
      page = 1;
      void live?.reload();
    });
  return livePage(
    c.ws,
    body,
    () =>
      service.assets(c.project.id, {
        current: status.value === "current" ? "1" : undefined,
        status: status.value === "current" ? undefined : status.value,
        condition: condition.value,
        held: held.checked ? "1" : undefined,
        q: q.value.trim(),
        page: String(page),
      }),
    (list: Page<Asset>, l) => {
      live = l;
      const rows = list.results.map((a) => {
        const open = el("span", String(a.open_orders ?? 0));
        if (a.overdue_orders) open.append(el("span", ` · ${t("svc.nOverdue", { n: a.overdue_orders })}`, "overdue"));
        const tr = row(link(a.code, `${c.base}/assets/${a.id}`, "strong nowrap"), a.name, elementText(a.element), assetBadge(a.status), conditionBadge(a.condition), open, nowrap(a.responsible?.username ?? "—"), show3D(c, a));
        tr.dataset.assetId = a.id;
        if (a.location.held) tr.children[2].append(el("span", `⚠ ${t("svc.held.short")}`, "flag"));
        return tr;
      });
      const filtered = status.value !== "current" || !!(condition.value || held.checked || q.value.trim());
      return [
        table(
          [t("svc.f.code"), t("svc.f.name"), t("svc.f.element"), t("svc.f.status"), t("svc.f.condition"), t("svc.f.openOrders"), t("svc.f.responsible"), ""],
          rows,
          filtered ? t("svc.empty.filtered") : t("svc.empty.assets"),
          "asset-table",
        ),
        pager(list, page, (p) => {
          page = p;
          void l.reload();
        }),
      ];
    },
  );
}

// --- registering several elements ---------------------------------------------------------------------------------

const MAX_BULK = 200;

/** Choose elements of a model's current version, check codes and names, preview, then register all or none. */
export async function registerPage(root: HTMLElement, c: Ctx): Promise<() => void> {
  let stopped = false;
  const err = el("p", undefined, "form-error");
  err.setAttribute("role", "alert");
  err.dataset.testid = "page-error";
  const back = link(t("svc.back.assets"), `${c.base}/assets`, "small");
  const chosen = new Map<string, ElementRow>();
  root.replaceChildren(back, el("h3", t("svc.registerSeveral")), el("p", t("svc.bulk.intro", { max: MAX_BULK }), "muted"), err);

  const models = (await api.models(c.project.id).catch(() => [])).filter((m) => m.current_version);
  if (stopped) return () => undefined;
  if (!models.length) {
    root.append(el("p", t("svc.bulk.noModel"), "muted"));
    return () => undefined;
  }
  const model = select<string>(models.map((m): [string, string] => [m.current_version!.id, `${m.name} (v${m.current_version!.number})`]), undefined, t("svc.bulk.model"));
  const cls = textInput("", { placeholder: "IfcDoor", max: 64 });
  cls.setAttribute("aria-label", t("svc.bulk.class"));
  const q = textInput("", { placeholder: t("svc.bulk.name") });
  q.setAttribute("aria-label", t("svc.bulk.name"));
  const find = el("button", t("svc.bulk.find"), "btn");
  find.type = "submit";
  const search = el("form", undefined, "filters");
  search.dataset.testid = "element-search";
  search.append(model, cls, q, find);
  const found = el("div");
  const list = el("div");
  root.append(search, found, list);

  async function load(page = 1) {
    await busy(find, err, async () => {
      const wanted = cls.value.trim();
      const r = await service.elements(model.value, { ifc_class: wanted && (/^ifc/i.test(wanted) ? wanted : `Ifc${wanted}`), q: q.value.trim(), page: String(page), page_size: "50" });
      if (stopped) return;
      const usable = r.results.filter((e) => !e.is_spatial);
      const rows = usable.map((e) => {
        const box = el("input");
        box.type = "checkbox";
        box.checked = chosen.has(e.global_id);
        box.setAttribute("aria-label", t("svc.bulk.choose", { name: e.name ?? e.global_id }));
        box.addEventListener("change", () => {
          if (box.checked) chosen.set(e.global_id, e);
          else chosen.delete(e.global_id);
          count();
        });
        const tr = row(box, e.name ?? t("svc.unnamed"), e.ifc_class, e.storey_name ?? "—", el("span", e.global_id, "mono"));
        tr.dataset.globalId = e.global_id;
        return tr;
      });
      const all = button(t("svc.bulk.chooseAll"), () => {
        for (const e of usable) chosen.set(e.global_id, e);
        for (const b of found.querySelectorAll<HTMLInputElement>("td [type=checkbox]")) b.checked = true;
        count();
      }, "btn small");
      found.replaceChildren(table(["", t("svc.f.name"), t("svc.bulk.class"), t("svc.bulk.storey"), "GlobalId"], rows, t("svc.empty.filtered"), "element-table"), pager(r, page, (p) => void load(p)), all);
    });
  }

  const prefix = textInput("", { max: 24 });
  const start = el("input");
  start.type = "number";
  start.min = "1";
  start.value = "1";
  const next = button(t("svc.bulk.next"), () => names(), "btn primary");
  const counter = el("p", undefined, "small strong");
  counter.dataset.testid = "chosen-count";
  const step = el("div", undefined, "filters");
  step.append(labelled(t("svc.bulk.prefix"), prefix), labelled(t("svc.bulk.start"), start), next);
  const editor = el("div");
  list.append(counter, step, editor);
  function count() {
    counter.textContent = t("svc.bulk.chosen", { n: chosen.size });
    next.disabled = !chosen.size || chosen.size > MAX_BULK;
    if (chosen.size && !prefix.value) prefix.value = codePrefix([...chosen.values()][0].ifc_class);
    editor.replaceChildren();
  }

  function names() {
    const items = suggestItems([...chosen.values()], prefix.value || "ASSET", Math.max(1, Number(start.value) || 1));
    const inputs = items.map((i) => ({ i, code: textInput(i.code, { required: true, max: 32 }), name: textInput(i.name, { required: true }), result: el("td", "—") }));
    const rows = inputs.map((x) => {
      x.code.setAttribute("aria-label", t("svc.f.code"));
      x.name.setAttribute("aria-label", t("svc.f.name"));
      const e = chosen.get(x.i.global_id)!;
      const tr = row(`${e.name ?? t("svc.unnamed")} · ${e.ifc_class}`, x.code, x.name);
      tr.append(x.result);
      tr.dataset.globalId = x.i.global_id;
      return tr;
    });
    const tbl = table([t("svc.f.element"), t("svc.f.code"), t("svc.f.name"), t("svc.bulk.check")], rows, "", "bulk-table");
    const values = () => inputs.map((x) => ({ global_id: x.i.global_id, code: x.code.value.trim(), name: x.name.value.trim() }));
    const showResults = (results: BulkResult[]) => {
      for (const r of results) {
        const x = inputs.find((y) => y.i.global_id === r.global_id);
        if (x) {
          x.result.textContent = r.ok ? `✓ ${t("svc.bulk.ok")}` : `✕ ${r.reason?.detail ?? ""}`;
          x.result.className = r.ok ? "agree" : "disagree";
        }
      }
      confirm.disabled = !results.every((r) => r.ok);
    };
    const line = el("p", undefined, "form-error");
    line.setAttribute("role", "alert");
    const versionId = model.value;
    const preview = button(t("svc.bulk.preview"), () => busy(preview, line, async () => showResults((await service.previewAssets(c.project.id, versionId, values())).items)), "btn");
    const confirm = button(t("svc.bulk.confirm", { n: items.length }), () =>
      busy(confirm, line, async () => {
        try {
          await service.confirmAssets(c.project.id, versionId, values());
        } catch (e) {
          if (e instanceof ApiError && e.code === "items_refused") showResults((e.body as { items: BulkResult[] }).items);
          throw e;
        }
        c.navigate(`${c.base}/assets`);
        await c.ws.changed();
      }), "btn primary");
    confirm.disabled = true; // until the preview accepts every row
    for (const x of inputs) for (const f of [x.code, x.name]) f.addEventListener("input", () => (confirm.disabled = true));
    const actions = el("div", undefined, "card-actions");
    actions.append(preview, confirm);
    editor.replaceChildren(tbl, el("p", t("svc.bulk.allOrNone"), "muted small"), actions, line);
  }

  search.addEventListener("submit", (e) => {
    e.preventDefault();
    void load();
  });
  model.addEventListener("change", () => {
    chosen.clear(); // the elements belong to one version
    count();
    void load();
  });
  count();
  await load();
  return () => {
    stopped = true;
  };
}

// --- one asset ----------------------------------------------------------------------------------------------------

export async function assetPage(root: HTMLElement, c: Ctx, id: string): Promise<() => void> {
  return livePage(
    c.ws,
    root,
    async () => {
      const [asset, people, docs, types] = await Promise.all([
        documents.asset(id),
        service.people(c.project.id),
        documents.forAsset(id).then((r) => r.documents),
        c.manager ? documents.types(c.project.id).then((r) => r.equipment_types) : [],
      ]);
      return { asset, people, docs, types };
    },
    ({ asset, people, docs, types }, live) => {
      // Type, warranty and documents come right after the asset's facts and plans, before its work orders.
      const out = assetView(c, asset, people, live);
      const at = out.findIndex((e) => e.dataset.testid === "asset-orders");
      out.splice(at < 0 ? out.length : at, 0, ...assetDocumentSections(c, asset, docs, types, live));
      return out;
    },
  );
}

function assetView(c: Ctx, a: AssetDetail, people: ServicePeople, live: Live): HTMLElement[] {
  const retired = a.status === "retired";
  const version = a.row_version!;
  const head = el("div", undefined, "svc-head");
  head.dataset.testid = "asset-head";
  head.append(el("h3", `${a.code} · ${a.name}`), assetBadge(a.status));
  const short = (x: { id: string; code: string; name: string } | null | undefined) => (x ? link(`${x.code} · ${x.name}`, `${c.base}/assets/${x.id}`) : null);
  const condition = el("span");
  condition.append(conditionBadge(a.condition), a.condition_on ? ` ${t("svc.conditionOn", { date: formatDate(a.condition_on) })}` : "");
  const out: HTMLElement[] = [link(t("svc.back.assets"), `${c.base}/assets`, "small"), head];
  const held = locationWarning(a.location);
  if (held) out.push(held);
  out.push(
    facts([
      [t("svc.f.element"), elementText(a.element)],
      [t("svc.f.model"), a.element.model.name],
      ["GlobalId", el("span", a.element.global_id, "mono")],
      [t("svc.f.condition"), condition],
      [t("svc.f.criticality"), t(`svc.criticality.${a.criticality}`)],
      [t("svc.f.responsible"), a.responsible?.username ?? t("svc.nobody")],
      [t("svc.f.manufacturer"), a.manufacturer],
      [t("svc.f.modelNumber"), a.model_number],
      [t("svc.f.serialNumber"), a.serial_number],
      [t("svc.f.installedOn"), a.installed_on && formatDate(a.installed_on)],
      [t("svc.f.commissionedOn"), a.commissioned_on && formatDate(a.commissioned_on)],
      [t("svc.f.warrantyUntil"), a.warranty_until && formatDate(a.warranty_until)],
      [t("svc.f.notes"), a.notes && prose(a.notes)],
      [t("svc.f.registered"), a.created_at && `${formatDate(a.created_at)}${a.created_by ? ` · ${a.created_by}` : ""}`],
      // The model version the location was last confirmed on: the registration's, or a later explicit confirmation.
      [t("svc.field.confirmed_version"), a.confirmed_version ? `v${a.confirmed_version.number}` : null],
      [t("svc.f.replaces"), short(a.replaces)],
      [t("svc.f.replacedBy"), short(a.replaced_by)],
      [t("svc.f.retired"), a.retired_at && formatDate(a.retired_at)],
    ]),
  );
  const show = show3D(c, a);
  if (show) out.push(show);
  const where = confirmLocationSection(a, live);
  if (where) out.push(where);
  out.push(assetPlansSection(c, a, people, live));

  const orders = (a.orders ?? []).map((o) => row(orderLink(c.base, o), t(`svc.kind.${o.kind}`), orderBadge(o), nowrap(o.assignee?.username ?? t("svc.unassigned")), o.due_date ? nowrap(formatDate(o.due_date)) : "—"));
  const orderSection = section(t("svc.tab.orders"), "asset-orders", table([t("svc.f.order"), t("svc.f.kind"), t("svc.f.status"), t("svc.f.assignee"), t("svc.f.due")], orders, t("svc.empty.assetOrders"), "asset-order-table"));
  if (!retired) {
    const f = orderFields(people, {}, { kind: "choose" });
    let made = "";
    const form = draftForm("new-order-form", t("svc.createOrder"), f.nodes, (b, err) => {
      const v = f.value();
      return live.act(
        b,
        err,
        async () => {
          made = (await service.createOrder(c.project.id, { ...v, asset_id: a.id, kind: f.kind(), title: v.title! })).id;
        },
        () => c.navigate(`${c.base}/orders/${made}`),
      );
    });
    orderSection.append(fold(t("svc.newOrder"), "new-order", form));
  }
  out.push(orderSection);

  const records = a.history as CompletionRecord[];
  out.push(section(t("svc.serviceHistory"), "asset-records", ...(records.length ? records.map((r) => recordCard(r, { href: `${c.base}/history/${r.id}` })) : [el("p", t("svc.empty.records"), "muted")])));

  if (!retired) {
    const f = assetFields(people, a);
    const edit = draftForm("asset-edit", t("svc.save"), [...f.nodes, el("p", t("svc.condition.note"), "muted small")], (b, err) => {
      const changed = changedFields({ ...a, responsible_id: a.responsible?.id ?? null }, f.value());
      if (!Object.keys(changed).length) {
        err.textContent = t("svc.nothingChanged");
        return;
      }
      return live.act(b, err, () => service.updateAsset(a.id, version, changed));
    });
    out.push(fold(t("svc.editAsset"), "edit-asset", edit));

    const n = assetFields(people, { name: a.name, criticality: a.criticality, responsible: a.responsible });
    const why = textArea("", { required: true, max: 2000 });
    let next = "";
    const replace = draftForm("asset-replace", t("svc.replace"), [el("p", t("svc.replace.note"), "muted small"), labelled(t("svc.replace.reason"), why), ...n.nodes], (b, err) =>
      live.act(
        b,
        err,
        async () => {
          next = (await service.replaceAsset(a.id, version, why.value.trim(), n.value())).id;
        },
        () => c.navigate(`${c.base}/assets/${next}`),
      ),
    );
    out.push(fold(t("svc.replaceAsset"), "replace-asset", replace));

    const reason = textArea("", { required: true, max: 2000 });
    const retire = draftForm("asset-retire", t("svc.retire"), [el("p", t("svc.retire.note"), "muted small"), labelled(t("svc.retire.reason"), reason)], (b, err) =>
      live.act(b, err, () => service.retireAsset(a.id, version, reason.value.trim())),
    );
    out.push(fold(t("svc.retireAsset"), "retire-asset", retire));
  }
  out.push(fold(t("svc.changeHistory"), "asset-events", eventList(a.events ?? [])));
  return out;
}

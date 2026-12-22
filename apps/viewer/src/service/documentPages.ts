/**
 * Service documents (v0.6.0 CP3.1, ADR-007): the library, search, upload and review, equipment types, and the
 * document panels of assets, work orders and the 3D property panel.
 *
 * Owners and facility managers import PDFs, check them, link them to what they apply to and publish them. A service
 * technician sees the published documents for their unfinished work only. The server scopes every answer; the
 * pages show what was sent. Text from PDFs and from people is shown with textContent only; search snippets are split
 * at the server's markers and highlighted with <mark>. PDFs open in the browser's own viewer, through the API.
 */
import { ApiError } from "../api/client";
import {
  type Audience,
  CATEGORIES,
  type Category,
  type DocDetail,
  type DocEvent,
  type DocItem,
  type DocLink,
  type DocMeta,
  type DocSummary,
  documents,
  type EquipmentType,
  type EquipmentTypeDetail,
  LANGUAGES,
  type Language,
  type LinkKind,
  type NewMeta,
  PENDING,
  PUBLISHABLE,
  type Revision,
  type SearchResult,
  sizeText,
  snippetParts,
  type SystemTag,
  TAGS,
} from "../api/documents";
import type { Asset, WorkOrder } from "../api/service";
import { service } from "../api/service";
import { type Key, t, tv } from "../i18n";
import { formatDate } from "../tasks/model";
import { button, el, errorLine, labelled, link, message, select } from "../ui/dom";
import { askThen, checkbox, draftForm, textArea, textInput } from "./forms";
import { type Live, livePage } from "./page";
import type { Ctx } from "./pages";
import { dateTime, facts, fold, row, section, table } from "./views";

const MAX_LIST = 200;

// --- small pieces ---------------------------------------------------------------------------------------------------

function badge(text: string, value: string, testid: string): HTMLElement {
  const b = el("span", text, `svc-badge doc-${value}`);
  b.dataset.testid = testid;
  b.dataset.value = value;
  return b;
}

export const reviewBadge = (s: Revision["review_state"]) => badge(tv("doc.review.", s), s, "doc-review");
export const extractionBadge = (s: Revision["extraction_state"]) => badge(tv("doc.extract.", s), s, "doc-extraction");
const categoryText = (c: Category) => tv("doc.cat.", c);
const docHref = (c: Ctx, id: string) => `${c.base}/documents/${id}`;

/** "4 pages, all with text" / "2 pages, no searchable text (scanned)". */
function textQuality(r: Revision): string {
  if (r.page_count === null) return t(`doc.extract.${r.extraction_state}`);
  const n = r.page_count;
  const withText = r.pages_with_text ?? 0;
  if (r.extraction_state === "no_text") return t("doc.quality.none", { n });
  if (n === 1 && withText === 1) return t("doc.quality.one");
  if (withText === n) return t("doc.quality.all", { n });
  return t("doc.quality.some", { n, k: withText });
}

/** Open (the browser's PDF viewer, in a new tab) and download links. `page` opens at that page. */
function fileLinks(r: Revision, page?: number): HTMLElement {
  const wrap = el("span", undefined, "doc-files");
  if (r.extraction_state === "failed" || r.extraction_state === "unsupported") return wrap;
  const open = el("a", page ? t("doc.openAt", { page }) : t("doc.open"), "btn small");
  open.href = documents.fileUrl(r.id, { page });
  open.target = "_blank";
  open.rel = "noopener noreferrer";
  open.dataset.testid = "doc-open";
  const down = el("a", t("doc.download"), "btn small");
  down.href = documents.fileUrl(r.id, { download: true });
  down.rel = "noopener noreferrer";
  down.dataset.testid = "doc-download";
  wrap.append(open, " ", down);
  return wrap;
}

function linkText(l: DocLink): string {
  if (l.kind === "project") return t("doc.link.project");
  if (l.kind === "work_order") return `WO-${l.number} ${l.title ?? ""}`.trim();
  return `${l.code} · ${l.name}`;
}

function linkNode(c: Ctx, l: DocLink): HTMLElement {
  const label = `${t(`doc.kind.${l.kind}`)}: ${linkText(l)}`;
  if (!c.manager || !l.id) return el("span", label);
  const href = l.kind === "asset" ? `${c.base}/assets/${l.id}` : l.kind === "work_order" ? `${c.base}/orders/${l.id}` : `${c.base}/types/${l.id}`;
  return link(label, href);
}

function linksCell(c: Ctx, links: DocLink[]): HTMLElement {
  const span = el("span", undefined, "small");
  links.slice(0, 3).forEach((l, i) => span.append(...(i ? [", "] : []), linkNode(c, l)));
  if (links.length > 3) span.append(` ${t("doc.more", { n: links.length - 3 })}`);
  if (!links.length) span.append(el("span", t("doc.noLinks"), "muted"));
  return span;
}

// --- search ---------------------------------------------------------------------------------------------------------

/** A search box and its results. Results open the PDF at the page or show the page's text. */
export function searchBox(c: Ctx, opts: { asset?: string } = {}): HTMLElement {
  const wrap = el("section", undefined, "svc-section doc-search");
  wrap.dataset.testid = "doc-search";
  const q = textInput("", { max: 200, placeholder: t("doc.search.placeholder") });
  q.type = "search";
  q.setAttribute("aria-label", t("doc.search.label"));
  const go = el("button", t("doc.search.go"), "btn primary");
  go.type = "submit";
  const form = el("form", undefined, "filters");
  form.setAttribute("role", "search");
  form.append(q, go);
  const out = el("div");
  out.setAttribute("aria-live", "polite");
  const err = errorLine();
  let page = 1;
  const run = async () => {
    if (!q.value.trim()) return;
    go.disabled = true;
    err.textContent = "";
    try {
      const r = await documents.search(c.project.id, q.value.trim(), page, opts.asset ? { asset: opts.asset } : {});
      out.replaceChildren(...searchResults(c, r, (p) => ((page = p), void run())));
    } catch (e) {
      err.textContent = message(e);
    } finally {
      go.disabled = false;
    }
  };
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    page = 1;
    void run();
  });
  wrap.append(el("h3", t("doc.search.title")), form, err, out);
  return wrap;
}

function searchResults(c: Ctx, r: SearchResult, go: (page: number) => void): HTMLElement[] {
  const out: HTMLElement[] = [];
  if (r.documents.length) {
    const ul = el("ul", undefined, "doc-meta-hits");
    ul.dataset.testid = "doc-meta-hits";
    for (const d of r.documents) {
      const li = el("li");
      li.append(link(d.title, docHref(c, d.id)), el("span", ` · ${categoryText(d.category)}`, "muted small"));
      ul.append(li);
    }
    out.push(el("h4", t("doc.search.byName")), ul);
  }
  const count = el("p", t("doc.search.count", { n: r.count }), "muted small");
  count.dataset.testid = "doc-hit-count";
  out.push(count);
  const ol = el("ol", undefined, "doc-hits");
  ol.dataset.testid = "doc-hits";
  for (const h of r.results) {
    const li = el("li", undefined, "doc-hit");
    const head = el("div", undefined, "doc-hit-head");
    const where = h.label && h.label !== String(h.page) ? t("doc.pageLabelled", { label: h.label, n: h.page }) : t("doc.page", { n: h.page });
    head.append(link(h.title, docHref(c, h.document), "strong"), el("span", ` · ${where}`, "muted small"));
    const snip = el("p", undefined, "doc-snippet");
    for (const part of snippetParts(h.snippet, r.markers)) snip.append(part.hit ? el("mark", part.text) : part.text);
    const text = el("div");
    const actions = el("div", undefined, "card-actions");
    const open = el("a", t("doc.openAt", { page: h.page }), "btn small");
    open.href = documents.fileUrl(h.revision, { page: h.page });
    open.target = "_blank";
    open.rel = "noopener noreferrer";
    actions.append(open, button(t("doc.showText"), async () => text.replaceChildren(await pageText(h.revision, h.page)), "btn small"));
    li.append(head, snip, actions, text);
    ol.append(li);
  }
  out.push(ol);
  if (r.page > 1 || r.has_more) {
    const p = el("div", undefined, "pager");
    if (r.page > 1) p.append(button(t("svc.previous"), () => go(r.page - 1), "btn small"));
    if (r.has_more) p.append(button(t("svc.next"), () => go(r.page + 1), "btn small"));
    out.push(p);
  }
  out.push(el("p", t("doc.search.note"), "muted small"));
  return out;
}

/** The extracted text of one page, as the search sees it. */
async function pageText(revisionId: string, page: number): Promise<HTMLElement> {
  const box = el("div", undefined, "doc-page-text");
  box.dataset.testid = "doc-page-text";
  try {
    const r = await documents.pages(revisionId, page);
    const p = r.pages[0];
    if (!p) box.append(el("p", t("doc.noPage"), "muted"));
    else if (!p.text) box.append(el("p", t("doc.pageNoText"), "muted"));
    else box.append(el("pre", p.text, "doc-text"));
  } catch (e) {
    box.append(el("p", message(e), "form-error"));
  }
  return box;
}

// --- the library ----------------------------------------------------------------------------------------------------

const STATES: [string, Key][] = [["", "doc.state.all"], ["published", "doc.state.published"], ["unpublished", "doc.state.unpublished"], ["in_review", "doc.state.in_review"], ["draft", "doc.state.draft"], ["attention", "doc.state.attention"]];

export async function libraryPage(root: HTMLElement, c: Ctx, filter: string | null): Promise<() => void> {
  if (!c.manager) return technicianLibrary(root, c);
  const state = select<string>(STATES.map(([v, k]) => [v, t(k)]), STATES.some(([v]) => v === filter) ? (filter ?? "") : "");
  state.setAttribute("aria-label", t("doc.f.state"));
  const category = select<string>([["", t("doc.cat.all")], ...CATEGORIES.map((v): [string, string] => [v, categoryText(v)])], "");
  category.setAttribute("aria-label", t("doc.f.category"));
  const archived = select<string>([["active", t("doc.status.active")], ["archived", t("doc.status.archived")], ["all", t("doc.status.all")]], "active");
  archived.setAttribute("aria-label", t("doc.f.status"));
  const q = textInput("", { max: 200, placeholder: t("doc.titleFilter") });
  q.setAttribute("aria-label", t("doc.titleFilter"));
  let page = 1;
  const filters = el("form", undefined, "filters");
  filters.append(state, category, archived, q);
  const list = el("div");
  const top = el("div");
  root.replaceChildren(top, searchBox(c), filters, list);
  let shown: Live | null = null;
  const stop = await livePage(
    c.ws,
    list,
    async () => {
      const [docs, summary] = await Promise.all([
        documents.list(c.project.id, { state: state.value || undefined, category: category.value || undefined, status: archived.value, q: q.value.trim() || undefined, page: String(page) }),
        documents.summary(c.project.id),
      ]);
      return { docs, summary };
    },
    ({ docs, summary }, live) => {
      shown = live;
      top.replaceChildren(libraryHead(c, summary));
      const rows = docs.results.map((d) => libraryRow(c, d));
      const out = [table([t("doc.f.title"), t("doc.f.category"), t("doc.f.audience"), t("doc.f.current"), t("doc.f.pending"), t("doc.f.links")], rows, t("doc.empty.library"), "doc-table")];
      if (docs.next || docs.previous) {
        const p = el("div", undefined, "pager");
        p.append(el("span", t("svc.total", { n: docs.count }), "muted small"));
        if (docs.previous) p.append(button(t("svc.previous"), () => ((page -= 1), void live.reload()), "btn small"));
        if (docs.next) p.append(button(t("svc.next"), () => ((page += 1), void live.reload()), "btn small"));
        out.push(p);
      }
      return out;
    },
  );
  // The list loads with the current filter values; before its first answer there is nothing to redraw, and the
  // next refresh (or the retry button) loads with the new values anyway.
  const refilter = () => {
    page = 1;
    void shown?.reload();
  };
  for (const s of [state, category, archived]) s.addEventListener("change", refilter);
  filters.addEventListener("submit", (e) => {
    e.preventDefault();
    refilter();
  });
  return stop;
}

function libraryHead(c: Ctx, s: DocSummary): HTMLElement {
  const wrap = el("div", undefined, "doc-library-head");
  wrap.dataset.testid = "doc-summary";
  const cards = el("div", undefined, "summary-cards");
  const card = (key: Key, n: number, hash: string, testid: string, alert = false) => {
    const a = link("", hash, `summary-card${alert && n ? " alert" : ""}`);
    a.dataset.testid = testid;
    a.append(el("div", String(n), "value"), el("div", t(key), "label"));
    cards.append(a);
  };
  card("doc.sum.published", s.published, `${c.base}/documents/published`, "doc-sum-published");
  card("doc.sum.review", s.in_review, `${c.base}/documents/in_review`, "doc-sum-review");
  card("doc.sum.drafts", s.drafts, `${c.base}/documents/draft`, "doc-sum-drafts");
  card("doc.sum.attention", s.failed, `${c.base}/documents/attention`, "doc-sum-attention", true);
  const usage = el("p", t("doc.usage", { used: sizeText(s.used_bytes), quota: sizeText(s.quota_bytes), max: sizeText(s.max_upload_bytes) }), "muted small");
  usage.dataset.testid = "doc-usage";
  const actions = el("div", undefined, "card-actions");
  actions.append(link(t("doc.upload"), `${c.base}/documents/upload`, "btn primary"), link(t("doc.tab.types"), `${c.base}/types`, "btn"));
  if (s.processing) actions.append(el("span", t("doc.processing", { n: s.processing }), "muted small"));
  wrap.append(cards, usage, actions);
  return wrap;
}

function libraryRow(c: Ctx, d: DocItem): HTMLTableRowElement {
  const title = el("span");
  title.append(link(d.title, docHref(c, d.id)));
  if (d.status === "archived") title.append(" ", badge(t("doc.status.archived"), "archived", "doc-archived"));
  const cur = d.current_revision;
  const current = cur ? el("span", `${t("doc.rev", { n: cur.number })} · ${textQuality(cur)}`, "small") : el("span", t("doc.notPublished"), "muted small");
  const p = d.pending_revision;
  const pending = el("span");
  if (p) pending.append(`${t("doc.rev", { n: p.number })} `, reviewBadge(p.review_state), " ", extractionBadge(p.extraction_state));
  const tr = row(title, categoryText(d.category), t(`doc.aud.${d.audience}`), current, p ? pending : "—", linksCell(c, d.links));
  tr.dataset.docId = d.id;
  return tr;
}

/** A technician's documents: what is published for their unfinished work, and search. */
async function technicianLibrary(root: HTMLElement, c: Ctx): Promise<() => void> {
  const list = el("div");
  root.replaceChildren(el("p", t("doc.tech.note"), "muted"), searchBox(c), list);
  return livePage(
    c.ws,
    list,
    () => documents.list(c.project.id, { page: "1" }),
    (docs) => [
      table(
        [t("doc.f.title"), t("doc.f.category"), t("doc.f.forWork"), ""],
        docs.results.map((d) => {
          const tr = row(link(d.title, docHref(c, d.id)), categoryText(d.category), linksCell(c, d.links), d.current_revision ? fileLinks(d.current_revision) : "—");
          tr.dataset.docId = d.id;
          return tr;
        }),
        t("doc.empty.tech"),
        "doc-table",
      ),
    ],
  );
}

// --- upload ---------------------------------------------------------------------------------------------------------

interface MetaFields {
  nodes: HTMLElement[];
  value: () => NewMeta;
}

function metaFields(m: Partial<Revision> = {}, opts: { revision?: boolean } = {}): MetaFields {
  const title = textInput(m.title ?? "", { required: !opts.revision, max: 200 });
  const category = select<Category>(CATEGORIES.map((v) => [v, categoryText(v)]), m.category ?? "manual");
  const language = select<Language>(LANGUAGES.map((v) => [v, t(`doc.lang.${v}`)]), m.language ?? "fi");
  const audience = select<Audience>([["managers", t("doc.aud.managers")], ["technicians", t("doc.aud.technicians")]], m.audience ?? "managers");
  const tag = select<SystemTag>(TAGS.map((v) => [v, t(`doc.tag.${v || "none"}`)]), m.system_tag ?? "");
  const issuer = textInput(m.issuer ?? "", { max: 200 });
  const originalTitle = textInput(m.original_title ?? "", { max: 300 });
  const reference = textInput(m.original_reference ?? "", { max: 120, placeholder: "Rev. C" });
  const issued = el("input");
  issued.type = "date";
  issued.value = m.issued_on ?? "";
  const source = textInput(m.source_reference ?? "", { max: 500 });
  const packageNote = el("p", t("doc.package.note"), "muted small");
  const sync = () => {
    if (category.value === "om_package") audience.value = "managers";
    audience.disabled = category.value === "om_package";
  };
  category.addEventListener("change", sync);
  sync();
  return {
    nodes: [
      labelled(t("doc.f.title"), title),
      labelled(t("doc.f.category"), category),
      packageNote,
      labelled(t("doc.f.language"), language),
      labelled(t("doc.f.audience"), audience),
      el("p", t("doc.audience.note"), "muted small"),
      labelled(t("doc.f.tag"), tag),
      labelled(t("doc.f.issuer"), issuer),
      labelled(t("doc.f.originalTitle"), originalTitle),
      labelled(t("doc.f.reference"), reference),
      labelled(t("doc.f.issuedOn"), issued),
      labelled(t("doc.f.source"), source),
    ],
    value: () => ({
      title: title.value.trim(),
      category: category.value as Category,
      language: language.value as Language,
      audience: audience.value as Audience,
      system_tag: tag.value as SystemTag,
      issuer: issuer.value.trim(),
      original_title: originalTitle.value.trim(),
      original_reference: reference.value.trim(),
      issued_on: issued.value || null,
      source_reference: source.value.trim(),
    }),
  };
}

function pdfInput(): HTMLInputElement {
  const f = el("input");
  f.type = "file";
  f.accept = "application/pdf,.pdf";
  f.required = true;
  f.dataset.testid = "doc-file";
  return f;
}

async function readPdf(input: HTMLInputElement, maxBytes: number): Promise<{ bytes: Uint8Array; name: string }> {
  const file = input.files?.[0];
  if (!file) throw new Error(t("doc.chooseFile"));
  if (file.size > maxBytes) throw new Error(t("doc.tooLarge", { max: sizeText(maxBytes) }));
  return { bytes: new Uint8Array(await file.arrayBuffer()), name: file.name };
}

export async function uploadPage(root: HTMLElement, c: Ctx): Promise<() => void> {
  let summary: DocSummary | null = null;
  try {
    summary = await documents.summary(c.project.id);
  } catch {
    // the upload itself reports what is wrong
  }
  const file = pdfInput();
  const meta = metaFields();
  const form = draftForm("doc-upload-form", t("doc.uploadSubmit"), [labelled(t("doc.f.file"), file), ...meta.nodes, el("p", t("doc.upload.note"), "muted small")], async (b, err) => {
    b.disabled = true;
    err.textContent = "";
    try {
      const { bytes, name } = await readPdf(file, summary?.max_upload_bytes ?? 100 * 1024 * 1024);
      const d = await documents.upload(c.project.id, bytes, name, meta.value());
      await c.ws.changed();
      c.navigate(docHref(c, d.id));
    } catch (e) {
      err.textContent = message(e);
    } finally {
      b.disabled = false;
    }
  });
  root.replaceChildren(link(t("doc.back"), `${c.base}/documents`, "small"), el("h3", t("doc.upload")), form);
  return () => undefined;
}

// --- one document ---------------------------------------------------------------------------------------------------

interface Targets {
  types: EquipmentType[];
  assets: Asset[];
  orders: WorkOrder[];
}

interface DocData {
  doc: DocDetail;
  events: DocEvent[];
  targets: Targets | null;
}

export async function documentPage(root: HTMLElement, c: Ctx, id: string): Promise<() => void> {
  return livePage(
    c.ws,
    root,
    async (): Promise<DocData> => {
      const doc = await documents.get(id);
      if (!c.manager) return { doc, events: [], targets: null };
      const [history, types, assets, orders] = await Promise.all([
        documents.history(id),
        documents.types(c.project.id),
        service.assets(c.project.id, { page_size: String(MAX_LIST) }),
        service.orders(c.project.id, { active: "1", page_size: String(MAX_LIST) }),
      ]);
      return { doc, events: history.events, targets: { types: types.equipment_types, assets: assets.results, orders: orders.results } };
    },
    (d, live) => (c.manager ? managerDocument(c, d, live) : technicianDocument(c, d.doc)),
  );
}

function docHead(c: Ctx, d: DocDetail): HTMLElement[] {
  const head = el("div", undefined, "svc-head");
  head.dataset.testid = "doc-head";
  head.append(el("h3", d.title));
  if (d.status === "archived") head.append(badge(t("doc.status.archived"), "archived", "doc-archived"));
  else if (!d.current_revision) head.append(badge(t("doc.notPublished"), "unpublished", "doc-unpublished"));
  return [
    link(t("doc.back"), `${c.base}/documents`, "small"),
    head,
    facts([
      [t("doc.f.category"), categoryText(d.category)],
      [t("doc.f.language"), t(`doc.lang.${d.language}`)],
      [t("doc.f.audience"), c.manager ? t(`doc.aud.${d.audience}`) : null],
      [t("doc.f.tag"), d.system_tag ? t(`doc.tag.${d.system_tag}`) : null],
      [t("doc.f.issuer"), d.issuer],
    ]),
  ];
}

function currentSection(d: DocDetail): HTMLElement {
  const r = d.current_revision;
  if (!r) return section(t("doc.current"), "doc-current", el("p", t(d.status === "archived" ? "doc.archivedNote" : "doc.noCurrent"), "muted"));
  const text = el("div");
  let next = 1;
  const more = button(t("doc.showText"), async () => {
    const res = await documents.pages(r.id, next);
    for (const p of res.pages) {
      const h = el("h4", p.label && p.label !== String(p.page) ? t("doc.pageLabelled", { label: p.label, n: p.page }) : t("doc.page", { n: p.page }));
      text.append(h, p.text ? el("pre", p.text, "doc-text") : el("p", t("doc.pageNoText"), "muted small"));
    }
    next = (res.pages.at(-1)?.page ?? next) + 1;
    more.textContent = t("doc.moreText");
    more.hidden = !res.page_count || next > res.page_count;
  }, "btn small");
  more.dataset.testid = "doc-show-text";
  const s = section(
    t("doc.current"),
    "doc-current",
    facts([
      [t("doc.f.revision"), t("doc.rev", { n: r.number })],
      [t("doc.f.reference"), r.original_reference],
      [t("doc.f.originalTitle"), r.original_title],
      [t("doc.f.issuedOn"), r.issued_on && formatDate(r.issued_on)],
      [t("doc.f.published"), r.published_at && `${formatDate(r.published_at)}${r.decided_by ? ` · ${r.decided_by}` : ""}`],
      [t("doc.f.pages"), textQuality(r)],
      [t("doc.f.size"), sizeText(r.size_bytes)],
    ]),
    fileLinks(r),
  );
  if (r.extraction_state === "no_text") s.append(el("p", t("doc.scannedNote"), "task-warning small"));
  s.append(more, text);
  return s;
}

function technicianDocument(c: Ctx, d: DocDetail): HTMLElement[] {
  const out = docHead(c, d);
  out.push(currentSection(d));
  if (d.links.length) {
    const ul = el("ul", undefined, "small");
    for (const l of d.links) ul.append(Object.assign(el("li"), { textContent: `${t(`doc.kind.${l.kind}`)}: ${linkText(l)}` }));
    out.push(section(t("doc.forWork"), "doc-links", ul));
  }
  return out;
}

function managerDocument(c: Ctx, data: DocData, live: Live): HTMLElement[] {
  const d = data.doc;
  const active = d.status === "active";
  const out = docHead(c, d);
  if (d.pending_revision) out.push(pendingSection(d, d.pending_revision, live));
  out.push(currentSection(d));
  out.push(linksSection(c, d, data.targets!, live));
  if (d.warranty_of?.length) {
    const ul = el("ul", undefined, "small");
    for (const a of d.warranty_of) {
      const li = el("li");
      li.append(link(`${a.code} · ${a.name}`, `${c.base}/assets/${a.id}`));
      ul.append(li);
    }
    out.push(section(t("doc.warrantyOf"), "doc-warranty-of", ul));
  }
  if (active && !d.pending_revision) out.push(newRevisionFold(d, live));
  if (active) out.push(correctFold(d, live));
  if (active && d.current_revision)
    out.push(askThen(t("doc.withdraw"), t("doc.withdraw.ask"), { testid: "doc-withdraw", required: true, cls: "btn danger" }, (b, err, reason) => live.act(b, err, () => documents.withdraw(d.id, d.row_version!, reason))));
  if (active)
    out.push(askThen(t("doc.archive"), t("doc.archive.ask"), { testid: "doc-archive", required: true, cls: "btn danger" }, (b, err, reason) => live.act(b, err, () => documents.archive(d.id, d.row_version!, reason))));
  out.push(revisionsSection(d));
  out.push(fold(t("doc.history"), "doc-history", eventItems(data.events)));
  return out;
}

/** The unpublished revision: its file's state, its details while a draft, and the review actions. */
function pendingSection(d: DocDetail, r: Revision, live: Live): HTMLElement {
  const s = section(t("doc.pending", { n: r.number }), "doc-pending");
  const state = el("p", undefined, "small");
  state.append(reviewBadge(r.review_state), " ", extractionBadge(r.extraction_state));
  if (r.page_count !== null) state.append(` · ${textQuality(r)}`);
  s.append(state);
  if (PENDING.includes(r.extraction_state)) s.append(el("p", t("doc.reading"), "muted small"));
  if (r.extraction_detail) {
    const why = el("p", r.extraction_detail, "task-warning");
    why.dataset.testid = "doc-extraction-detail";
    s.append(why);
  }
  s.append(
    facts([
      [t("doc.f.file"), r.original_filename && `${r.original_filename} · ${sizeText(r.size_bytes)}`],
      [t("doc.f.uploaded"), r.uploaded_at && `${dateTime(r.uploaded_at)} · ${r.uploaded_by}`],
      [t("doc.f.submitted"), r.submitted_at && dateTime(r.submitted_at)],
    ]),
    fileLinks(r),
  );
  const err = el("p", undefined, "form-error");
  err.setAttribute("role", "alert");
  const actions = el("div", undefined, "card-actions");
  const version = r.row_version!;
  if (r.extraction_state === "failed" && r.extraction_code !== "cancelled") {
    const retry = button(t("doc.retry"), () => live.act(retry, err, () => documents.act(r.id, "retry", version)), "btn");
    actions.append(retry);
  }
  if (r.review_state === "draft" && r.extraction_state !== "failed" && r.extraction_state !== "unsupported") {
    const submit = button(t("doc.submit"), () => live.act(submit, err, () => documents.act(r.id, "submit", version)), "btn");
    submit.dataset.testid = "doc-submit";
    actions.append(submit);
  }
  s.append(actions, err);
  if (PUBLISHABLE.includes(r.extraction_state)) s.append(publishFold(d, r, live));
  else if (!PENDING.includes(r.extraction_state)) s.append(el("p", t("doc.cannotPublish"), "muted small"));
  if (r.review_state === "draft") {
    const f = metaFields(r, { revision: true });
    s.append(
      fold(
        t("doc.editDraft"),
        "doc-edit-draft",
        draftForm("doc-edit-form", t("svc.save"), f.nodes, (b, e) => live.act(b, e, () => documents.editRevision(r.id, version, f.value()))),
      ),
    );
    s.append(askThen(t("doc.discard"), t("doc.discard.ask"), { testid: "doc-discard", required: true, cls: "btn danger" }, (b, e, reason) => live.act(b, e, () => documents.act(r.id, "discard", version, { reason }))));
  } else if (r.review_state === "in_review") {
    s.append(askThen(t("doc.reject"), t("doc.reject.ask"), { testid: "doc-reject", required: true, cls: "btn danger" }, (b, e, reason) => live.act(b, e, () => documents.act(r.id, "reject", version, { reason }))));
  }
  return s;
}

/** Publication: the person confirms what the document applies to, and that a new revision is the same product. */
function publishFold(d: DocDetail, r: Revision, live: Live): HTMLElement {
  const had = (d.revisions ?? []).some((x) => ["published", "superseded", "withdrawn"].includes(x.review_state));
  const linked = el("ul", undefined, "small");
  for (const l of d.links) linked.append(Object.assign(el("li"), { textContent: `${t(`doc.kind.${l.kind}`)}: ${linkText(l)}` }));
  const applies = checkbox(t("doc.publish.applies"), false);
  applies.input.dataset.testid = "doc-applies";
  const same = checkbox(t("doc.publish.same"), false);
  same.input.dataset.testid = "doc-same-product";
  const reason = textArea("", { max: 2000 });
  const fields: HTMLElement[] = [el("p", t("doc.publish.note"), "muted small")];
  if (d.links.length) fields.push(el("p", t("doc.publish.linkedTo"), "small strong"), linked, applies.label);
  else fields.push(el("p", t("doc.publish.noLinks"), "task-warning"));
  if (had) fields.push(same.label);
  fields.push(labelled(t("doc.publish.reason"), reason));
  if (r.extraction_state === "no_text") fields.push(el("p", t("doc.scannedNote"), "task-warning small"));
  const form = draftForm("doc-publish-form", t("doc.publish"), fields, (b, err) => {
    if (!applies.input.checked) {
      err.textContent = t("doc.publish.confirmFirst");
      return;
    }
    if (had && !same.input.checked) {
      err.textContent = t("doc.publish.sameFirst");
      return;
    }
    return live.act(b, err, () => documents.act(r.id, "publish", r.row_version!, { applies: true, same_product: had, reason: reason.value.trim() }));
  });
  const f = fold(t("doc.publish"), "doc-publish", form);
  f.open = r.review_state === "in_review";
  return f;
}

function linksSection(c: Ctx, d: DocDetail, targets: Targets, live: Live): HTMLElement {
  const published = !!d.current_revision;
  const rows = d.links.map((l) => {
    const remove = askThen(t("doc.unlink"), t(published ? "doc.unlink.askPublished" : "doc.unlink.ask"), { testid: "doc-unlink", required: published, cls: "btn small" }, (b, err, reason) => live.act(b, err, () => documents.unlink(l.link_id!, d.row_version!, reason)));
    const tr = row(linkNode(c, l), l.created_by ? `${l.created_by}${l.created_at ? ` · ${formatDate(l.created_at)}` : ""}` : "—", d.status === "active" ? remove : "—");
    tr.dataset.linkKind = l.kind;
    return tr;
  });
  const s = section(t("doc.links"), "doc-links", el("p", t("doc.links.note"), "muted small"), table([t("doc.f.target"), t("doc.f.linkedBy"), ""], rows, t("doc.noLinks"), "doc-link-table"));
  if (d.status !== "active") return s;
  const kind = select<LinkKind>([["asset", t("doc.kind.asset")], ["equipment_type", t("doc.kind.equipment_type")], ["work_order", t("doc.kind.work_order")], ["project", t("doc.kind.project")]], "asset");
  kind.setAttribute("aria-label", t("doc.f.linkKind"));
  const target = el("select");
  target.setAttribute("aria-label", t("doc.f.target"));
  target.dataset.testid = "doc-link-target";
  const fill = () => {
    const opts: [string, string][] =
      kind.value === "asset"
        ? targets.assets.filter((a) => a.status !== "retired").map((a) => [a.id, `${a.code} · ${a.name}`])
        : kind.value === "equipment_type"
          ? targets.types.map((x) => [x.id, `${x.code} · ${x.name}`])
          : kind.value === "work_order"
            ? targets.orders.map((o) => [o.id, `WO-${o.number} ${o.title}`])
            : [["", t("doc.link.project")]];
    target.replaceChildren(...opts.map(([v, label]) => Object.assign(el("option", label), { value: v })));
  };
  kind.addEventListener("change", fill);
  fill();
  const applies = checkbox(t("doc.link.applies"), false);
  const reason = textArea("", { max: 2000 });
  const fields: HTMLElement[] = [labelled(t("doc.f.linkKind"), kind), labelled(t("doc.f.target"), target)];
  if (published) fields.push(el("p", t("doc.link.widens"), "task-warning small"), applies.label, labelled(t("doc.link.reason"), reason));
  s.append(
    fold(
      t("doc.addLink"),
      "doc-add-link",
      draftForm("doc-link-form", t("doc.addLink"), fields, (b, err) => {
        const k = kind.value as LinkKind;
        if (k !== "project" && !target.value) {
          err.textContent = t("doc.link.choose");
          return;
        }
        return live.act(b, err, () => documents.link(d.id, d.row_version!, k === "project" ? { kind: k } : { kind: k, id: target.value }, applies.input.checked, reason.value.trim()));
      }),
    ),
  );
  return s;
}

function newRevisionFold(d: DocDetail, live: Live): HTMLElement {
  const file = pdfInput();
  const reference = textInput("", { max: 120, placeholder: "Rev. C" });
  const issued = el("input");
  issued.type = "date";
  const form = draftForm("doc-revision-form", t("doc.uploadRevision"), [el("p", t("doc.revision.note"), "muted small"), labelled(t("doc.f.file"), file), labelled(t("doc.f.reference"), reference), labelled(t("doc.f.issuedOn"), issued)], (b, err) =>
    live.act(b, err, async () => {
      const { bytes, name } = await readPdf(file, 100 * 1024 * 1024);
      await documents.uploadRevision(d.id, d.row_version!, bytes, name, { original_reference: reference.value.trim(), issued_on: issued.value || null });
    }),
  );
  return fold(t("doc.newRevision"), "doc-new-revision", form);
}

function correctFold(d: DocDetail, live: Live): HTMLElement {
  const title = textInput(d.title, { required: true, max: 200 });
  const category = select<Category>(CATEGORIES.map((v) => [v, categoryText(v)]), d.category);
  const language = select<Language>(LANGUAGES.map((v) => [v, t(`doc.lang.${v}`)]), d.language);
  const audience = select<Audience>([["managers", t("doc.aud.managers")], ["technicians", t("doc.aud.technicians")]], d.audience);
  const tag = select<SystemTag>(TAGS.map((v) => [v, t(`doc.tag.${v || "none"}`)]), d.system_tag);
  const issuer = textInput(d.issuer, { max: 200 });
  const reason = textArea("", { required: true, max: 2000 });
  const applies = checkbox(t("doc.correct.applies"), false);
  const form = draftForm(
    "doc-correct-form",
    t("doc.correct"),
    [el("p", t("doc.correct.note"), "muted small"), labelled(t("doc.f.title"), title), labelled(t("doc.f.category"), category), labelled(t("doc.f.language"), language), labelled(t("doc.f.audience"), audience), applies.label, labelled(t("doc.f.tag"), tag), labelled(t("doc.f.issuer"), issuer), labelled(t("doc.correct.reason"), reason)],
    (b, err) => {
      const now: DocMeta = { title: title.value.trim(), category: category.value as Category, language: language.value as Language, audience: audience.value as Audience, system_tag: tag.value as SystemTag, issuer: issuer.value.trim() };
      const changed = Object.fromEntries(Object.entries(now).filter(([k, v]) => d[k as keyof DocMeta] !== v)) as Partial<DocMeta>;
      if (!Object.keys(changed).length) {
        err.textContent = t("svc.nothingChanged");
        return;
      }
      return live.act(b, err, () => documents.correct(d.id, d.row_version!, changed, reason.value.trim(), applies.input.checked));
    },
  );
  return fold(t("doc.correctTitle"), "doc-correct", form);
}

function revisionsSection(d: DocDetail): HTMLElement {
  const rows = (d.revisions ?? []).map((r) => {
    const ended = r.end_reason || r.decision_reason;
    const tr = row(
      t("doc.rev", { n: r.number }),
      reviewBadge(r.review_state),
      extractionBadge(r.extraction_state),
      r.uploaded_at ? `${formatDate(r.uploaded_at)} · ${r.uploaded_by}` : "—",
      r.decided_at ? `${formatDate(r.decided_at)} · ${r.decided_by ?? ""}` : "—",
      ended || "—",
      fileLinks(r),
    );
    tr.dataset.revision = String(r.number);
    return tr;
  });
  return fold(t("doc.revisions"), "doc-revisions", table([t("doc.f.revision"), t("doc.f.review"), t("doc.f.file"), t("doc.f.uploaded"), t("doc.f.decided"), t("doc.f.reason"), ""], rows, "", "doc-revision-table"));
}

function eventItems(events: DocEvent[]): HTMLElement {
  const ul = el("ul", undefined, "svc-events");
  ul.dataset.testid = "doc-events";
  for (const e of events) {
    const li = el("li");
    const who = e.actor ?? t("doc.byWorker");
    const changes = Object.entries(e.changes)
      .filter(([k]) => k !== "review_state")
      .map(([k, v]) => (Array.isArray(v) ? `${k}: ${String(v[0] ?? "—")} → ${String(typeof v[1] === "object" && v[1] ? JSON.stringify(v[1]) : (v[1] ?? "—"))}` : `${k}: ${String(v)}`))
      .join("; ");
    li.append(
      el("span", dateTime(e.at), "muted small"),
      " ",
      el("strong", tv("doc.event.", e.kind)),
      e.revision ? ` · ${t("doc.rev", { n: e.revision })}` : "",
      ` · ${who}`,
      changes ? el("div", changes, "small muted") : "",
      e.reason ? el("div", e.reason, "small") : "",
    );
    ul.append(li);
  }
  if (!events.length) ul.append(el("li", t("doc.empty.events"), "muted"));
  return ul;
}

// --- equipment types ------------------------------------------------------------------------------------------------

function typeFields(x: Partial<EquipmentType> = {}) {
  const code = textInput(x.code ?? "", { required: true, max: 32 });
  const name = textInput(x.name ?? "", { required: true, max: 200 });
  const maker = textInput(x.manufacturer ?? "", { required: true, max: 200 });
  const model = textInput(x.model_designation ?? "", { required: true, max: 200 });
  const notes = textArea(x.notes ?? "", { max: 10_000 });
  return {
    nodes: [labelled(t("svc.f.code"), code), labelled(t("svc.f.name"), name), labelled(t("svc.f.manufacturer"), maker), labelled(t("doc.f.modelDesignation"), model), labelled(t("svc.f.notes"), notes)],
    value: () => ({ code: code.value.trim(), name: name.value.trim(), manufacturer: maker.value.trim(), model_designation: model.value.trim(), notes: notes.value.trim() }),
  };
}

export async function typesPage(root: HTMLElement, c: Ctx): Promise<() => void> {
  return livePage(
    c.ws,
    root,
    () => documents.types(c.project.id),
    ({ equipment_types }, live) => {
      const rows = equipment_types.map((x) => row(link(x.code, `${c.base}/types/${x.id}`), x.name, x.manufacturer, x.model_designation, String(x.assets), String(x.documents)));
      const f = typeFields();
      let made = "";
      const form = draftForm("type-form", t("doc.type.create"), [el("p", t("doc.type.note"), "muted small"), ...f.nodes], (b, err) =>
        live.act(
          b,
          err,
          async () => {
            made = (await documents.createType(c.project.id, f.value())).id;
          },
          () => c.navigate(`${c.base}/types/${made}`),
        ),
      );
      return [
        el("p", t("doc.types.note"), "muted"),
        table([t("svc.f.code"), t("svc.f.name"), t("svc.f.manufacturer"), t("doc.f.modelDesignation"), t("doc.f.assets"), t("doc.f.documents")], rows, t("doc.empty.types"), "type-table"),
        fold(t("doc.type.new"), "new-type", form),
      ];
    },
  );
}

export async function typePage(root: HTMLElement, c: Ctx, id: string): Promise<() => void> {
  return livePage(
    c.ws,
    root,
    () => documents.type(id),
    (x: EquipmentTypeDetail, live) => {
      const assets = x.asset_list.map((a) => row(link(`${a.code} · ${a.name}`, `${c.base}/assets/${a.id}`), t(`svc.asset.${a.status as "in_service"}`)));
      const f = typeFields(x);
      const reason = textArea("", { max: 2000 });
      const edit = draftForm("type-edit", t("svc.save"), [el("p", t("doc.type.editNote"), "muted small"), ...f.nodes, labelled(t("doc.type.reason"), reason)], (b, err) => {
        const v = f.value();
        const changed = Object.fromEntries(Object.entries(v).filter(([k, val]) => x[k as keyof typeof v] !== val));
        if (!Object.keys(changed).length) {
          err.textContent = t("svc.nothingChanged");
          return;
        }
        return live.act(b, err, () => documents.updateType(x.id, x.row_version, changed, reason.value.trim()));
      });
      const head = el("div", undefined, "svc-head");
      head.dataset.testid = "type-head";
      head.append(el("h3", `${x.code} · ${x.name}`));
      return [
        link(t("doc.back.types"), `${c.base}/types`, "small"),
        head,
        facts([
          [t("svc.f.manufacturer"), x.manufacturer],
          [t("doc.f.modelDesignation"), x.model_designation],
          [t("svc.f.notes"), x.notes],
          [t("doc.f.documents"), String(x.documents)],
        ]),
        section(t("doc.type.assets"), "type-assets", el("p", t("doc.type.assetsNote"), "muted small"), table([t("svc.f.asset"), t("svc.f.status")], assets, t("doc.empty.typeAssets"), "type-asset-table")),
        fold(t("doc.type.edit"), "edit-type", edit),
        fold(t("doc.history"), "type-history", eventItems(x.events)),
      ];
    },
  );
}

// --- panels on assets, work orders and the 3D panel ------------------------------------------------------------------

/** Documents linked to an asset (or its type, a work order, the building), as the caller may see them. */
export function documentList(c: Pick<Ctx, "base" | "manager">, docs: DocItem[], testid = "doc-panel"): HTMLElement {
  const ul = el("ul", undefined, "doc-list");
  ul.dataset.testid = testid;
  for (const d of docs) {
    const li = el("li");
    li.dataset.docId = d.id;
    li.append(link(d.title, `${c.base}/documents/${d.id}`), el("span", ` · ${categoryText(d.category)}`, "muted small"));
    if (d.current_revision) li.append(" ", fileLinks(d.current_revision));
    else li.append(" ", el("span", t("doc.notPublished"), "muted small"));
    ul.append(li);
  }
  if (!docs.length) ul.append(el("li", t("doc.empty.panel"), "muted small"));
  return ul;
}

/** The asset's type and warranty (managers can change them) and its documents. */
export function assetDocumentSections(c: Ctx, a: import("../api/documents").AssetWithDocs, docs: DocItem[], types: EquipmentType[], live: Live): HTMLElement[] {
  const out: HTMLElement[] = [];
  const retired = a.status === "retired";
  const typeBox = section(t("doc.type.ofAsset"), "asset-type");
  typeBox.append(
    a.equipment_type
      ? facts([
          [t("svc.f.code"), c.manager ? link(a.equipment_type.code, `${c.base}/types/${a.equipment_type.id}`) : a.equipment_type.code],
          [t("svc.f.name"), a.equipment_type.name],
          [t("doc.f.modelDesignation"), a.equipment_type.model_designation],
        ])
      : el("p", t("doc.type.none"), "muted small"),
  );
  if (c.manager && !retired) {
    const choose = select<string>([["", t("doc.type.clear")], ...types.map((x): [string, string] => [x.id, `${x.code} · ${x.name}`])], a.equipment_type?.id ?? "");
    choose.setAttribute("aria-label", t("doc.type.ofAsset"));
    choose.dataset.testid = "asset-type-select";
    const confirm = checkbox(t("doc.type.confirmMismatch"), false);
    confirm.label.hidden = true;
    const reason = textInput("", { max: 2000 });
    const form = draftForm("asset-type-form", t("doc.type.assign"), [el("p", t("doc.type.assignNote"), "muted small"), labelled(t("doc.type.ofAsset"), choose), confirm.label, labelled(t("doc.type.reason"), reason)], (b, err) =>
      live.act(b, err, async () => {
        try {
          await documents.assignType(a.id, a.row_version!, choose.value || null, confirm.input.checked, reason.value.trim());
        } catch (e) {
          if (e instanceof ApiError && e.code === "type_mismatch") confirm.label.hidden = false;
          throw e;
        }
      }),
    );
    typeBox.append(fold(t("doc.type.change"), "asset-type-change", form));
  }
  out.push(typeBox);

  const w = section(t("doc.warranty"), "asset-warranty");
  const ev = a.warranty_evidence;
  w.append(
    facts([
      [t("doc.f.warrantyFrom"), a.warranty_from && formatDate(a.warranty_from)],
      [t("svc.f.warrantyUntil"), a.warranty_until && formatDate(a.warranty_until)],
      [t("doc.f.warrantyIssuer"), a.warranty_issuer],
      [t("doc.f.warrantyContact"), a.warranty_contact],
      [t("doc.f.warrantySource"), a.warranty_source ? link(`${a.warranty_source.title} · ${t("doc.rev", { n: a.warranty_source.number })}`, `${c.base}/documents/${a.warranty_source.document}`) : null],
    ]),
  );
  if (!a.warranty_from && !a.warranty_until && !a.warranty_source) w.append(el("p", t("doc.warranty.none"), "muted small"));
  if (ev?.state === "needs_review") {
    const p = el("p", `⚠ ${t("doc.warranty.review", { why: ev.reasons.map((r) => t(`doc.evidence.${r}`)).join(", ") })}`, "task-warning");
    p.dataset.testid = "warranty-needs-review";
    w.append(p);
  } else if (ev?.state === "current") {
    const p = el("p", `✓ ${t("doc.warranty.current")}`, "small agree");
    p.dataset.testid = "warranty-current";
    w.append(p);
  }
  if (c.manager && !retired) {
    const from = el("input");
    from.type = "date";
    from.value = a.warranty_from ?? "";
    const until = el("input");
    until.type = "date";
    until.value = a.warranty_until ?? "";
    const issuer = textInput(a.warranty_issuer ?? "", { max: 200 });
    const contact = textInput(a.warranty_contact ?? "", { max: 300 });
    const certificates = docs.filter((d) => d.category === "warranty" && d.current_revision);
    const source = select<string>([["", t("doc.warranty.noSource")], ...certificates.map((d): [string, string] => [d.current_revision!.id, `${d.title} · ${t("doc.rev", { n: d.current_revision!.number })}`])], a.warranty_source?.revision ?? "");
    if (a.warranty_source && !certificates.some((d) => d.current_revision!.id === a.warranty_source!.revision)) {
      source.append(Object.assign(el("option", `${a.warranty_source.title} · ${t("doc.rev", { n: a.warranty_source.number })} (${t("doc.warranty.kept")})`), { value: a.warranty_source.revision }));
      source.value = a.warranty_source.revision;
    }
    source.dataset.testid = "warranty-source";
    const reason = textInput("", { max: 2000 });
    const form = draftForm("warranty-form", t("svc.save"), [el("p", t("doc.warranty.note"), "muted small"), labelled(t("doc.f.warrantyFrom"), from), labelled(t("svc.f.warrantyUntil"), until), labelled(t("doc.f.warrantyIssuer"), issuer), labelled(t("doc.f.warrantyContact"), contact), labelled(t("doc.f.warrantySource"), source), labelled(t("doc.type.reason"), reason)], (b, err) => {
      const fields: Record<string, string | null> = {};
      if ((a.warranty_from ?? "") !== from.value) fields.warranty_from = from.value || null;
      if ((a.warranty_until ?? "") !== until.value) fields.warranty_until = until.value || null;
      if ((a.warranty_issuer ?? "") !== issuer.value.trim()) fields.warranty_issuer = issuer.value.trim();
      if ((a.warranty_contact ?? "") !== contact.value.trim()) fields.warranty_contact = contact.value.trim();
      if ((a.warranty_source?.revision ?? "") !== source.value) fields.source_revision_id = source.value || null;
      if (!Object.keys(fields).length) {
        err.textContent = t("svc.nothingChanged");
        return;
      }
      return live.act(b, err, () => documents.setWarranty(a.id, a.row_version!, fields, reason.value.trim()));
    });
    w.append(fold(t("doc.warranty.edit"), "warranty-edit", form));
  }
  out.push(w);
  const s = section(t("doc.documents"), "asset-documents", el("p", t(c.manager ? "doc.panel.note" : "doc.panel.techNote"), "muted small"), documentList(c, docs));
  if (c.manager) s.append(link(t("doc.upload"), `${c.base}/documents/upload`, "btn small"));
  out.push(s);
  return out;
}

/** The documents section of a work order. */
export function orderDocumentSection(c: Pick<Ctx, "base" | "manager">, docs: DocItem[]): HTMLElement {
  return section(t("doc.documents"), "order-documents", documentList(c, docs, "order-doc-panel"));
}

export type { DocItem };

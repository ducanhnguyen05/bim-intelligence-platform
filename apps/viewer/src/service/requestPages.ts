/** Requests (defects and questions from technicians) and the history of completed work. */
import type { Page } from "../api/client";
import { type CompletionRecord, type Decision, type ServicePeople, service, type ServiceRequest, type ServiceRequestDetail } from "../api/service";
import { t, tv } from "../i18n";
import { el, labelled, link, select } from "../ui/dom";
import type { Ctx } from "./pages";
import { askThen, draftForm, orderFields, textArea } from "./forms";
import { isAccepted, orderNumber } from "./model";
import { type Live, livePage } from "./page";
import { dateTime, eventList, facts, fold, orderBadge, orderLink, pager, prose, recordCard, requestBadge, reviewBadge, row, section, table } from "./views";
import { formatDate } from "../tasks/model";

// --- the board ----------------------------------------------------------------------------------------------------

function requestCard(c: Ctx, r: ServiceRequest): HTMLElement {
  const card = el("article", undefined, "task-card");
  card.dataset.requestId = r.id;
  card.dataset.testid = "request-card";
  const top = el("div", undefined, "task-top");
  top.append(requestBadge(r.status), el("span", tv("svc.requestKind.", r.kind), "small strong"), el("span", tv("svc.priority.", r.priority), "small muted"));
  const text = r.description.length > 160 ? `${r.description.slice(0, 160)}…` : r.description;
  const open = link(text, `${c.base}/requests/${r.id}`);
  card.append(top, open, el("p", `${r.asset.code} · ${r.asset.name} · ${orderNumber(r.source_order.number)}`, "small"), el("p", `${dateTime(r.created_at)}${r.requester ? ` · ${r.requester}` : ""}`, "small muted"));
  if (r.work_order) {
    const p = el("p", `${t("svc.becameOrder")} `, "small");
    p.append(orderLink(c.base, r.work_order));
    card.append(p);
  }
  return card;
}

export async function requestsPage(root: HTMLElement, c: Ctx): Promise<() => void> {
  let page = 1;
  return livePage(
    c.ws,
    root,
    async () => {
      const list = (status: string, size: string, p = 1) => service.requests(c.project.id, { status, page_size: size, page: String(p) });
      const [submitted, asked, decided] = await Promise.all([list("submitted", "200"), list("needs_clarification", "200"), list("accepted,answered,rejected,withdrawn", "20", page)]);
      return { submitted, asked, decided };
    },
    ({ submitted, asked, decided }, live) => {
      const column = (title: string, testid: string, list: Page<ServiceRequest>, empty: string) => {
        const s = el("section", undefined, "svc-column");
        s.dataset.testid = testid;
        s.append(el("h3", `${title} (${list.count})`), ...list.results.map((r) => requestCard(c, r)));
        if (!list.results.length) s.append(el("p", empty, "muted"));
        return s;
      };
      const board = el("div", undefined, "svc-board");
      board.dataset.testid = "request-board";
      const done = column(t("svc.col.decided"), "col-decided", decided, t("svc.empty.decided"));
      if (decided.next || decided.previous) {
        done.append(
          pager(decided, page, (p) => {
            page = p;
            void live.reload();
          }),
        );
      }
      board.append(
        column(t(c.manager ? "svc.col.toDecide" : "svc.col.sent"), "col-submitted", submitted, t("svc.empty.requests")),
        column(t(c.manager ? "svc.col.asked" : "svc.col.yourReply"), "col-asked", asked, t("svc.empty.requests")),
        done,
      );
      return c.manager ? [board] : [el("p", t("svc.requests.how"), "muted small"), board];
    },
  );
}

// --- one request --------------------------------------------------------------------------------------------------

export async function requestPage(root: HTMLElement, c: Ctx, id: string): Promise<() => void> {
  return livePage(
    c.ws,
    root,
    async () => {
      const [request, people] = await Promise.all([service.request(id), c.manager ? service.people(c.project.id) : null]);
      return { request, people };
    },
    ({ request, people }, live) => requestView(c, request, people, live),
  );
}

function requestView(c: Ctx, r: ServiceRequestDetail, people: ServicePeople | null, live: Live): HTMLElement[] {
  const open = r.status === "submitted" || r.status === "needs_clarification";
  const head = el("div", undefined, "svc-head");
  head.dataset.testid = "request-head";
  head.append(el("h3", `${tv("svc.requestKind.", r.kind)} · ${r.asset.code}`), requestBadge(r.status));
  const order = `${orderNumber(r.source_order.number)} · ${r.source_order.title}`;
  const out: HTMLElement[] = [
    link(t("svc.back.requests"), `${c.base}/requests`, "small"),
    head,
    prose(r.description),
    facts([
      [t("svc.f.asset"), c.manager ? link(`${r.asset.code} · ${r.asset.name}`, `${c.base}/assets/${r.asset.id}`) : `${r.asset.code} · ${r.asset.name}`],
      [t("svc.f.reportedFrom"), c.manager ? link(order, `${c.base}/orders/${r.source_order.id}`) : order],
      [t("svc.f.priority"), tv("svc.priority.", r.priority)],
      [t("svc.f.sent"), `${dateTime(r.created_at)}${r.requester ? ` · ${r.requester}` : ""}`],
      [t("svc.f.decided"), r.decided_at && `${dateTime(r.decided_at)}${r.decided_by ? ` · ${r.decided_by}` : ""}`],
      [t("svc.f.answer"), r.decision_note && prose(r.decision_note)],
    ]),
  ];
  if (r.work_order) {
    const p = el("p", `${t("svc.becameOrder")} `);
    p.dataset.testid = "corrective-order";
    p.append(orderLink(c.base, r.work_order), " ", orderBadge({ status: r.work_order.status, assignee: null }));
    out.push(p);
  }
  if (open && c.manager) out.push(...decideControls(r, people!, live));
  if (open && !c.manager) {
    if (r.status === "needs_clarification") {
      const text = textArea("", { required: true, rows: 3 });
      out.push(draftForm("reply-form", t("svc.reply"), [labelled(t("svc.reply.label"), text)], (b, err) => live.act(b, err, () => service.reply(r.id, r.row_version, text.value.trim()))));
    }
    out.push(askThen(t("svc.withdraw"), t("svc.withdraw.ask"), { testid: "withdraw", required: false }, (b, err, reason) => live.act(b, err, () => service.withdraw(r.id, r.row_version, reason))));
  }
  out.push(section(t("svc.conversation"), "conversation", eventList(r.events)));
  return out;
}

function decideControls(r: ServiceRequestDetail, people: ServicePeople, live: Live): HTMLElement[] {
  const decide = (decision: Decision) => (b: HTMLButtonElement, err: HTMLElement, note: string) => live.act(b, err, () => service.decide(r.id, r.row_version, decision, note));
  const out: HTMLElement[] = [];
  if (r.kind === "defect") {
    const f = orderFields(people, { title: t("svc.repairTitle", { text: r.description.split("\n")[0] }).slice(0, 200), instructions: r.description, priority: r.priority, kind: "corrective" }, { kind: "corrective" });
    const note = textArea("", { max: 2000 });
    const form = draftForm("accept-form", t("svc.accept"), [el("p", t("svc.accept.note"), "muted small"), ...f.nodes, labelled(t("svc.accept.message"), note)], (b, err) =>
      live.act(b, err, () => service.decide(r.id, r.row_version, "accept", note.value.trim(), f.value())),
    );
    out.push(fold(t("svc.acceptDefect"), "accept", form));
  } else {
    out.push(askThen(t("svc.answer"), t("svc.answer.ask"), { testid: "answer", required: true, cls: "btn primary" }, decide("answer")));
  }
  const more = el("div", undefined, "card-actions");
  if (r.status === "submitted") more.append(askThen(t("svc.clarify"), t("svc.clarify.ask"), { testid: "clarify", required: true }, decide("clarify")));
  more.append(askThen(t("svc.rejectRequest"), t("svc.rejectRequest.ask"), { testid: "reject-request", required: true }, decide("reject")));
  out.push(more);
  return out;
}

// --- history ------------------------------------------------------------------------------------------------------

export async function historyPage(root: HTMLElement, c: Ctx): Promise<() => void> {
  let page = 1;
  const review = select<string>(
    [["approved,not_required", t("svc.filter.accepted")], ["", t("svc.filter.allSubmissions")], ["pending", t("svc.review.pending")], ["rejected", t("svc.review.rejected")]],
    c.manager ? "approved,not_required" : "",
    t("svc.f.review"),
  );
  const q = el("input");
  q.type = "search";
  q.placeholder = t("svc.filter.searchRecords");
  q.setAttribute("aria-label", t("svc.filter.searchRecords"));
  const bar = el("div", undefined, "filters");
  bar.append(review, q);
  const body = el("div");
  root.replaceChildren(bar, body);
  let live: Live | null = null;
  for (const f of [review, q])
    f.addEventListener("change", () => {
      page = 1;
      void live?.reload();
    });
  return livePage(
    c.ws,
    body,
    () => service.records(c.project.id, { review: review.value, q: q.value.trim(), page: String(page) }),
    (list: Page<CompletionRecord>, l) => {
      live = l;
      const rows = list.results.map((r) => {
        const o = r.context.order;
        const state = el("span");
        state.append(reviewBadge(r.review), r.amendments.length ? ` ${t("svc.nAmendments", { n: r.amendments.length })}` : "");
        const tr = row(formatDate(r.performed_on), link(`${orderNumber(o.number)} · ${o.title}`, `${c.base}/history/${r.id}`), `${r.context.asset.code} · ${r.context.asset.name}`, tv("svc.kind.", o.kind), ...(c.manager ? [r.performed_by] : []), state);
        tr.dataset.recordId = r.id;
        return tr;
      });
      return [
        table(
          [t("svc.f.performedOn"), t("svc.f.order"), t("svc.f.asset"), t("svc.f.kind"), ...(c.manager ? [t("svc.f.performedBy")] : []), t("svc.f.review")],
          rows,
          q.value.trim() ? t("svc.empty.filtered") : t(c.manager ? "svc.empty.records" : "svc.empty.myRecords"),
          "record-table",
        ),
        pager(list, page, (p) => {
          page = p;
          void l.reload();
        }),
      ];
    },
  );
}

export async function recordPage(root: HTMLElement, c: Ctx, id: string): Promise<() => void> {
  return livePage(
    c.ws,
    root,
    () => service.record(id),
    (r, live) => {
      const o = r.context.order;
      const out: HTMLElement[] = [
        link(t("svc.back.history"), `${c.base}/history`, "small"),
        el("h3", `${orderNumber(o.number)} · ${o.title}`),
        facts([
          [t("svc.f.asset"), c.manager ? link(`${r.context.asset.code} · ${r.context.asset.name}`, `${c.base}/assets/${r.context.asset.id}`) : `${r.context.asset.code} · ${r.context.asset.name}`],
          [t("svc.f.kind"), tv("svc.kind.", o.kind)],
          [t("svc.f.order"), c.manager ? orderLink(c.base, { id: r.work_order, number: o.number }) : null],
        ]),
        el("p", t("svc.record.fixed"), "muted small"),
        recordCard(r),
      ];
      if (c.manager && isAccepted(r.review)) {
        const text = textArea("", { required: true, rows: 3 });
        const why = textArea("", { required: true, max: 2000 });
        out.push(
          fold(
            t("svc.amend"),
            "amend",
            draftForm("amend-form", t("svc.amend.send"), [el("p", t("svc.amend.note"), "muted small"), labelled(t("svc.amend.text"), text), labelled(t("svc.amend.reason"), why)], (b, err) =>
              live.act(b, err, () => service.amend(r.id, text.value.trim(), why.value.trim())),
            ),
          ),
        );
      }
      return out;
    },
  );
}

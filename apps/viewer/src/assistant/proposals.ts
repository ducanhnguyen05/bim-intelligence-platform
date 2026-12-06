/**
 * Proposal cards in the assistant panel (v0.5.0 CP3, ADR-005 §9).
 *
 * - Every value on a card comes from the server's preview (computed from the database), never from the model's text.
 * - Confirm and Reject are the only ways to decide; each sends one request. A card that is being decided ignores
 *   further clicks, but that is only a convenience: the server serializes decisions and executes a proposal once.
 * - After a confirmation the card shows the committed result returned by the server, not the proposed values.
 * - The countdown uses the server's seconds_left, so a wrong browser clock cannot extend it. The server decides
 *   expiry; the card only stops offering Confirm at zero.
 * - Proposals waiting from an earlier conversation (a reload, a cleared conversation) are listed in their own
 *   section. Everything is dropped on project, account or role changes (the panel's reset()).
 */
import { ApiError } from "../api/client";
import { t, tv, type Key } from "../i18n";
import { el } from "../ui/dom";
import { assistantApi, type ProposalCard, type ReservationPreview } from "./api";

export type Shown = "pending" | "confirming" | "rejecting" | "confirmed" | "rejected" | "expired" | "failed" | "stale";

interface View {
  card: ProposalCard;
  /** Date.now() at which the server's seconds_left reaches zero. */
  deadline: number;
  busy: "confirm" | "reject" | null;
  message: string | null;
}

export interface ProposalHost {
  /** A proposal was confirmed: reload task, colour and inventory data (and invalidate older reference cards). */
  committed(card: ProposalCard): void;
  /** The server said the user's access changed (403/404): the workspace re-checks the role. */
  accessChanged(): void;
  /** Something changed that needs a full redraw of the panel. */
  redraw(): void;
}

const STALE = new Set(["stale", "not_current_version", "element_removed", "element_needs_review", "element_changed", "requirement_changed", "access_changed"]);

/** "m:ss" for a number of seconds (never negative). */
export function remaining(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/** What a card shows: the server's state, refined by the local countdown and a request in progress. */
export function shownState(card: ProposalCard, secondsLeft: number, busy: View["busy"] = null): Shown {
  if (card.state === "pending") {
    if (busy === "confirm") return "confirming";
    if (busy === "reject") return "rejecting";
    return secondsLeft > 0 ? "pending" : "expired";
  }
  if (card.state === "failed" && (card.stale || STALE.has(card.failure_code ?? ""))) return "stale";
  return card.state;
}

/** A changed field's value as text: statuses and priorities translated, empty values named, the rest as stored. */
/** A unit as shown: pieces are "kpl" in Finnish (CP4). Display only: the stored unit and the API keep "pcs". */
export function unitLabel(unit: string): string {
  return tv("unit.", unit);
}

/** The rows of a reservation card, as shown: [label key, value]. */
export function reservationRows(p: ReservationPreview): [Key, string][] {
  const r = p.requirement;
  const u = unitLabel(r.unit);
  return [
    ["prop.f.task", p.task.title],
    ["prop.f.material", `${r.code} · ${r.name}`],
    ["prop.f.quantity", `${p.quantity} ${u}`],
    ["prop.f.required", `${r.required} ${u}`],
    ["prop.f.reserved", `${r.reserved[0]} → ${r.reserved[1]} ${u}`],
    ["prop.f.missing", `${r.missing[0]} → ${r.missing[1]} ${u}`],
    ["prop.f.onHand", `${p.stock.on_hand[0]} → ${p.stock.on_hand[1]} ${u}`],
    ["prop.f.stockReserved", `${p.stock.reserved[0]} → ${p.stock.reserved[1]} ${u}`],
    ["prop.f.available", `${p.stock.available[0]} → ${p.stock.available[1]} ${u}`],
    ["prop.f.readiness", `${tv("readiness.", p.readiness[0])} → ${tv("readiness.", p.readiness[1])}`],
  ];
}

export function fieldValue(field: string, value: string | null): string {
  if (value === null || value === "") return field === "assignee" ? t("prop.unassigned") : t("prop.notSet");
  if (field === "status") return tv("status.", value);
  if (field === "priority") return tv("priority.", value);
  return value;
}

export function errorText(code: string | null | undefined): string {
  const key = `prop.err.${code}` as Key;
  return code && hasKey(key) ? t(key) : t("prop.err.other", { code: code ?? "?" });
}

function hasKey(key: string): boolean {
  return t(key as Key) !== key;
}

export class Proposals {
  private views = new Map<string, View>();
  /** Proposals that belong to a turn of this conversation (the rest are listed as recovered). */
  private inTurns = new Set<string>();
  private timer: number | undefined;
  private gen = 0;

  constructor(private readonly host: ProposalHost) {}

  clear(): void {
    this.gen++;
    this.views.clear();
    this.inTurns.clear();
    window.clearInterval(this.timer);
    this.timer = undefined;
  }

  /** Cards from an answer (fromTurn) or from the pending list (recovered after a reload or a cleared chat). */
  add(cards: ProposalCard[], fromTurn: boolean): void {
    for (const card of cards) {
      const known = this.views.get(card.id);
      if (known && (known.busy || known.card.state !== "pending")) continue; // never overwrite a newer decision
      this.views.set(card.id, { card, deadline: Date.now() + card.seconds_left * 1000, busy: null, message: known?.message ?? null });
      if (fromTurn) this.inTurns.add(card.id);
    }
    this.schedule();
  }

  async loadPending(projectId: string): Promise<void> {
    const gen = this.gen;
    try {
      const { proposals } = await assistantApi.pending(projectId);
      if (gen !== this.gen) return;
      this.add(proposals, false);
      this.host.redraw();
    } catch {
      // the list is a convenience; the server still holds the proposals
    }
  }

  get count(): number {
    return this.views.size;
  }

  /** Recovered proposals not shown in any turn: the "Waiting for your confirmation" section, or null. */
  renderRecovered(): HTMLElement | null {
    const ids = [...this.views.keys()].filter((id) => !this.inTurns.has(id));
    if (!ids.length) return null;
    const box = el("section", undefined, "ai-pending");
    box.dataset.testid = "ai-pending";
    const waiting = ids.filter((id) => this.views.get(id)!.card.state === "pending").length;
    box.append(el("h3", t("prop.pending.title", { n: waiting })), el("p", t("prop.pending.hint"), "muted small"));
    for (const id of ids) box.append(this.render(id));
    return box;
  }

  render(id: string): HTMLElement {
    const v = this.views.get(id);
    const box = el("div", undefined, "proposal");
    box.dataset.testid = "ai-proposal";
    box.dataset.proposal = id;
    if (!v) return box;
    const c = v.card;
    const state = shownState(c, (v.deadline - Date.now()) / 1000, v.busy);
    box.dataset.state = state;
    box.dataset.kind = c.kind;
    const head = el("div", undefined, "proposal-head");
    head.append(el("strong", t(`prop.kind.${c.kind}`)), el("span", t(`prop.state.${state}`), `proposal-state ${state}`));
    box.append(head);

    const kv = el("dl", undefined, "kv");
    const add = (k: Key, val: string, cls?: string) => kv.append(el("dt", t(k)), el("dd", val, cls));
    if (c.kind === "create_task") {
      const p = c.preview;
      add("prop.f.title", p.title);
      add("prop.f.element", `${p.element.name ?? p.element.global_id} (${p.element.ifc_class})`);
      add("prop.f.storey", p.element.storey ?? "—");
      add("prop.f.model", p.element.version ? `${p.element.model} · ${t("ai.context.version", { n: p.element.version })}` : p.element.model);
      add("prop.f.assignee", fieldValue("assignee", p.assignee));
      add("prop.f.deadline", fieldValue("deadline", p.deadline));
      add("prop.f.priority", tv("priority.", p.priority));
      add("prop.f.initialStatus", tv("status.", p.initial_status));
      if (p.instructions) add("prop.f.instructions", p.instructions);
      box.append(kv);
      this.warnings(box, p.warnings);
    } else if (c.kind === "update_task") {
      const p = c.preview;
      add("prop.f.task", p.task.title);
      if (p.task.element_name) add("prop.f.element", p.task.element_name);
      for (const ch of p.changes) {
        kv.append(el("dt", t(`prop.field.${ch.field}` as Key)), el("dd", `${fieldValue(ch.field, ch.from)} → ${fieldValue(ch.field, ch.to)}`, "proposal-change"));
      }
      if (p.comment) add("prop.f.comment", p.comment);
      box.append(kv);
      this.warnings(box, p.warnings);
    } else {
      const p = c.preview;
      for (const [k, v] of reservationRows(p)) add(k, v, k === "prop.f.quantity" ? "proposal-change" : undefined);
      box.append(kv);
      if (state === "pending" || state === "confirming") box.append(el("p", t("prop.finalChecks"), "muted small"));
      this.warnings(box, p.warnings);
    }

    if (state === "pending" || state === "confirming" || state === "rejecting") {
      const foot = el("div", undefined, "proposal-foot");
      const expiry = el("span", t("prop.expiresIn", { time: remaining((v.deadline - Date.now()) / 1000) }), "muted small");
      expiry.dataset.expiry = id;
      const reject = el("button", t("prop.reject"), "btn small");
      reject.type = "button";
      reject.dataset.testid = "ai-proposal-reject";
      const confirm = el("button", t("prop.confirm"), "btn small primary");
      confirm.type = "button";
      confirm.dataset.testid = "ai-proposal-confirm";
      reject.disabled = confirm.disabled = state !== "pending";
      confirm.addEventListener("click", () => void this.decide(id, "confirm"));
      reject.addEventListener("click", () => void this.decide(id, "reject"));
      foot.append(expiry, reject, confirm);
      box.append(el("p", t("prop.serverValues"), "muted small"), foot);
    }
    const result = this.result(c);
    if (result) box.append(result);
    const message = v.message ?? (c.state === "failed" ? errorText(c.failure_code) : state === "expired" ? t("prop.err.proposal_expired") : null);
    if (message) {
      const m = el("p", message, c.state === "confirmed" ? "muted small" : "form-error small");
      m.dataset.testid = "ai-proposal-message";
      m.setAttribute("role", c.state === "confirmed" ? "status" : "alert");
      box.append(m);
    }
    return box;
  }

  private warnings(box: HTMLElement, warnings: { code: string; tasks?: string[] }[]): void {
    for (const w of warnings) {
      const key = `prop.warn.${w.code}` as Key;
      box.append(el("p", hasKey(key) ? t(key, { tasks: (w.tasks ?? []).join(", ") }) : w.code, "proposal-warning small"));
    }
  }

  /** The committed outcome, as the server returned it after executing the proposal. */
  private result(c: ProposalCard): HTMLElement | null {
    if (c.state !== "confirmed" || !c.result) return null;
    const box = el("div", undefined, "proposal-result");
    box.dataset.testid = "ai-proposal-result";
    if (c.kind === "reserve_material" && c.result && "stock" in c.result) {
      const r = c.result;
      const unit = unitLabel(c.preview.requirement.unit);
      box.append(el("p", t("prop.result.reserve", {
        quantity: c.preview.quantity, unit, on_hand: r.stock.on_hand, reserved: r.stock.reserved, available: r.stock.available,
        missing: `${r.requirement.missing} ${unit}`, readiness: tv("readiness.", r.readiness),
      })));
    } else if (c.result && "task" in c.result) {
      const task = c.result.task;
      box.append(el("p", t("prop.result.task", {
        title: task.title, status: tv("status.", task.status), priority: tv("priority.", task.priority),
        assignee: task.assignee ?? t("prop.unassigned"), deadline: task.deadline ?? t("prop.notSet"),
      })));
    }
    box.append(el("p", t("prop.result.via"), "muted small"));
    return box;
  }

  async decide(id: string, action: "confirm" | "reject"): Promise<void> {
    const v = this.views.get(id);
    if (!v || v.busy || v.card.state !== "pending") return; // one request per click; the server is the real guard
    const gen = this.gen;
    v.busy = action;
    v.message = null;
    this.host.redraw();
    try {
      const out = action === "confirm" ? await assistantApi.confirm(id) : await assistantApi.reject(id);
      if (gen !== this.gen) return;
      v.card = out.proposal;
      if (action === "confirm" && out.proposal.state === "confirmed") this.host.committed(out.proposal);
    } catch (e) {
      if (gen !== this.gen) return;
      const body = e instanceof ApiError ? (e.body as { proposal?: ProposalCard } | undefined) : undefined;
      if (body?.proposal) v.card = body.proposal;
      if (e instanceof ApiError) {
        v.message = errorText(e.code === "not_found" ? "not_found" : e.code);
        if (e.status === 404 || e.code === "access_changed") {
          if (e.status === 404) v.card = { ...v.card, state: "failed", failure_code: "not_found" } as ProposalCard;
          this.host.accessChanged();
        }
      } else v.message = t("prop.err.network");
    } finally {
      if (gen === this.gen) {
        v.busy = null;
        this.host.redraw();
      }
    }
  }

  /** Updates the countdowns in place (no redraw, so scrolling and focus stay); a card reaching zero redraws. */
  private tick(): void {
    let expired = false;
    let waiting = false;
    for (const [id, v] of this.views) {
      if (v.card.state !== "pending") continue;
      const left = (v.deadline - Date.now()) / 1000;
      if (left <= 0 && !v.busy) expired = true;
      else waiting = true;
      document.querySelectorAll<HTMLElement>(`[data-expiry="${CSS.escape(id)}"]`).forEach((e) => (e.textContent = t("prop.expiresIn", { time: remaining(left) })));
    }
    if (expired) this.host.redraw();
    if (!waiting) {
      window.clearInterval(this.timer);
      this.timer = undefined;
    }
  }

  private schedule(): void {
    if (this.timer === undefined && [...this.views.values()].some((v) => v.card.state === "pending")) {
      this.timer = window.setInterval(() => this.tick(), 1000);
    }
  }
}

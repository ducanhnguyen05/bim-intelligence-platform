/**
 * Requested changes and their drafts in the assistant panel (v0.5.0 CP3.1, ADR-005 §10).
 *
 * - One row per requested change, with the server's outcome: proposal ready, needs information, not permitted...
 *   The answer text above the rows is the server's too. A model writes neither.
 * - A draft is a change that still needs information. It is not a proposal. It has no Confirm button and is drawn
 *   differently (dashed border, "Draft" label). The proposal cards stay the only place where anything is confirmed.
 * - The controls answer a draft without a model call. The user can accept an AI-generated suggestion, edit it,
 *   type a value, choose one of the offered options, or cancel. The server checks every value like any other input.
 *   It then prepares a proposal card or asks again.
 * - Suggestions are always labelled as AI-generated and are used only after the user accepts or edits them.
 * - Controls are offered only while the server lists the draft as open. Draft ids are never reused, so an old
 *   draft's controls cannot act on a newer one. A draft that expired meanwhile gives "draft_expired".
 */
import { t, type Key } from "../i18n";
import { el } from "../ui/dom";
import type { Answer, DraftAction, DraftField, DraftView, Outcome, OutcomeState } from "./api";

export interface DraftHost {
  /** Sends a draft action; label is what the user did, shown as their message. */
  send(action: DraftAction, label: string): void;
  /** A request is running: the controls wait for it. */
  busy(): boolean;
}

const WAITING: OutcomeState[] = ["needs_input", "choose"];
const STATUSES = ["not_started", "in_progress", "blocked", "completed"] as const;
const PRIORITIES = ["low", "normal", "high"] as const;
/** Answered in the message box: a name the server resolves in the user's scope. */
const REPLY: Partial<Record<DraftField, Key>> = { change: "op.reply.change", material: "op.reply.material" };

/** The colour group of an outcome state. */
export function stateGroup(state: OutcomeState): "ready" | "waiting" | "refused" | "neutral" {
  if (state === "prepared" || state === "already_pending") return "ready";
  if (WAITING.includes(state)) return "waiting";
  if (state === "cancelled") return "neutral";
  return "refused";
}

/** Whether an answer needs the per-change rows: several changes, or one that waits for information. */
export function needsRows(a: Pick<Answer, "operations">): boolean {
  const ops = a.operations ?? [];
  return ops.length > 1 || ops.some((o) => o.draft !== null && WAITING.includes(o.state));
}

export function kindLabel(kind: Outcome["kind"]): string {
  return kind === "other" ? t("op.kind.other") : t(`prop.kind.${kind}`);
}

export class Drafts {
  private open = new Map<number, { view: DraftView; deadline: number }>();
  /** What the user typed into a draft's field and has not sent yet, by "draft:field" (kept across redraws). */
  private typed = new Map<string, string>();

  constructor(private readonly host: DraftHost) {}

  /** The server's list of open drafts after an answer: it replaces the previous list. */
  update(views: DraftView[]): void {
    this.open = new Map(views.map((v) => [v.id, { view: v, deadline: Date.now() + v.expires_in * 1000 }]));
    for (const key of [...this.typed.keys()]) if (!this.open.has(Number(key.split(":")[0]))) this.typed.delete(key);
  }

  /** The server no longer has this draft (draft_expired). */
  drop(id: number): void {
    this.open.delete(id);
  }

  clear(): void {
    this.open.clear();
    this.typed.clear();
  }

  isOpen(id: number | null): boolean {
    const d = id === null ? undefined : this.open.get(id);
    return !!d && d.deadline > Date.now();
  }

  /** The rows of an answer's requested changes, or null when the text and the card say it all. */
  render(a: Answer): HTMLElement | null {
    if (!needsRows(a)) return null;
    const list = el("ol", undefined, "ai-ops");
    list.dataset.testid = "ai-ops";
    list.setAttribute("aria-label", t("op.list"));
    for (const o of a.operations ?? []) list.append(this.row(o));
    return list;
  }

  private row(o: Outcome): HTMLElement {
    const li = el("li", undefined, "ai-op");
    li.dataset.testid = "ai-op";
    li.dataset.state = o.state;
    const head = el("p", undefined, "ai-op-head");
    head.append(el("span", t(`op.state.${o.state}`), `ai-op-state ${stateGroup(o.state)}`), el("strong", ` ${kindLabel(o.kind)}`));
    const name = o.target ?? o.words;
    if (name) head.append(document.createTextNode(` · ${name}`));
    li.append(head);
    if (stateGroup(o.state) === "ready") li.append(el("p", t("op.onCard"), "muted small"));
    if (o.draft !== null && WAITING.includes(o.state)) li.append(this.draft(o, o.draft));
    return li;
  }

  private draft(o: Outcome, id: number): HTMLElement {
    const box = el("div", undefined, "ai-draft");
    box.dataset.testid = "ai-draft";
    box.dataset.draft = String(id);
    const open = this.isOpen(id);
    box.dataset.open = String(open);
    const head = el("p", undefined, "ai-draft-head");
    head.append(el("span", t("op.draft"), "ai-draft-badge"), el("span", ` ${t(open ? "op.draft.hint" : "op.draft.closed")}`, "muted small"));
    box.append(head);
    if (!open) return box;
    const busy = this.host.busy();
    const kind = kindLabel(o.kind);
    for (const field of o.missing) {
      const row = this.field(o, id, field, busy);
      if (row) box.append(row);
    }
    if (o.candidates.length) box.append(this.choices(o, id, busy));
    const foot = el("div", undefined, "ai-draft-foot");
    const left = Math.max(1, Math.ceil((this.open.get(id)!.deadline - Date.now()) / 60000));
    const cancel = el("button", t("op.cancel"), "btn small");
    cancel.type = "button";
    cancel.dataset.testid = "ai-draft-cancel";
    cancel.disabled = busy;
    cancel.addEventListener("click", () => this.host.send({ draft: id, action: "cancel" }, t("op.did.cancel", { kind })));
    foot.append(el("span", t("op.draft.expires", { min: left }), "muted small"), cancel);
    box.append(foot);
    return box;
  }

  /** The control for one missing field, or null when the offered choices answer it. */
  private field(o: Outcome, id: number, field: DraftField, busy: boolean): HTMLElement | null {
    const row = el("div", undefined, "ai-draft-field");
    row.dataset.field = field;
    if (field === "target") {
      if (o.candidates.length && o.choice === "target") return null;
      row.append(el("p", t(o.kind === "create_task" ? "op.reply.element" : "op.reply.task"), "small"));
      return row;
    }
    if (field === "material" && o.candidates.length && o.choice === "material") return null;
    const reply = REPLY[field];
    if (reply) {
      row.append(el("p", t(reply), "small"));
      return row;
    }
    if (field === "additional_task") {
      // "No" is the draft's Cancel button: nothing is prepared.
      const yes = el("button", t("op.additional.yes"), "btn small");
      yes.type = "button";
      yes.dataset.testid = "ai-draft-additional";
      yes.disabled = busy;
      yes.addEventListener("click", () => this.host.send({ draft: id, action: "set", field, value: true }, t("op.did.additional")));
      row.append(el("p", t("op.additional"), "small"), yes);
      return row;
    }
    const name = t(`op.field.${field}`);
    const key = `${id}:${field}`;
    const input = this.input(field, key);
    input.disabled = busy;
    const submit = () => {
      const value = input.value.trim();
      if (!value) {
        input.focus();
        return;
      }
      this.host.send({ draft: id, action: "set", field, value }, t("op.did.set", { field: name, value: shown(field, value) }));
    };
    if (input instanceof HTMLInputElement) {
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          submit();
        }
      });
    }
    const suggestion = o.suggestions.find((s) => s.field === field);
    if (suggestion) row.append(this.suggestion(id, field, name, suggestion.text, input, busy));
    const label = el("label", undefined, "ai-draft-input");
    label.append(el("span", suggestion ? `${t("op.own")} (${name.toLowerCase()})` : name, "small"), input);
    const use = el("button", t("op.use"), "btn small");
    use.type = "button";
    use.dataset.testid = "ai-draft-use";
    use.disabled = busy;
    use.addEventListener("click", submit);
    const line = el("div", undefined, "ai-draft-line");
    line.append(label, use);
    row.append(line);
    return row;
  }

  private input(field: DraftField, key: string): HTMLInputElement | HTMLSelectElement {
    let input: HTMLInputElement | HTMLSelectElement;
    if (field === "status" || field === "priority") {
      input = el("select");
      const values = field === "status" ? STATUSES : PRIORITIES;
      const none = el("option", "—");
      none.value = "";
      input.append(none);
      for (const v of values) {
        const opt = el("option", t(`${field}.${v}` as Key));
        opt.value = v;
        input.append(opt);
      }
    } else {
      input = el("input");
      input.type = field === "deadline" ? "date" : field === "quantity" ? "number" : "text";
      if (field === "quantity") {
        input.min = "0";
        input.step = "any";
      }
      input.maxLength = field === "title" ? 200 : 2000;
      input.autocomplete = "off";
    }
    input.value = this.typed.get(key) ?? "";
    input.dataset.testid = "ai-draft-input";
    input.dataset.focusKey = `draft:${key}`;
    const keep = () => this.typed.set(key, input.value);
    input.addEventListener("input", keep);
    input.addEventListener("change", keep);
    return input;
  }

  /** An AI-generated value: accepted as it is, or edited by the user before it is used. */
  private suggestion(id: number, field: DraftField, name: string, text: string, input: HTMLInputElement | HTMLSelectElement, busy: boolean): HTMLElement {
    const box = el("div", undefined, "ai-suggestion");
    box.dataset.testid = "ai-suggestion";
    const p = el("p", undefined, "small");
    p.append(el("span", t("op.ai"), "ai-badge"), el("span", ` “${text}”`, "ai-suggestion-text"));
    box.append(p, el("p", t(field === "comment" ? "op.suggest.comment" : "op.suggest.check"), field === "comment" ? "proposal-warning small" : "muted small"));
    const accept = el("button", t("op.accept"), "btn small");
    accept.type = "button";
    accept.dataset.testid = "ai-suggestion-accept";
    accept.disabled = busy;
    accept.addEventListener("click", () => this.host.send({ draft: id, action: "accept", field }, t("op.did.accept", { field: name.toLowerCase(), text })));
    const edit = el("button", t("op.edit"), "btn small");
    edit.type = "button";
    edit.dataset.testid = "ai-suggestion-edit";
    edit.disabled = busy;
    edit.addEventListener("click", () => {
      // The text goes into the field for the user to change; it is sent only with Use, as the user's own value.
      input.value = text;
      this.typed.set(`${id}:${field}`, text);
      input.focus();
      if (input instanceof HTMLInputElement && input.type === "text") input.setSelectionRange(text.length, text.length);
    });
    const buttons = el("div", undefined, "ai-draft-line");
    buttons.append(accept, edit);
    box.append(buttons);
    return box;
  }

  private choices(o: Outcome, id: number, busy: boolean): HTMLElement {
    const row = el("div", undefined, "ai-draft-field");
    row.dataset.field = o.choice ?? "target";
    row.append(el("p", t(`op.choose.${o.choice ?? "target"}`), "small"));
    const line = el("div", undefined, "ai-draft-line wrap");
    for (const c of o.candidates) {
      const label = c.label || c.ref;
      const b = el("button", label, "btn small");
      b.type = "button";
      b.dataset.testid = "ai-draft-choice";
      b.dataset.choice = c.ref;
      b.disabled = busy;
      b.addEventListener("click", () => this.host.send({ draft: id, action: "choose", choice: c.ref }, t("op.did.choose", { label })));
      line.append(b);
    }
    row.append(line);
    return row;
  }
}

/** A typed value as the user's message shows it: statuses and priorities in words. */
function shown(field: DraftField, value: string): string {
  if (field === "status" || field === "priority") return t(`${field}.${value}` as Key);
  return value;
}

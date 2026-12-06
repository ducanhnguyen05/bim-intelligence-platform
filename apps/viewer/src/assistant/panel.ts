/**
 * The assistant panel (v0.5.0 CP2, CP3): a collapsible column on the right of every project page.
 *
 * - Answers from the server: text with reference chips, reference cards built from the database, what is
 *   missing and why, and a details line (tokens, time, provider). Model output is never inserted as HTML.
 * - CP3: proposal cards (proposals.ts). The assistant prepares; only the user's Confirm click executes, and the card
 *   then shows the committed result. Pending proposals are listed again after a reload.
 * - CP3.1: one row per requested change with the server's outcome, and drafts (drafts.ts) for changes that still
 *   need information. A draft's controls (accept or edit an AI-generated suggestion, type a value, choose, cancel)
 *   are sent as a draft action: no model call, and the server checks the value. A draft is never confirmable.
 * - Hiding the panel keeps the conversation, the proposals, the typed question and a running request.
 * - 3D actions (Highlight, Isolate, Focus) are offered as buttons and run only when the user clicks one; the targets
 *   are then re-resolved by the server (targets endpoint) and applied only if nothing changed meanwhile.
 * - The conversation lives in this tab only (signed token in memory, never localStorage). It is cleared on Clear,
 *   project switch, sign-out, role change and revocation; a response that arrives after such a change is dropped.
 * - The scripted test provider is labelled as "not AI" everywhere it appears.
 */
import { ApiError, type Project } from "../api/client";
import { lang, t, tv, type Key } from "../i18n";
import type { Workspace } from "../tasks/workspace";
import { el } from "../ui/dom";
import { assistantApi, type Answer, type AssistantStatus, type Card, type DraftAction, type ProposalCard, type Skipped, type ViewerActionType } from "./api";
import { Drafts } from "./drafts";
import { Proposals, unitLabel } from "./proposals";
import { explainSelected, suggestions } from "./suggestions";
import type { AiView } from "./viewerActions";

export interface ViewerInfo {
  /** The project whose saved model is open in the 3D view (null: none, or a local file). */
  projectId: string | null;
  versionId: string | null;
  versionNumber: number | null;
  historical: boolean;
  modelName: string | null;
  selected: { globalId: string; name: string | null } | null;
}

export interface PanelHost {
  ws: Workspace;
  aiView: AiView;
  viewer(): ViewerInfo;
  /** Shows the 3D view with the current version of this model (opening it if needed); the open version id after. */
  showModel(projectId: string, modelId: string): Promise<string | null>;
  /** Called when the panel opens or closes (the page layout makes room for it). */
  onToggle(open: boolean): void;
  /** A proposal was confirmed: reload the data it changed (tasks, colours, inventory), keeping model and camera. */
  committed(card: ProposalCard): void;
}

interface Turn {
  /** The question, or for a draft action what the user did (built here, never sent to the server). */
  question: string;
  action?: DraftAction;
  pending: boolean;
  started: number;
  runId: string;
  answer?: Answer;
  error?: string;
  note?: string;
}

const ACTIONS: ViewerActionType[] = ["highlight", "isolate", "focus"];
const MAX_QUESTION = 2000;

export class AssistantPanel {
  private project: Project | null = null;
  private status: AssistantStatus | null = null;
  private turns: Turn[] = [];
  private conversation: string | null = null;
  private inflight: AbortController | null = null;
  private timer: number | undefined;
  /** Incremented by reset(): work started for an older value is discarded. */
  private gen = 0;
  private readonly body: HTMLElement;
  private readonly input: HTMLTextAreaElement;
  private readonly send: HTMLButtonElement;
  private readonly cancel: HTMLButtonElement;
  private readonly working: HTMLElement;
  private readonly proposals: Proposals;
  private readonly drafts: Drafts;
  /** When the user last confirmed a proposal: reference cards read before it may be out of date. */
  private changedAt = 0;
  /** Scroll to the latest turn at the next render (also when the answer arrived while the panel was hidden). */
  private wantLatest = false;

  constructor(
    private readonly root: HTMLElement,
    private readonly host: PanelHost,
  ) {
    this.body = el("div", undefined, "ai-body");
    this.input = el("textarea");
    this.input.maxLength = MAX_QUESTION;
    this.input.rows = 3;
    this.input.dataset.testid = "ai-input";
    this.input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        void this.ask(this.input.value);
      }
    });
    this.send = el("button", "", "btn primary");
    this.send.type = "button";
    this.send.dataset.testid = "ai-send";
    this.send.addEventListener("click", () => void this.ask(this.input.value));
    this.cancel = el("button", "", "btn");
    this.cancel.type = "button";
    this.cancel.dataset.testid = "ai-cancel";
    this.cancel.addEventListener("click", () => this.stop());
    this.working = el("span", "", "muted ai-working");
    this.working.setAttribute("role", "status");
    this.proposals = new Proposals({
      committed: (card) => {
        this.changedAt = Date.now();
        host.committed(card);
      },
      accessChanged: () => void host.ws.check(),
      redraw: () => this.render(),
    });
    this.drafts = new Drafts({
      send: (action, label) => void this.run("", label, action),
      busy: () => !!this.inflight,
    });
    host.aiView.subscribe(() => this.render());
  }

  get isOpen(): boolean {
    return !this.root.hidden;
  }

  /** Whether the server has the assistant on at all (otherwise the panel and its button stay hidden). */
  get available(): boolean {
    return !!this.status?.server && !!this.project;
  }

  async setProject(project: Project | null): Promise<void> {
    if (project?.id !== this.project?.id) this.reset();
    this.project = project;
    this.status = null;
    if (!project) {
      this.close();
      return;
    }
    const gen = this.gen;
    try {
      const s = await assistantApi.status(project.id);
      if (gen === this.gen && this.project?.id === project.id) this.status = s;
    } catch {
      if (gen === this.gen) this.status = null;
    }
    if (!this.available) this.close();
    else if (gen === this.gen && this.project?.id === project.id) void this.proposals.loadPending(project.id);
    this.render();
  }

  /** Access changed or the user left: everything this panel showed about the project goes. */
  reset(): void {
    this.gen++;
    this.inflight?.abort();
    this.inflight = null;
    window.clearInterval(this.timer);
    this.turns = [];
    this.conversation = null;
    this.proposals.clear();
    this.drafts.clear(); // drafts live in the conversation token: they go with it
    this.changedAt = 0;
    this.render();
  }

  open(): void {
    if (!this.available) return;
    this.root.hidden = false;
    this.host.onToggle(true);
    this.render();
    if (this.project) void this.setProject(this.project); // re-check the model server's availability
    this.input.focus();
  }

  close(): void {
    if (this.root.hidden) return;
    this.root.hidden = true;
    this.host.onToggle(false);
  }

  toggle(): void {
    if (this.isOpen) this.close();
    else this.open();
  }

  // ---- asking --------------------------------------------------------------------------------------------------

  async ask(raw: string): Promise<void> {
    const question = raw.trim();
    if (!question || question.length > MAX_QUESTION) return;
    await this.run(question, question);
  }

  /** Sends a question, or a draft action (question empty, shown: what the user did). One request at a time. */
  private async run(question: string, shown: string, action?: DraftAction): Promise<void> {
    const project = this.project;
    if (!project || this.inflight) return;
    const gen = this.gen;
    const v = this.host.viewer();
    const turn: Turn = { question: shown, action, pending: true, started: Date.now(), runId: crypto.randomUUID() };
    this.turns.push(turn);
    if (!action) this.input.value = "";
    const ctrl = (this.inflight = new AbortController());
    this.timer = window.setInterval(() => this.renderWorking(), 1000);
    this.render(true);
    try {
      const viewer = v.projectId === project.id && v.versionId ? { version: v.versionId, selected: v.selected?.globalId } : undefined;
      const answer = await assistantApi.ask(project.id, {
        question,
        language: lang(),
        conversation: this.conversation,
        run_id: turn.runId,
        viewer,
        ...(action ? { draft_action: action } : {}),
      }, ctrl.signal);
      if (gen !== this.gen) return; // the project or access changed while waiting: never show it
      turn.answer = answer;
      this.conversation = answer.conversation;
      this.proposals.add(answer.proposals ?? [], true);
      if (answer.drafts) this.drafts.update(answer.drafts);
    } catch (e) {
      if (gen !== this.gen) return;
      turn.error = this.errorText(e, ctrl.signal.aborted);
      if (action && e instanceof ApiError && e.code === "draft_expired") this.drafts.drop(action.draft);
      if (e instanceof ApiError && (e.code === "conversation_reset" || e.code === "ai_access_changed")) {
        this.conversation = null;
        this.drafts.clear();
        void this.host.ws.check(); // a role change or revocation then resets the panel
      }
    } finally {
      if (gen === this.gen) {
        turn.pending = false;
        this.inflight = null;
        window.clearInterval(this.timer);
        this.render(true);
      }
    }
  }

  private stop(): void {
    const pending = this.turns.find((x) => x.pending);
    if (!pending || !this.inflight) return;
    void assistantApi.cancel(pending.runId).catch(() => undefined);
    this.inflight.abort();
  }

  private errorText(e: unknown, aborted: boolean): string {
    if (aborted) return t("ai.err.ai_cancelled");
    if (e instanceof ApiError) {
      if (e.status === 429 && !e.code) return t("ai.err.throttled");
      const key = `ai.err.${e.code}` as Key;
      if (e.code && key in TEXT_KEYS) return t(key);
      return t("ai.err.other", { code: e.code ?? String(e.status) });
    }
    return t("ai.err.network");
  }

  /** Clears the conversation. Proposals still waiting stay on the server and are listed again. */
  clear(): void {
    this.reset();
    void this.host.aiView.clear();
    if (this.project && this.available) void this.proposals.loadPending(this.project.id);
  }

  // ---- 3D actions ----------------------------------------------------------------------------------------------

  private async act(turn: Turn, action: ViewerActionType, refs: string[]): Promise<void> {
    const project = this.project;
    const conversation = turn.answer?.conversation;
    if (!project || !conversation || !refs.length) return;
    const gen = this.gen;
    turn.note = t("va.checking");
    this.render();
    try {
      const resolved = await assistantApi.targets(project.id, conversation, refs);
      if (gen !== this.gen) return;
      const targets = resolved.targets;
      if (!targets.length) {
        turn.note = this.skippedText(resolved.skipped) || t("va.none");
        return;
      }
      let open = this.host.viewer();
      if (open.projectId !== project.id || open.versionId !== targets[0].version) {
        turn.note = t("va.openModel");
        this.render();
        await this.host.showModel(project.id, targets[0].model);
        if (gen !== this.gen) return;
        open = this.host.viewer();
      }
      if (open.projectId !== project.id || !open.versionId) {
        turn.note = t("va.noModel");
        return;
      }
      const applied = await this.host.aiView.apply(action, targets);
      if (gen !== this.gen) return;
      const notes = [];
      if (applied.shown.length) notes.push(t("va.applied", { action: t(`va.${action}`), n: applied.shown.length }));
      if (applied.elsewhere.length) notes.push(t("va.otherVersion"));
      const skipped = this.skippedText(resolved.skipped);
      if (skipped) notes.push(skipped);
      if (resolved.more) notes.push(t("va.more", { n: resolved.more }));
      turn.note = notes.join(" ") || t("va.none");
    } catch (e) {
      if (gen !== this.gen) return;
      turn.note = e instanceof ApiError && (e.code === "conversation_reset" || e.status === 404) ? t("va.stale") : this.errorText(e, false);
      if (e instanceof ApiError && (e.code === "conversation_reset" || e.status === 404)) void this.host.ws.check();
    } finally {
      if (gen === this.gen) this.render();
    }
  }

  private skippedText(skipped: Skipped[]): string {
    if (!skipped.length) return "";
    const reasons = [...new Set(skipped.map((s) => tv("skip.", s.reason)))].join(", ");
    return t("va.skipped", { n: skipped.length, reasons });
  }

  // ---- rendering -----------------------------------------------------------------------------------------------

  private renderWorking(): void {
    const pending = this.turns.find((x) => x.pending);
    this.working.textContent = pending ? t("ai.working", { s: Math.floor((Date.now() - pending.started) / 1000) }) : "";
  }

  /** Redraws the panel. latest: show the newest question and the start of its answer; otherwise keep the user's
   * scroll position (they may be reading an earlier answer). */
  render(latest = false): void {
    if (latest) this.wantLatest = true;
    if (this.root.hidden && this.root.childElementCount) return;
    const s = this.status;
    const head = el("div", undefined, "ai-head");
    const title = el("h2", t("ai.title"));
    title.id = "ai-title";
    const clear = el("button", t("ai.clear"), "btn small");
    clear.type = "button";
    clear.dataset.testid = "ai-clear";
    clear.addEventListener("click", () => this.clear());
    const close = el("button", "×", "btn small");
    close.type = "button";
    close.dataset.testid = "ai-collapse";
    close.title = close.ariaLabel = t("ai.collapse");
    close.addEventListener("click", () => this.close());
    head.append(title, clear, close);

    const badge = el("p", undefined, "ai-provider");
    badge.dataset.testid = "ai-provider";
    if (!s) badge.textContent = t("ai.provider.checking");
    else if (s.provider && !s.provider.is_ai) {
      badge.textContent = t("ai.provider.fake");
      badge.classList.add("fake");
    } else if (s.provider) {
      badge.textContent = s.available ? t("ai.provider.local", { model: s.provider.label.replace(/^Local model:?\s*/i, "") }) : t("ai.provider.offline");
      badge.classList.toggle("offline", !s.available);
    }

    const readOnly = el("p", t("ai.readOnly"), "muted small");
    const ctx = this.contextLine();
    const scrollTop = this.body.scrollTop;
    // A draft field being typed into keeps its focus and caret across the redraw (its value is kept by drafts.ts).
    const active = document.activeElement instanceof HTMLElement && this.body.contains(document.activeElement) ? document.activeElement : null;
    const focusKey = active?.dataset.focusKey;
    const caret = active instanceof HTMLInputElement ? [active.selectionStart, active.selectionEnd] : null;
    const recovered = this.proposals.renderRecovered();
    this.body.replaceChildren(...(recovered ? [recovered] : []), ...this.turns.map((x) => this.renderTurn(x)));
    if (!this.turns.length) this.body.append(el("p", t("ai.empty"), "muted"));

    const blocked = !s?.enabled ? t("ai.off.project") : !s.available ? t("ai.off.unavailable") : null;
    const off = el("p", blocked ?? "", "ai-off");
    off.hidden = !blocked;
    off.dataset.testid = "ai-off";

    const chips = el("div", undefined, "ai-suggestions");
    chips.setAttribute("aria-label", t("ai.suggestions"));
    const v = this.host.viewer();
    // The starter questions only while the conversation is empty: afterwards their space goes to the answer and its
    // proposal cards, whose Confirm button must stay in view (CP3 §23). "Explain the selected element" stays.
    const list = this.turns.length ? [] : [...suggestions(this.project?.role ?? null, lang())];
    if (v.selected && v.projectId === this.project?.id) list.unshift(explainSelected(lang()));
    for (const q of list) {
      const b = el("button", q === explainSelected(lang()) ? t("ai.suggest.explain") : q, "chip-btn");
      b.type = "button";
      b.disabled = !!blocked || !!this.inflight;
      b.addEventListener("click", () => void this.ask(q));
      chips.append(b);
    }

    const form = el("div", undefined, "ai-form");
    const label = el("label", t("ai.input.label"), "sr-only");
    label.htmlFor = this.input.id = "ai-question";
    this.input.placeholder = t("ai.input.placeholder");
    this.input.disabled = !!blocked;
    this.send.textContent = t("ai.send");
    this.send.disabled = !!blocked || !!this.inflight;
    this.cancel.textContent = t("ai.cancel");
    this.cancel.hidden = !this.inflight;
    this.renderWorking();
    const row = el("div", undefined, "ai-form-row");
    row.append(this.working, this.cancel, this.send);
    form.append(label, this.input, row);

    this.root.setAttribute("aria-labelledby", "ai-title");
    this.root.replaceChildren(head, badge, readOnly, ctx, off, this.body, chips, form);
    const turns = this.body.querySelectorAll<HTMLElement>(":scope > .ai-turn");
    const last = turns[turns.length - 1];
    if (this.wantLatest && last && !this.root.hidden) {
      // The question at the top: the answer, its proposals and the start of the references below it.
      this.body.scrollTop = Math.max(0, last.offsetTop - this.body.offsetTop - 4);
      this.wantLatest = false;
    } else this.body.scrollTop = scrollTop;
    if (focusKey && !this.root.hidden) {
      const again = this.body.querySelector<HTMLElement>(`[data-focus-key="${CSS.escape(focusKey)}"]`);
      again?.focus({ preventScroll: true });
      if (again instanceof HTMLInputElement && caret?.[0] != null && again.type === "text") {
        again.setSelectionRange(caret[0], caret[1] ?? caret[0]);
      }
    }
  }

  private contextLine(): HTMLElement {
    const v = this.host.viewer();
    const dl = el("dl", undefined, "ai-context");
    dl.dataset.testid = "ai-context";
    const add = (k: string, val: string) => dl.append(el("dt", k), el("dd", val));
    add(t("ai.context.project"), this.project?.name ?? "—");
    if (v.projectId === this.project?.id && v.versionId) {
      const ver = [v.modelName ?? "", v.versionNumber ? t("ai.context.version", { n: v.versionNumber }) : ""].filter(Boolean).join(" · ");
      add(t("ai.context.model"), v.historical ? `${ver} (${t("ai.context.historical")})` : ver);
      add(t("ai.context.selected"), v.selected ? (v.selected.name ?? v.selected.globalId) : t("ai.context.none"));
    } else add(t("ai.context.model"), t("ai.context.noModel"));
    return dl;
  }

  private renderTurn(turn: Turn): HTMLElement {
    const box = el("div", undefined, "ai-turn");
    box.dataset.testid = "ai-turn";
    const q = el("p", undefined, "ai-q");
    q.append(el("strong", `${t("ai.you")}: `), document.createTextNode(turn.question));
    box.append(q);
    if (turn.pending) {
      box.append(el("p", t("ai.working", { s: Math.floor((Date.now() - turn.started) / 1000) }), "muted"));
      return box;
    }
    if (turn.error) {
      const e = el("p", turn.error, "form-error");
      e.setAttribute("role", "alert");
      e.dataset.testid = "ai-error";
      box.append(e);
      return box;
    }
    const a = turn.answer!;
    const answer = el("div", undefined, "ai-a");
    answer.dataset.testid = "ai-answer";
    if (a.status !== "answered") {
      // A refused change request is about what the role may change, not about information it may see (CP3.1).
      const key = a.operation && a.status === "not_permitted" ? "ai.status.not_permitted_change" : `ai.status.${a.status}`;
      answer.append(el("p", t(key as Key), "ai-status"));
    }
    answer.append(this.renderText(turn, a));
    const ops = this.drafts.render(a); // which changes are ready and which still need information (CP3.1)
    if (ops) answer.append(ops);
    if (a.proposals?.length) {
      const list = el("div", undefined, "ai-proposals");
      for (const card of a.proposals) list.append(this.proposals.render(card.id));
      answer.append(list);
    }
    if (a.operation) {
      // The server's count, not the model's words: the text may claim a proposal that does not exist, or deny one.
      const n = a.proposals?.length ?? 0;
      const fact = el("p", n ? t("prop.prepared", { n }) : t("prop.none"), "ai-prepared");
      fact.dataset.testid = "ai-prepared";
      answer.append(fact);
    }
    if (a.unavailable.length) {
      const ul = el("ul", undefined, "ai-unavailable");
      ul.setAttribute("aria-label", t("ai.unavailable"));
      for (const u of a.unavailable) ul.append(el("li", `${t("ai.unavailable")}: ${tv("topic.", u.topic)} — ${tv("ai.reason.", u.reason)}`));
      answer.append(ul);
    }
    if (a.uncertainty !== "none") answer.append(el("p", t(`ai.uncertainty.${a.uncertainty}`), "ai-uncertain"));
    answer.append(this.actionBar(turn, a));
    if (turn.note) {
      const n = el("p", turn.note, "muted small ai-note");
      n.dataset.testid = "ai-note";
      n.setAttribute("role", "status");
      answer.append(n);
    }
    const cards = Object.entries(a.references);
    if (cards.length) {
      const d = el("details", undefined, "ai-cards");
      d.open = cards.length <= 2 && !a.proposals?.length; // large sections start closed, below the answer
      d.append(el("summary", `${t("ai.refs")} (${cards.length}) · ${t("ref.fromDb")}`));
      if (turn.started < this.changedAt) d.append(el("p", t("ai.refs.before"), "ai-uncertain small"));
      for (const [ref, card] of cards) d.append(this.renderCard(turn, ref, card));
      answer.append(d);
    }
    answer.append(this.details(a));
    box.append(answer);
    return box;
  }

  /** The answer text: plain text nodes, "- " lines as list items, [T1] references as buttons. */
  private renderText(turn: Turn, a: Answer): HTMLElement {
    const out = el("div", undefined, "ai-text");
    let line = el("p");
    const flush = () => {
      if (line.childNodes.length) out.append(line);
    };
    for (const seg of a.answer.segments) {
      if ("ref" in seg) {
        line.append(this.refChip(turn, seg.ref, a.references[seg.ref]));
        continue;
      }
      const parts = seg.text.split("\n");
      parts.forEach((part, i) => {
        if (i > 0) {
          flush();
          line = el("p");
        }
        if (/^\s*[-•]\s+/.test(part) && !line.childNodes.length) {
          line = el("p", undefined, "ai-li");
          part = part.replace(/^\s*[-•]\s+/, "");
        }
        if (part) line.append(document.createTextNode(part));
      });
    }
    flush();
    return out;
  }

  private refChip(turn: Turn, ref: string, card: Card | undefined): HTMLElement {
    const b = el("button", ref, "ref-chip");
    b.type = "button";
    b.dataset.ref = ref;
    b.title = card ? cardTitle(card) : ref;
    if (!card) {
      b.disabled = true;
      return b;
    }
    b.addEventListener("click", () => {
      if (ref[0] === "T" || ref[0] === "E") void this.act(turn, "focus", [ref]);
      else this.root.querySelector<HTMLElement>(`[data-card="${CSS.escape(ref)}"]`)?.scrollIntoView({ block: "nearest" });
    });
    return b;
  }

  private actionBar(turn: Turn, a: Answer): HTMLElement {
    const bar = el("div", undefined, "ai-actions");
    bar.dataset.testid = "ai-actions";
    const o = a.viewer_targets;
    const refs = o.targets.map((x) => x.ref);
    if (!refs.length) {
      if (o.skipped.length) bar.append(el("span", this.skippedText(o.skipped), "muted small"));
      return bar;
    }
    const n = refs.length;
    const label = el("span", `${o.source === "suggestion" ? t("va.suggested", { action: t(`va.${o.suggested ?? "highlight"}`) }) : t("va.fromRefs")} · ${n === 1 ? t("va.target1") : t("va.targets", { n })}`, "small");
    label.title = refs.join(", ");
    bar.append(label);
    for (const action of ACTIONS) {
      const b = el("button", t(`va.${action}`), action === o.suggested ? "btn small primary" : "btn small");
      b.type = "button";
      b.dataset.action = action;
      b.addEventListener("click", () => void this.act(turn, action, refs));
      bar.append(b);
    }
    const st = this.host.aiView.state;
    const clear = el("button", t("va.clear"), "btn small");
    clear.type = "button";
    clear.dataset.action = "clear";
    clear.disabled = !st.highlighted.length && !st.canRestore;
    clear.addEventListener("click", () => void this.host.aiView.clear());
    const restore = el("button", t("va.restore"), "btn small");
    restore.type = "button";
    restore.dataset.action = "restore";
    restore.disabled = !st.canRestore;
    restore.addEventListener("click", () => void this.host.aiView.restore());
    bar.append(clear, restore);
    if (o.skipped.length) bar.append(el("span", this.skippedText(o.skipped), "muted small"));
    return bar;
  }

  private renderCard(turn: Turn, ref: string, c: Card): HTMLElement {
    const box = el("div", undefined, `ref-card ${c.kind}`);
    box.dataset.card = ref;
    const head = el("p", undefined, "ref-head");
    head.append(el("span", ref, "ref-chip static"), el("strong", ` ${cardTitle(c)}`), el("span", ` · ${t(`ref.${c.kind}` as Key)}`, "muted"));
    box.append(head);
    const kv = el("dl", undefined, "kv");
    const add = (k: Key, v: string) => kv.append(el("dt", t(k)), el("dd", v));
    if (c.kind === "task") {
      add("ref.status", tv("status.", c.status));
      add("ref.deadline", c.deadline ? `${c.deadline}${c.overdue ? ` (${t("ref.overdue")})` : ""}` : "—");
      add("ref.assignee", c.assignee ?? t("ref.unassigned"));
      const r = c.material_readiness;
      add("ref.readiness", [tv("readiness.", r.state), r.missing_requirements ? t("ref.missing", { n: r.missing_requirements }) : "", r.at_risk ? t("ref.atRisk") : ""].filter(Boolean).join(" · "));
      add("ref.element", `${c.element.name ?? c.element.global_id} (${c.element.ifc_class})`);
    } else if (c.kind === "element") {
      add("ref.storey", c.storey ?? "—");
      add("ref.identity", tv("identity.", c.identity));
      kv.append(el("dt", "GlobalId"), el("dd", c.global_id, "mono"));
    } else if (c.kind === "material") {
      add("ref.available", `${c.available} ${unitLabel(c.unit)}`);
      add("ref.onHand", `${c.on_hand} ${unitLabel(c.unit)}`);
      add("ref.incoming", `${c.incoming} ${unitLabel(c.unit)}${c.next_expected ? ` · ${c.next_expected}` : ""}`);
      add("ref.shortage", `${c.shortage} ${unitLabel(c.unit)}`);
    } else if (c.kind === "delivery_line") {
      add("ref.supplier", c.supplier);
      add("ref.material", `${c.material_code} · ${c.material_name}`);
      add("ref.remaining", `${c.remaining} / ${c.ordered} ${unitLabel(c.unit)} · ${tv("line.", c.status)}`);
      add("ref.expected", `${c.expected_date}${c.overdue ? ` (${t("ref.overdue")})` : ""}`);
    } else if (c.kind === "model") {
      add("ref.version", c.current_version ? String(c.current_version) : "—");
    }
    box.append(kv);
    if (c.kind === "task" || c.kind === "element") {
      const b = el("button", t("va.focus"), "btn small");
      b.type = "button";
      b.addEventListener("click", () => void this.act(turn, "focus", [ref]));
      box.append(b);
    }
    return box;
  }

  private details(a: Answer): HTMLElement {
    const d = el("details", undefined, "ai-details");
    d.dataset.testid = "ai-details";
    d.append(el("summary", t("ai.details")));
    const kv = el("dl", undefined, "kv");
    const add = (k: Key, v: string) => kv.append(el("dt", t(k)), el("dd", v));
    const u = a.usage;
    add("ai.details.provider", a.provider.is_ai ? `${a.provider.label} (${a.provider.model})` : t("ai.provider.fake"));
    add("ai.details.duration", `${(u.duration_ms / 1000).toFixed(1)} s`);
    add("ai.details.calls", String(u.model_calls));
    add("ai.details.tools", u.tools.map((x) => x.name).join(", ") || "—");
    add("ai.details.tokens", `${u.input_tokens} / ${u.output_tokens}`);
    add("ai.details.prompt", String(u.max_prompt_tokens));
    d.append(kv);
    return d;
  }
}

const TEXT_KEYS = Object.fromEntries(
  ["ai_disabled", "ai_unavailable", "ai_timeout", "ai_busy", "ai_quota", "ai_incomplete", "ai_context_too_large", "ai_access_changed", "conversation_reset", "ai_cancelled", "invalid_question", "draft_expired", "invalid_value", "invalid_action"].map((c) => [`ai.err.${c}`, true]),
);

function cardTitle(c: Card): string {
  switch (c.kind) {
    case "task":
      return c.title;
    case "element":
      return c.name ?? c.global_id;
    case "material":
      return `${c.code} · ${c.name}`;
    case "delivery_line":
      return `${c.reference} · ${c.material_code}`;
    case "model":
      return c.name;
  }
}

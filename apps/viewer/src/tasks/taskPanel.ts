/**
 * Colours in the 3D view of a saved model, and tasks on the selected element.
 *
 * The side panel switches between the colour layers the role may see (v0.6.0 CP2): Construction (task progress),
 * Service (maintenance status) or None. Colours come from the server's overlay for the caller's role; only one layer
 * is drawn at a time, under the selection and the AI highlight. The "Tasks on this element" section of the selection
 * panel is here too.
 */
import { api, type Member, type StoredElement, type TaskOverlay, type Version } from "../api/client";
import { SERVICE_STATES, service, type ServiceOverlay } from "../api/service";
import { t, tv } from "../i18n";
import { defaultMode, type OverlayMode, overlayModes, SERVICE_COLOR, serviceColors } from "../service/model";
import type { ViewerEngine } from "../engine/ViewerEngine";
import { busy, button, el, link, message, select } from "../ui/dom";
import { STATUS_COLOR, STATUS_LABEL, STATUSES } from "./colors";
import { hasTasks, isManager, legendCounts, overlayColors, overlayScope } from "./model";
import { deadlineText, elementWarningLine, newTaskForm, PRIORITY_LABEL, statusBadge, statusControls } from "./taskViews";
import type { Workspace } from "./workspace";
import { readinessBadge } from "../logistics/views";


interface Selected {
  globalId: string;
  stored: StoredElement | null;
  section: HTMLElement;
}

export class TaskLayer {
  private version: Version | null = null;
  /** The project of the attached model; task data is shown only while it is the workspace's project. */
  private attachedProject: string | null = null;
  private overlay: TaskOverlay | null = null;
  private serviceOverlay: ServiceOverlay | null = null;
  private mode: OverlayMode = "construction";
  /** Every overlay request gets a number; an answer that is not the latest is dropped (never repaints). */
  private fetchSeq = 0;
  private isolated = false;
  /** Service layer: draw every element that is not coloured see-through, so equipment inside the building shows. */
  private seeThrough = true;
  /** Whether the see-through on the engine is this layer's (not a "Show in 3D" focus, which main.ts owns). */
  private xrayed = false;
  private seq = 0;
  private selected: Selected | null = null;
  private workers: Member[] | null = null;
  private updatedAt: Date | null = null;

  constructor(
    private readonly panel: HTMLElement,
    private readonly ws: Workspace,
    private readonly engine: () => ViewerEngine | null,
    /** Called after the user changed a task, so other views reload too. */
    private readonly onChanged: () => void,
  ) {
    panel.hidden = true;
    ws.subscribe((event) => {
      if (event === "refresh") void this.refresh();
      else if (event === "role") void this.reattach();
      else if (event === "revoked" || event === "left") this.detach();
      else if (event === "entered" && this.attachedProject !== ws.project?.id) this.detach();
    });
  }

  get active(): boolean {
    return this.version !== null && hasTasks(this.ws.role);
  }

  get projectId(): string | null {
    return this.ws.project?.id ?? null;
  }

  /** Called when a saved version has been opened (after the engine loaded it). */
  async attach(version: Version, projectId: string): Promise<void> {
    this.detach();
    this.attachedProject = projectId; // before enter(): its "entered" event must not detach this attachment
    const seq = this.seq;
    const project = await this.ws.enter(projectId);
    if (seq !== this.seq) return;
    if (!project) {
      this.attachedProject = null;
      return;
    }
    this.version = version;
    this.mode = defaultMode(this.ws.role);
    await this.refresh();
  }

  isAttached(versionId: string): boolean {
    return this.version?.id === versionId && this.attachedProject === this.ws.project?.id;
  }

  /** Forgets everything about the model's tasks (colours, panel, element section). */
  detach(): void {
    this.seq++;
    this.version = null;
    this.attachedProject = null;
    this.overlay = null;
    this.serviceOverlay = null;
    this.isolated = false;
    this.workers = null;
    this.selected = null;
    this.panel.hidden = true;
    this.panel.replaceChildren();
    const eng = this.engine();
    if (eng) void eng.setTaskColors({}).catch(() => undefined);
    if (eng && this.xrayed) void eng.xray(null).catch(() => undefined);
    this.xrayed = false;
  }

  /** Puts this layer's see-through back, after a focus or "Show all" cleared it. */
  async reapply(): Promise<void> {
    if (this.version) await this.applyColors();
  }

  /** The role changed: drop what the old role showed, then show what the new role may see. */
  private async reattach() {
    const version = this.version;
    const selected = this.selected;
    const eng = this.engine();
    this.overlay = null;
    this.serviceOverlay = null;
    this.workers = null;
    if (!overlayModes(this.ws.role).includes(this.mode)) this.mode = defaultMode(this.ws.role);
    if (eng) await eng.setTaskColors({}).catch(() => undefined);
    if (this.isolated && eng) await eng.showAll().catch(() => undefined);
    if (this.xrayed && eng) await eng.xray(null).catch(() => undefined);
    this.isolated = false;
    this.xrayed = false;
    if (selected) selected.section.replaceChildren();
    if (version) await this.refresh();
  }

  async refresh(): Promise<void> {
    const version = this.version;
    const scope = overlayScope(this.ws.role);
    const seq = this.seq;
    const fetch = ++this.fetchSeq;
    const mode = this.mode;
    if (!version || !this.projectId) return;
    if (!overlayModes(this.ws.role).length) {
      this.overlay = null;
      this.serviceOverlay = null;
      this.render();
      await this.applyColors();
      if (this.selected) await this.fillElementSection(this.selected);
      return;
    }
    try {
      // Only the layer on show is fetched; the task overlay also feeds the "Tasks on this element" section.
      const [overlay, serviceOverlay, fresh] = await Promise.all([
        mode === "construction" && scope ? api.overlay(version.id, scope) : Promise.resolve(null),
        mode === "service" ? service.overlay(version.id) : Promise.resolve(null),
        api.version(version.id),
      ]);
      if (seq !== this.seq || fetch !== this.fetchSeq || mode !== this.mode) return; // a newer request or mode won
      this.overlay = overlay ?? this.overlay;
      this.serviceOverlay = serviceOverlay ?? this.serviceOverlay;
      this.version = fresh;
      this.updatedAt = new Date();
    } catch (e) {
      if (seq === this.seq && fetch === this.fetchSeq && !(await this.ws.onRefused(e))) this.renderError(message(e));
      return;
    }
    this.render();
    await this.applyColors();
    if (this.selected && seq === this.seq) await this.fillElementSection(this.selected);
  }

  /** The colours of the layer on show (nothing for None or a historical version). */
  private colors(): Record<string, string> {
    if (this.mode === "construction") return overlayColors(this.overlay);
    if (this.mode === "service") return serviceColors(this.serviceOverlay);
    return {};
  }

  /** The elements "Isolate" keeps: the coloured ones; with None, those of the last layer shown (uncoloured, as before
   * v0.6.0 CP2 with "No task colours"). */
  private isolateIds(): string[] {
    if (this.mode !== "none") return Object.keys(this.colors());
    return Object.keys(this.overlay ? overlayColors(this.overlay) : serviceColors(this.serviceOverlay));
  }

  private async applyColors() {
    const eng = this.engine();
    if (!eng) return;
    const colors = this.colors();
    await eng.setTaskColors(colors);
    if (this.isolated) {
      const ids = this.isolateIds();
      if (ids.length) await eng.isolate(ids);
      else {
        this.isolated = false;
        await eng.showAll();
      }
    }
    // A "Show in 3D" focus has its own see-through (and its note): leave it alone until it is closed.
    const focus = document.querySelector("[data-testid=xray-note]") !== null;
    const ids = Object.keys(colors);
    if (this.mode === "service" && this.seeThrough && !this.isolated && ids.length && !focus) {
      await eng.xray(ids);
      this.xrayed = true;
    } else if (this.xrayed) {
      this.xrayed = false;
      if (!focus) await eng.xray(null);
    }
  }

  private renderError(text: string) {
    this.panel.hidden = false;
    this.panel.replaceChildren(el("h2", t("ov.colours")), el("p", `${t("ov.unavailable")}: ${text}`, "form-error"));
  }

  private render() {
    const role = this.ws.role;
    const project = this.ws.project;
    const modes = overlayModes(role);
    if (!this.version || !project || !modes.length) {
      this.panel.hidden = true;
      this.panel.replaceChildren();
      return;
    }
    const overlay = this.overlay;
    this.panel.hidden = false;
    const mine = role === "worker";
    const technician = role === "technician";
    const head = el("h2",
      this.mode === "construction" ? (mine ? "My tasks in this model" : "Task progress in this model")
        : this.mode === "service" ? t(technician ? "ov.service.mine" : "ov.service.title") : t("ov.colours"));  // prettier-ignore
    const label = (m: OverlayMode): string =>
      m === "construction" ? t(mine ? "ov.construction.mine" : "ov.construction") : m === "service" ? t(technician ? "ov.service.myWork" : "ov.service") : t("ov.none");
    const modeSel = select<OverlayMode>(modes.map((m) => [m, label(m)]), this.mode, t("ov.colours"));
    modeSel.dataset.testid = "task-mode";
    modeSel.addEventListener("change", async () => {
      this.mode = modeSel.value as OverlayMode;
      ++this.fetchSeq; // an answer for the previous layer must not repaint this one
      await this.applyColors();
      this.render();
      await this.refresh();
    });
    const colored = this.isolateIds();
    const serviceIds = this.mode === "service" || (this.mode === "none" && !this.overlay);
    const isolate = button(serviceIds ? t("ov.isolate.service") : mine ? "Isolate my tasks" : "Isolate task elements", async () => {
      const eng = this.engine();
      const ids = this.isolateIds();
      if (!eng || !ids.length) return;
      this.isolated = true;
      await eng.isolate(ids);
      this.render();
    }, "btn small");
    isolate.disabled = !colored.length || this.isolated;
    const whole = button("Show whole building", async () => {
      this.isolated = false;
      await this.engine()?.showAll();
      this.render();
    }, "btn small");
    whole.disabled = !this.isolated;
    const tools = el("div", undefined, "task-tools");
    tools.append(modeSel, isolate, whole);
    if (this.mode === "service") {
      const label = el("label", undefined, "check small");
      label.dataset.testid = "see-through";
      const box = el("input");
      box.type = "checkbox";
      box.checked = this.seeThrough;
      box.addEventListener("change", () => {
        this.seeThrough = box.checked;
        void this.applyColors();
      });
      label.append(box, ` ${t("ov.seeThrough")}`);
      tools.append(label);
    }

    const body: HTMLElement[] = [head, tools];
    if (this.mode === "service") body.push(...this.serviceLegend(project.id));
    else if (this.mode === "none") body.push(el("p", t("ov.none.note"), "muted small"));
    else if (overlay && !overlay.available) {
      const current = this.version.is_current ? "" : " Open the current version from the project page to see them.";
      const p = el("p", `Viewing historical version v${this.version.number}: task colours are shown only on the model's current version.${current}`, "task-warning");
      p.dataset.testid = "historical-notice";
      body.push(p);
    } else if (overlay) {
      const counts = legendCounts(overlay);
      const legend = el("ul", undefined, "legend");
      legend.dataset.testid = "task-legend";
      for (const s of STATUSES) {
        const li = el("li");
        li.dataset.status = s;
        const sw = el("span", undefined, "swatch");
        sw.style.background = STATUS_COLOR[s];
        li.append(sw, `${STATUS_LABEL[s]}: `, el("strong", String(counts[s])));
        legend.append(li);
      }
      body.push(legend, el("p", "Counts are elements. An element with several tasks shows the most urgent status: blocked, in progress, not started; completed only when all its tasks are.", "muted small"));
      if (!overlay.elements.length) body.push(el("p", mine ? "No tasks of yours in this model." : "No tasks in this model yet. Select an element to create one.", "muted"));
      if (overlay.suppressed.length) {
        const p = el("p", `⚠ ${overlay.suppressed.length} element(s) with tasks need an identity review and are not coloured.`, "task-warning");
        p.dataset.testid = "suppressed-notice";
        body.push(p);
      }
      if (overlay.removed.length) {
        const n = overlay.removed.reduce((a, r) => a + r.task_ids.length, 0);
        const p = el("p", `⚠ ${n} task(s) refer to elements no longer in this model; they are listed on the Tasks page.`, "task-warning");
        p.dataset.testid = "removed-notice";
        body.push(p);
      }
    }
    const foot = el("p", undefined, "muted small");
    foot.append(
      this.updatedAt ? `Updated ${this.updatedAt.toLocaleTimeString()} · refreshes every 30 s · ` : "",
      button("Refresh", () => this.ws.changed(), "btn link"),
    );
    if (this.mode === "construction") foot.append(" · ", link(mine ? "My tasks" : "All tasks", `#/projects/${project.id}/tasks`));
    if (this.mode === "service") foot.append(" · ", link(t(technician ? "tab.myWork" : "tab.service"), `#/projects/${project.id}/service`));
    body.push(foot);
    this.panel.replaceChildren(...body);
  }

  /** Service legend: a count per state, the rule, and the assets whose place is uncertain (listed, never coloured). */
  private serviceLegend(projectId: string): HTMLElement[] {
    const o = this.serviceOverlay;
    if (!o) return [];
    if (!o.available) {
      const p = el("p", t("ov.service.historical"), "task-warning");
      p.dataset.testid = "historical-notice";
      return [p];
    }
    const legend = el("ul", undefined, "legend");
    legend.dataset.testid = "service-legend";
    for (const s of SERVICE_STATES) {
      const li = el("li");
      li.dataset.state = s;
      const sw = el("span", undefined, "swatch");
      sw.style.background = SERVICE_COLOR[s];
      li.append(sw, `${tv("ov.state.", s)}: `, el("strong", String(o.counts?.[s] ?? 0)));
      legend.append(li);
    }
    const out: HTMLElement[] = [legend, el("p", t(o.scope === "mine" ? "ov.service.ruleMine" : "ov.service.rule"), "muted small")];
    if (!o.elements.length && !o.uncertain.length) out.push(el("p", t(o.scope === "mine" ? "ov.service.noneMine" : "ov.service.noAssets"), "muted"));
    if (o.uncertain.length) {
      const box = el("div", undefined, "task-warning");
      box.dataset.testid = "service-uncertain";
      box.append(el("p", `⚠ ${t("ov.service.uncertain")}`));
      const ul = el("ul", undefined, "plain-list");
      for (const u of o.uncertain) {
        const li = el("li");
        li.append(o.scope === "mine" ? el("span", `${u.code} · ${u.name}`) : link(`${u.code} · ${u.name}`, `#/projects/${projectId}/service/assets/${u.asset_id}`), ` — ${t(`svc.held.${u.reason}`)}`);
        ul.append(li);
      }
      box.append(ul);
      out.push(box);
    }
    return out;
  }

  /** The "Tasks on this element" section for the selection panel (null when the role has no task access). */
  elementSection(globalId: string, stored: StoredElement | null): HTMLElement | null {
    if (!this.active) {
      this.selected = null;
      return null;
    }
    const section = el("section", undefined, "element-tasks");
    section.dataset.testid = "element-tasks";
    this.selected = { globalId, stored, section };
    void this.fillElementSection(this.selected);
    return section;
  }

  clearSelection() {
    this.selected = null;
  }

  private async fillElementSection(sel: Selected): Promise<void> {
    const version = this.version;
    const projectId = this.projectId;
    const role = this.ws.role;
    if (!version || !projectId || !hasTasks(role)) {
      sel.section.replaceChildren();
      return;
    }
    const seq = this.seq;
    const manager = isManager(role);
    const parts: HTMLElement[] = [el("h3", "Tasks on this element")];
    const historical = this.overlay ? !this.overlay.available : !version.is_current;
    if (historical) {
      const p = el("p", `Historical version v${version.number}: tasks refer to the model's current version, and new tasks can only be created there.`, "task-warning");
      p.dataset.testid = "element-historical";
      parts.push(p);
    }
    const flagged = sel.stored?.bim_object.needs_review ?? false;
    if (flagged) {
      const p = el("p", "⚠ This element's identity needs review: no task can be created or assigned on it until an owner or manager confirms it.", "task-warning");
      p.dataset.testid = "element-needs-review";
      parts.push(p);
      if (manager && !historical) parts.push(this.confirmForm(sel, version));
    }
    let list: HTMLElement;
    try {
      const page = await api.tasks(projectId, { model: version.model, global_id: sel.globalId });
      if (seq !== this.seq || this.selected !== sel) return;
      list = el("ul", undefined, "task-list");
      if (!page.results.length) list.append(el("li", manager ? "No tasks on this element." : "No task of yours on this element.", "muted"));
      for (const t of page.results) {
        const li = el("li", undefined, "task-item");
        li.dataset.taskId = t.id;
        const top = el("div", undefined, "task-top");
        top.append(statusBadge(t.status), el("strong", t.title));
        // Material readiness as text only: the 3D colours stay the task status colours.
        if (t.readiness) top.append(readinessBadge(t.readiness));
        const meta = el("div", `${t.assignee ? t.assignee.username : "Unassigned"} · ${deadlineText(t)} · ${PRIORITY_LABEL[t.priority]} priority`, "muted small");
        li.append(top, meta);
        const warn = elementWarningLine(t);
        if (warn) li.append(warn);
        li.append(statusControls(t, () => this.changed()));
        if (manager) li.append(link("Details and history", `#/projects/${projectId}/tasks/${t.id}`, "small"));
        list.append(li);
      }
    } catch (e) {
      if (seq !== this.seq || this.selected !== sel) return;
      if (await this.ws.onRefused(e)) return;
      list = el("p", `Tasks unavailable: ${message(e)}`, "form-error");
    }
    parts.push(list);
    const canCreate = manager && !historical && !flagged && sel.stored !== null && sel.stored.bim_object.status === "active";
    if (canCreate) {
      try {
        this.workers ??= (await api.members(projectId)).filter((m) => m.role === "worker");
      } catch {
        this.workers = [];
      }
      if (seq !== this.seq || this.selected !== sel) return;
      const details = el("details", undefined, "new-task");
      details.append(el("summary", "New task on this element"));
      details.append(
        newTaskForm({
          projectId,
          versionId: version.id,
          globalId: sel.globalId,
          workers: this.workers,
          onCreated: () => this.changed(),
        }),
      );
      parts.push(details);
    } else if (manager && !historical && sel.stored === null) {
      parts.push(el("p", "This element is not in the project's stored data, so tasks cannot be created on it.", "muted small"));
    }
    sel.section.replaceChildren(...parts);
  }

  private confirmForm(sel: Selected, version: Version): HTMLElement {
    const details = el("details", undefined, "confirm-identity");
    details.dataset.testid = "confirm-identity";
    details.append(el("summary", "Confirm identity…"));
    const note = el("textarea");
    note.rows = 2;
    note.maxLength = 2000;
    note.placeholder = "What did you check? (at least 20 characters)";
    note.setAttribute("aria-label", "Review note");
    const err = el("p", undefined, "form-error");
    const ok = button("Confirm it is the same element", () =>
      busy(ok, err, async () => {
        await api.confirmIdentity(version.model, sel.globalId, version.id, note.value);
        if (sel.stored) sel.stored = { ...sel.stored, bim_object: { ...sel.stored.bim_object, needs_review: false } };
        this.changed();
      }), "btn primary small");
    details.append(
      el("p", "Confirm only after checking, in this version, that the element is the one the existing tasks were created for. Confirmation is recorded with your name and note; tasks are not moved.", "muted small"),
      note,
      ok,
      err,
    );
    return details;
  }

  private changed() {
    this.onChanged();
    return this.ws.changed();
  }
}

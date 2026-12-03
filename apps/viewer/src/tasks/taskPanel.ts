/**
 * Tasks in the 3D view of a saved model: the side panel (view mode, legend, isolate) and the "Tasks on this
 * element" section of the selection panel. Colours come from the server's overlay for the caller's role.
 */
import { api, type Member, type StoredElement, type TaskOverlay, type Version } from "../api/client";
import type { ViewerEngine } from "../engine/ViewerEngine";
import { busy, button, el, link, message, select } from "../ui/dom";
import { STATUS_COLOR, STATUS_LABEL, STATUSES } from "./colors";
import { hasTasks, isManager, legendCounts, overlayColors, overlayScope } from "./model";
import { deadlineText, elementWarningLine, newTaskForm, PRIORITY_LABEL, statusBadge, statusControls } from "./taskViews";
import type { Workspace } from "./workspace";
import { readinessBadge } from "../logistics/views";

export type ViewMode = "tasks" | "off";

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
  private mode: ViewMode = "tasks";
  private isolated = false;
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
    this.mode = "tasks";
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
    this.isolated = false;
    this.workers = null;
    this.selected = null;
    this.panel.hidden = true;
    this.panel.replaceChildren();
    const eng = this.engine();
    if (eng) void eng.setTaskColors({}).catch(() => undefined);
  }

  /** The role changed: drop what the old role showed, then show what the new role may see. */
  private async reattach() {
    const version = this.version;
    const selected = this.selected;
    const eng = this.engine();
    this.overlay = null;
    this.workers = null;
    if (eng) await eng.setTaskColors({}).catch(() => undefined);
    if (this.isolated && eng) await eng.showAll().catch(() => undefined);
    this.isolated = false;
    if (selected) selected.section.replaceChildren();
    if (version) await this.refresh();
  }

  async refresh(): Promise<void> {
    const version = this.version;
    const scope = overlayScope(this.ws.role);
    const seq = this.seq;
    if (!version || !this.projectId) return;
    if (!scope) {
      this.overlay = null;
      this.render();
      await this.applyColors();
      if (this.selected) await this.fillElementSection(this.selected);
      return;
    }
    try {
      const [overlay, fresh] = await Promise.all([api.overlay(version.id, scope), api.version(version.id)]);
      if (seq !== this.seq) return;
      this.overlay = overlay;
      this.version = fresh;
      this.updatedAt = new Date();
    } catch (e) {
      if (seq === this.seq && !(await this.ws.onRefused(e))) this.renderError(message(e));
      return;
    }
    this.render();
    await this.applyColors();
    if (this.selected && seq === this.seq) await this.fillElementSection(this.selected);
  }

  private async applyColors() {
    const eng = this.engine();
    if (!eng) return;
    const colors = this.mode === "tasks" ? overlayColors(this.overlay) : {};
    await eng.setTaskColors(colors);
    if (this.isolated) {
      const ids = Object.keys(overlayColors(this.overlay));
      if (ids.length) await eng.isolate(ids);
      else {
        this.isolated = false;
        await eng.showAll();
      }
    }
  }

  private renderError(text: string) {
    this.panel.hidden = false;
    this.panel.replaceChildren(el("h2", "Tasks"), el("p", `Tasks unavailable: ${text}`, "form-error"));
  }

  private render() {
    const role = this.ws.role;
    const project = this.ws.project;
    if (!this.version || !project || !hasTasks(role)) {
      this.panel.hidden = true;
      this.panel.replaceChildren();
      return;
    }
    const overlay = this.overlay;
    this.panel.hidden = false;
    const mine = role === "worker";
    const head = el("h2", mine ? "My tasks in this model" : "Task progress in this model");
    const modeSel = select<ViewMode>(
      [
        ["tasks", mine ? "Show my tasks" : "Show project progress"],
        ["off", "No task colours"],
      ],
      this.mode,
      "Task colours",
    );
    modeSel.dataset.testid = "task-mode";
    modeSel.addEventListener("change", async () => {
      this.mode = modeSel.value as ViewMode;
      await this.applyColors();
      this.render();
    });
    const isolate = button(mine ? "Isolate my tasks" : "Isolate task elements", async () => {
      const eng = this.engine();
      const ids = Object.keys(overlayColors(this.overlay));
      if (!eng || !ids.length) return;
      this.isolated = true;
      await eng.isolate(ids);
      this.render();
    }, "btn small");
    isolate.disabled = !overlay?.available || !overlay.elements.length || this.isolated;
    const whole = button("Show whole building", async () => {
      this.isolated = false;
      await this.engine()?.showAll();
      this.render();
    }, "btn small");
    whole.disabled = !this.isolated;
    const tools = el("div", undefined, "task-tools");
    tools.append(modeSel, isolate, whole);

    const body: HTMLElement[] = [head, tools];
    if (overlay && !overlay.available) {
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
      " · ",
      link(mine ? "My tasks" : "All tasks", `#/projects/${project.id}/tasks`),
    );
    body.push(foot);
    this.panel.replaceChildren(...body);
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

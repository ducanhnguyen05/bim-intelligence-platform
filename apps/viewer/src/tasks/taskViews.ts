/** Task UI pieces shared by the 3D panel and the workspace pages. textContent only. */
import { api, ApiError, type Member, type Priority, type ProjectSummary, type ReadinessCounts, type Task, type TaskDetail, type TaskEventDto } from "../api/client";
import { READINESS_LABEL, READINESS_STATES } from "../logistics/views";
import { busy, button, el, labelled, message, select } from "../ui/dom";
import { STATUS_COLOR, STATUS_LABEL, STATUSES, type TaskStatus } from "./colors";
import { actionLabel, commentRequired, elementWarning, formatDate, formatPct, TRANSITIONS } from "./model";

export function statusBadge(status: TaskStatus): HTMLElement {
  const b = el("span", STATUS_LABEL[status], `status-badge ${status}`);
  b.dataset.status = status;
  const dot = el("span", undefined, "dot");
  dot.style.background = STATUS_COLOR[status];
  dot.setAttribute("aria-hidden", "true");
  b.prepend(dot);
  return b;
}

export const PRIORITY_LABEL: Record<Priority, string> = { low: "Low", normal: "Normal", high: "High" };

export function elementLabel(t: Task): string {
  return `${t.element.name ?? "(unnamed)"} · ${t.element.ifc_class}`;
}

/** ⚠ line for tasks whose element is removed or needs review, or null. */
export function elementWarningLine(t: Task): HTMLElement | null {
  const w = elementWarning(t);
  if (!w) return null;
  const p = el("p", `⚠ ${w}`, "task-warning");
  p.dataset.testid = "task-element-warning";
  return p;
}

/**
 * Buttons for the status changes allowed from the task's status. Blocking and reopening ask for a comment first.
 * `onDone` gets the updated task, or null when the task changed meanwhile (the caller reloads).
 */
export function statusControls(task: Task, onDone: (t: TaskDetail | null) => void | Promise<void>): HTMLElement {
  const wrap = el("div", undefined, "status-controls");
  wrap.dataset.testid = "status-controls";
  const buttons = el("div", undefined, "status-buttons");
  const form = el("div", undefined, "status-comment");
  form.hidden = true;
  const err = el("p", undefined, "form-error");
  const send = async (to: TaskStatus, comment = "") => {
    try {
      const updated = await api.setTaskStatus(task.id, task.row_version, to, comment);
      await onDone(updated);
    } catch (e) {
      if (e instanceof ApiError && e.code === "stale") {
        err.textContent = "Someone else changed this task. Showing the latest version.";
        await onDone(null);
      } else throw e;
    }
  };
  for (const to of TRANSITIONS[task.status]) {
    const b = button(actionLabel(task.status, to), async () => {
      if (!commentRequired(task.status, to)) return busy(b, err, () => send(to));
      // Ask for the comment first.
      form.replaceChildren();
      const text = el("textarea");
      text.rows = 2;
      text.maxLength = 2000;
      text.placeholder = to === "blocked" ? "What is blocking the work?" : "Why is the task being reopened?";
      text.setAttribute("aria-label", "Comment");
      const ok = button(actionLabel(task.status, to), () => {
        if (!text.value.trim()) {
          err.textContent = "A comment is required.";
          return;
        }
        return busy(ok, err, () => send(to, text.value));
      }, "btn primary small");
      const cancel = button("Cancel", () => {
        form.hidden = true;
        err.textContent = "";
      }, "btn small");
      form.append(text, ok, cancel);
      form.hidden = false;
      text.focus();
    }, `btn small status-to ${to}`);
    b.dataset.to = to;
    buttons.append(b);
  }
  wrap.append(buttons, form, err);
  return wrap;
}

/** The New task form for one element of the current version (owners and managers). */
export function newTaskForm(opts: {
  projectId: string;
  versionId: string;
  globalId: string;
  workers: Member[];
  onCreated: (t: TaskDetail) => void | Promise<void>;
}): HTMLFormElement {
  const form = el("form", undefined, "task-form");
  form.dataset.testid = "new-task-form";
  const title = el("input");
  title.required = true;
  title.maxLength = 200;
  const instructions = el("textarea");
  instructions.rows = 2;
  instructions.maxLength = 10000;
  const assignee = select<string>([["", "Unassigned"], ...opts.workers.map((w): [string, string] => [String(w.user_id), w.username])]);
  const deadline = el("input");
  deadline.type = "date";
  const priority = select<Priority>([["normal", "Normal"], ["high", "High"], ["low", "Low"]], "normal");
  const submit = el("button", "Create task", "btn primary");
  submit.type = "submit";
  const err = el("p", undefined, "form-error");
  form.append(
    labelled("Title", title),
    labelled("Instructions", instructions),
    labelled("Assign to worker", assignee),
    labelled("Deadline", deadline),
    labelled("Priority", priority),
    submit,
    err,
  );
  if (!opts.workers.length) form.insertBefore(el("p", "No workers in this project yet: the task will be unassigned.", "muted small"), submit);
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    void busy(submit, err, async () => {
      const t = await api.createTask(opts.projectId, {
        version_id: opts.versionId,
        global_id: opts.globalId,
        title: title.value,
        instructions: instructions.value,
        assignee_id: assignee.value ? Number(assignee.value) : null,
        deadline: deadline.value || null,
        priority: priority.value as Priority,
      });
      form.reset();
      await opts.onCreated(t);
    });
  });
  return form;
}

function describeChange(field: string, [from, to]: [unknown, unknown]): string {
  const v = (x: unknown) => {
    if (x === null || x === undefined || x === "") return "none";
    if (typeof x === "object") return (x as { redacted?: boolean; username?: string }).redacted ? "another worker" : ((x as { username?: string }).username ?? "?");
    if (field === "status") return STATUS_LABEL[x as TaskStatus] ?? String(x);
    return String(x);
  };
  return from === null && field !== "status" ? `${field}: ${v(to)}` : `${field}: ${v(from)} → ${v(to)}`;
}

function describeEvent(e: TaskEventDto): string {
  if (e.kind === "created") return "created the task";
  if (e.kind === "status") return `changed the status: ${describeChange("status", e.changes.status)}`;
  if (e.kind === "assignment") {
    const [, to] = e.changes.assignee ?? [null, null];
    return to ? `assigned the task to ${(to as { username: string }).username}` : "unassigned the task";
  }
  if (e.kind === "materials") return describeMaterials(e.changes as unknown as MaterialChange);
  return `edited ${Object.entries(e.changes).map(([f, c]) => describeChange(f, c)).join("; ")}`;
}

interface MaterialChange {
  material?: { code?: string; name?: string };
  action?: string;
  quantity?: [string | null, string];
  status?: [string | null, string];
  note?: [string, string];
  released?: string;
}

const REQUIREMENT_STATUS: Record<string, string> = {
  pending_review: "awaiting review",
  approved: "approved",
  changes_requested: "changes requested",
  cancelled: "cancelled",
};

/** A requirement change: quantities, review decisions and statuses only (no stock, suppliers or prices). */
function describeMaterials(c: MaterialChange): string {
  const what = c.material?.code ?? "a material";
  const q = c.quantity;
  switch (c.action) {
    case "added":
      return `requested ${q?.[1] ?? ""} × ${what}`;
    case "approve":
      return `approved the requirement for ${what}`;
    case "request_changes":
      return `requested changes to the requirement for ${what}`;
    case "cancelled":
      return `cancelled the requirement for ${what}${c.released ? ` (reservation of ${c.released} released)` : ""}`;
    default: {
      const parts: string[] = [];
      if (q) parts.push(`quantity ${q[0]} → ${q[1]}`);
      if (c.note) parts.push("note");
      if (c.status) parts.push(`now ${REQUIREMENT_STATUS[c.status[1]] ?? c.status[1]}`);
      if (c.released) parts.push(`${c.released} released`);
      return `changed the requirement for ${what}${parts.length ? `: ${parts.join(", ")}` : ""}`;
    }
  }
}

export function historyList(t: TaskDetail): HTMLElement {
  const wrap = el("section", undefined, "history");
  wrap.dataset.testid = "task-history";
  wrap.append(el("h4", "History"));
  if (t.earlier_events) wrap.append(el("p", `${t.earlier_events} earlier event(s) before your assignment are not shown.`, "muted small"));
  const ol = el("ol");
  for (const e of t.history) {
    const li = el("li");
    li.append(el("span", new Date(e.at).toLocaleString(), "muted small"), " ", el("strong", e.actor), ` ${describeEvent(e)}`);
    if (e.comment) li.append(el("div", `“${e.comment}”`, "comment"));
    ol.append(li);
  }
  wrap.append(ol);
  return wrap;
}

/** Summary cards: administrative (reported) progress next to verified progress. */
export function summaryCards(s: ProjectSummary): HTMLElement {
  const wrap = el("section", undefined, "summary");
  wrap.dataset.testid = "task-summary";
  const card = (label: string, value: string, cls = "", testid?: string) => {
    const c = el("div", undefined, `summary-card ${cls}`);
    c.append(el("div", value, "value"), el("div", label, "label"));
    if (testid) c.dataset.testid = testid;
    return c;
  };
  const cards = el("div", undefined, "summary-cards");
  cards.append(card("Tasks", String(s.total), "", "summary-total"));
  for (const st of STATUSES) {
    const c = card(STATUS_LABEL[st], String(s.by_status[st]), `status ${st}`, `summary-${st}`);
    c.style.borderTopColor = STATUS_COLOR[st];
    cards.append(c);
  }
  cards.append(
    card("Reported complete", formatPct(s.completion_pct), "", "summary-completion"),
    card("Verified complete", formatPct(s.verified_completion_pct), "", "summary-verified"),
    card("Overdue", String(s.overdue), s.overdue ? "alert" : ""),
    card("Unassigned", String(s.unassigned), s.unassigned ? "alert" : ""),
  );
  wrap.append(cards);
  if (s.readiness) wrap.append(readinessCards(s.readiness));
  const unverified = s.unverified_completed + s.unverified_open;
  if (unverified || s.needs_attention.removed_elements || s.needs_attention.needs_review) {
    const p = el("p", undefined, "task-warning");
    p.dataset.testid = "needs-attention";
    p.textContent =
      `⚠ Needs attention: ${s.needs_attention.removed_elements} task(s) on elements removed from the current model, ` +
      `${s.needs_attention.needs_review} on elements whose identity needs review. Their status is reported but the ` +
      `location cannot be verified, so they are left out of “Verified complete”.`;
    wrap.append(p);
  }
  return wrap;
}

/** Open tasks by material readiness, next to the status cards (and styled apart from them). */
export function readinessCards(r: ReadinessCounts): HTMLElement {
  const wrap = el("div", undefined, "summary-cards readiness-cards");
  wrap.dataset.testid = "readiness-summary";
  const card = (label: string, value: number, cls: string, state: string) => {
    const c = el("div", undefined, `summary-card readiness ${cls}`);
    c.dataset.state = state;
    c.append(el("div", String(value), "value"), el("div", label, "label"));
    return c;
  };
  for (const st of READINESS_STATES) wrap.append(card(READINESS_LABEL[st], r.by_state[st], st, st));
  wrap.append(card("Materials at risk", r.at_risk, r.at_risk ? "alert" : "", "at_risk"));
  const caption = el("p", "Material readiness of open tasks. Only reserved or issued material counts as ready.", "muted small");
  const box = el("div");
  box.append(caption, wrap);
  return box;
}

export function deadlineText(t: Task): string {
  return t.deadline ? `${formatDate(t.deadline)}${t.overdue ? " · overdue" : ""}` : "No deadline";
}

export { message };

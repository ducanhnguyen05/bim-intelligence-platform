/**
 * Task rules the UI needs, mirroring the backend (backend/tasks/services.py). The server decides; these only
 * avoid offering actions it would refuse.
 */
import type { Role, Task, TaskOverlay } from "../api/client";
import { STATUS_COLOR, STATUSES, type TaskStatus } from "./colors";

export const TRANSITIONS: Record<TaskStatus, TaskStatus[]> = {
  not_started: ["in_progress", "blocked", "completed"],
  in_progress: ["not_started", "blocked", "completed"],
  blocked: ["in_progress", "not_started", "completed"],
  completed: ["in_progress", "not_started"],
};

/** Blocking says what blocks the task; reopening says why. */
export function commentRequired(from: TaskStatus, to: TaskStatus): boolean {
  return to === "blocked" || from === "completed";
}

export const ACTION_LABEL: Record<TaskStatus, string> = {
  not_started: "Mark not started",
  in_progress: "Start work",
  blocked: "Report blocked",
  completed: "Mark completed",
};

export function actionLabel(from: TaskStatus, to: TaskStatus): string {
  if (from === "completed") return to === "in_progress" ? "Reopen (in progress)" : "Reopen (not started)";
  if (from === "blocked" && to === "in_progress") return "Resume work";
  return ACTION_LABEL[to];
}

export const isManager = (role: Role | null | undefined) => role === "owner" || role === "manager";
export const hasTasks = (role: Role | null | undefined) => isManager(role) || role === "worker";

/** Which task overlay the role may see: workers their own tasks, owners and managers the whole project. */
export const overlayScope = (role: Role | null | undefined): "mine" | "project" | null =>
  isManager(role) ? "project" : role === "worker" ? "mine" : null;

/** GlobalId -> colour for the 3D view; nothing for historical versions (the server says unavailable). */
export function overlayColors(overlay: TaskOverlay | null): Record<string, string> {
  if (!overlay?.available) return {};
  return Object.fromEntries(overlay.elements.map((e) => [e.global_id, STATUS_COLOR[e.status]]));
}

/** Elements per displayed status (the legend counts elements, as the colours do). */
export function legendCounts(overlay: TaskOverlay | null): Record<TaskStatus, number> {
  const counts = Object.fromEntries(STATUSES.map((s) => [s, 0])) as Record<TaskStatus, number>;
  if (overlay?.available) for (const e of overlay.elements) counts[e.status]++;
  return counts;
}

/** Why a task's element cannot be shown as a confirmed location, or null. */
export function elementWarning(task: Pick<Task, "element">): string | null {
  if (task.element.status === "removed") return "Element not in the current model version: status reported, location not verified.";
  if (task.element.needs_review) return "Element identity needs review: status reported, location not verified.";
  return null;
}

export function formatDate(iso: string | null): string {
  if (!iso) return "—";
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
}

export function formatPct(v: number | null): string {
  return v === null ? "—" : `${v.toLocaleString(undefined, { maximumFractionDigits: 1 })} %`;
}

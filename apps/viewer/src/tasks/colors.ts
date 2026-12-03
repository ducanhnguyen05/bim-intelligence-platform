/** Task status colours in the 3D view and the UI. Status is always also shown as text (legend, badges). */
export type TaskStatus = "not_started" | "in_progress" | "blocked" | "completed";

export const STATUSES: TaskStatus[] = ["not_started", "in_progress", "blocked", "completed"];

export const STATUS_COLOR: Record<TaskStatus, string> = {
  not_started: "#d32f2f", // red
  in_progress: "#f59e0b", // amber
  completed: "#2e7d32", // green
  blocked: "#7b1fa2", // purple
};

export const STATUS_LABEL: Record<TaskStatus, string> = {
  not_started: "Not started",
  in_progress: "In progress",
  blocked: "Blocked",
  completed: "Completed",
};

/** The temporary selection highlight: a colour no status uses. */
export const SELECTION_COLOR = "#06b6d4"; // cyan

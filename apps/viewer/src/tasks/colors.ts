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
/** The AI highlight layer (v0.5.0): a colour no status and not the selection uses. Shown with a legend. */
export const AI_HIGHLIGHT_COLOR = "#4f46e5"; // indigo

/**
 * The colour an element is drawn in, by the approved precedence: selection > AI highlight > task colour > its own
 * material (undefined). Both engines use this, so removing a layer always shows the one underneath again.
 */
export function composedColor(selected: boolean, aiHighlighted: boolean, taskColor: string | undefined): string | undefined {
  if (selected) return SELECTION_COLOR;
  if (aiHighlighted) return AI_HIGHLIGHT_COLOR;
  return taskColor;
}

import { describe, expect, it } from "vitest";
import type { TaskOverlay } from "../../src/api/client";
import { STATUS_COLOR } from "../../src/tasks/colors";
import { commentRequired, legendCounts, overlayColors, overlayScope, TRANSITIONS } from "../../src/tasks/model";

const overlay: TaskOverlay = {
  available: true,
  elements: [
    { global_id: "A", status: "blocked", counts: { blocked: 1, completed: 2 }, task_ids: ["1", "2", "3"] },
    { global_id: "B", status: "completed", counts: { completed: 1 }, task_ids: ["4"] },
    { global_id: "C", status: "not_started", counts: { not_started: 1 }, task_ids: ["5"] },
  ],
  suppressed: [{ global_id: "D", reason: "needs_review", task_ids: ["6"] }],
  removed: [{ global_id: "E", task_ids: ["7"] }],
};

describe("task rules", () => {
  it("matches the backend transition table (completed must be reopened before blocking)", () => {
    expect(TRANSITIONS.completed).not.toContain("blocked");
    for (const [from, to] of Object.entries(TRANSITIONS)) expect(to).not.toContain(from);
  });

  it("requires a comment to block or reopen", () => {
    expect(commentRequired("in_progress", "blocked")).toBe(true);
    expect(commentRequired("completed", "in_progress")).toBe(true);
    expect(commentRequired("not_started", "completed")).toBe(false);
  });

  it("shows workers their own tasks and managers the project", () => {
    expect(overlayScope("worker")).toBe("mine");
    expect(overlayScope("manager")).toBe("project");
    expect(overlayScope("owner")).toBe("project");
    expect(overlayScope("viewer")).toBeNull();
  });
});

describe("overlay colours", () => {
  it("colours only elements the server lists, by their aggregated status", () => {
    expect(overlayColors(overlay)).toEqual({
      A: STATUS_COLOR.blocked,
      B: STATUS_COLOR.completed,
      C: STATUS_COLOR.not_started,
    });
  });

  it("colours nothing on a historical version", () => {
    expect(overlayColors({ ...overlay, available: false, reason: "historical_version" })).toEqual({});
    expect(legendCounts({ ...overlay, available: false })).toEqual({ not_started: 0, in_progress: 0, blocked: 0, completed: 0 });
  });

  it("counts elements per shown status for the legend", () => {
    expect(legendCounts(overlay)).toEqual({ not_started: 1, in_progress: 0, blocked: 1, completed: 1 });
  });
});

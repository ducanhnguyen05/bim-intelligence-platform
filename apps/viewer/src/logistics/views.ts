/**
 * Material readiness pieces shared by the task pages, the 3D element panel and the Logistics workspace.
 *
 * Four things are always kept apart, in words and in layout:
 * - unapproved demand: what a manager requested and Logistics has not approved yet;
 * - estimated availability: a computed guess from stock and planned deliveries, never a promise;
 * - reserved: stock actually set aside for the task;
 * - issued: material already handed out for the task.
 * textContent only.
 */
import type { Readiness, ReadinessState } from "../api/client";
import type { Estimate, Requirement, RequirementStatus } from "../api/logistics";
import { formatDate } from "../tasks/model";
import { el } from "../ui/dom";

export const READINESS_LABEL: Record<ReadinessState, string> = {
  not_defined: "Materials not defined",
  not_required: "No materials needed",
  awaiting_review: "Materials awaiting review",
  not_ready: "Materials not ready",
  partial: "Materials partly ready",
  ready: "Materials ready",
};

const READINESS_ICON: Record<ReadinessState, string> = {
  not_defined: "○",
  not_required: "–",
  awaiting_review: "?",
  not_ready: "✕",
  partial: "◐",
  ready: "✓",
};

export const READINESS_STATES: ReadinessState[] = ["ready", "partial", "not_ready", "awaiting_review", "not_defined", "not_required"];

/** Text of a readiness badge. An unresolved element never reads as plain "Materials ready". */
export function readinessText(r: Readiness): string {
  if (!r.element_issue) return READINESS_LABEL[r.state];
  const where = r.element_issue === "removed" ? "element removed from the model" : "element identity unresolved";
  if (r.state === "ready") return `Materials allocated – ${where}`;
  return `${READINESS_LABEL[r.state]} – ${where}`;
}

/** Readiness as a text badge (icon + words), styled apart from the four task status colours. */
export function readinessBadge(r: Readiness | null | undefined): HTMLElement {
  if (!r) return el("span", "—", "muted");
  const b = el("span", undefined, `readiness-badge ${r.state}${r.element_issue ? " element-issue" : ""}`);
  b.dataset.readiness = r.state;
  b.dataset.testid = "readiness";
  const icon = el("span", READINESS_ICON[r.state], "icon");
  icon.setAttribute("aria-hidden", "true");
  b.append(icon, readinessText(r));
  if (r.at_risk) {
    const risk = el("span", "at risk", "risk");
    risk.title = "Deadline within 7 days (or passed) and materials not ready";
    b.append(risk);
  }
  return b;
}

export const REVIEW_LABEL: Record<RequirementStatus, string> = {
  pending_review: "Requested – awaiting Logistics review",
  approved: "Approved",
  changes_requested: "Changes requested by Logistics",
  cancelled: "Cancelled",
};

export function reviewChip(status: RequirementStatus): HTMLElement {
  const c = el("span", REVIEW_LABEL[status], `review-chip ${status}`);
  c.dataset.review = status;
  return c;
}

/** "4 pcs", "12.5 m". */
export const qty = (value: string, unit: string) => `${value} ${unit}`;

/** The estimate in words. Always says it is an estimate; never shows a past date as one. */
export function estimateText(e: Estimate | null, approved: boolean): string | null {
  if (!e) return null;
  const caveat = approved ? "" : " (if approved)";
  switch (e.source) {
    case "stock":
      return `Estimate${caveat}: in stock, not yet reserved for this task`;
    case "incoming":
      return `Estimate${caveat}: expected by ${formatDate(e.date)} from a planned delivery – not guaranteed`;
    case "overdue":
      return `Estimate${caveat}: delivery overdue – availability uncertain`;
    default:
      return `Estimate${caveat}: no delivery planned that covers it`;
  }
}

/**
 * One requirement: requested quantity (unapproved demand until approved), reserved, issued, missing, and the
 * estimate for the missing part on a separate line.
 */
export function requirementFigures(r: Requirement): HTMLElement {
  const unit = r.material.unit;
  const approved = r.status === "approved";
  const wrap = el("div", undefined, "req-figures");
  const cell = (label: string, value: string, cls: string) => {
    const c = el("span", undefined, `fig ${cls}`);
    c.dataset.fig = cls;
    c.append(el("span", label, "fig-label"), el("strong", qty(value, unit)));
    return c;
  };
  wrap.append(
    cell(approved ? "Required (approved)" : "Requested (not approved)", r.required, approved ? "required" : "unapproved"),
    cell("Reserved", r.reserved, "reserved"),
    cell("Issued", r.issued, "issued"),
    cell("Missing", r.missing, r.missing === "0" ? "missing none" : "missing"),
  );
  return wrap;
}

export function estimateLine(r: Requirement): HTMLElement | null {
  const text = estimateText(r.estimate, r.status === "approved");
  if (!text || r.missing === "0") return null;
  const p = el("p", text, `estimate ${r.estimate?.source ?? "none"}`);
  p.dataset.testid = "estimate";
  return p;
}

/** The review comment is a shared operational note between Logistics and the task's managers and worker. */
export function reviewCommentLine(r: Requirement): HTMLElement | null {
  if (!r.review_comment) return null;
  const p = el("p", undefined, "review-comment small");
  p.append(el("span", "Logistics note: ", "muted"), `“${r.review_comment}”`);
  return p;
}

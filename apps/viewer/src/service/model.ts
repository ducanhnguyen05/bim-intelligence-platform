/**
 * Service rules the interface needs, mirroring the backend (backend/service/). The server decides; these only
 * avoid offering what it would refuse. No DOM here.
 */
import type { Role } from "../api/client";
import type { BulkItem, ChecklistItem, DueFlag, ElementRow, OrderKind, OrderStatus, PlanUnit, Review, ServiceOverlay, ServiceState, WorkOrder } from "../api/service";

/** Owners and facility managers run the service work; a technician does the work assigned to them. */
export const managesService = (role: Role | null | undefined) => role === "owner" || role === "facility_manager";
export const hasService = (role: Role | null | undefined) => managesService(role) || role === "technician";

export const ACTIVE: OrderStatus[] = ["open", "in_progress", "blocked", "awaiting_review"];
export const ORDER_STATUSES: OrderStatus[] = [...ACTIVE, "completed", "cancelled"];
export const ORDER_KINDS: OrderKind[] = ["inspection", "corrective", "preventive"];

export const orderNumber = (n: number) => `WO-${n}`;

/** "assigned" is not a status of its own: it is an open order with an assignee. */
export function displayStatus(o: { status: OrderStatus; assignee: unknown }): OrderStatus | "assigned" {
  return o.status === "open" && o.assignee ? "assigned" : o.status;
}

export type WorkStep = "start" | "block" | "resume" | "submit";

/** The steps the assigned technician (or a manager acting for them) can take from this status. */
export function workSteps(o: Pick<WorkOrder, "status" | "assignee">): WorkStep[] {
  if (!o.assignee) return [];
  if (o.status === "open") return ["start"];
  if (o.status === "in_progress") return ["submit", "block"];
  if (o.status === "blocked") return ["resume"];
  return [];
}

export const isEditable = (s: OrderStatus) => s === "open" || s === "in_progress" || s === "blocked";
export const isAccepted = (r: Review) => r === "approved" || r === "not_required";
/** Only preventive work can be planned without a review. */
export const reviewIsOptional = (kind: OrderKind) => kind === "preventive";

/** Today in UTC, the date the server uses. */
export const today = (now = new Date()) => now.toISOString().slice(0, 10);

/** Checklist answers as entered: what is missing, as item ids (mandatory items need an answer, problems a note). */
export function checklistProblems(items: ChecklistItem[], answers: Map<number, { result: string; note: string }>): { unanswered: number[]; noteMissing: number[] } {
  const unanswered: number[] = [];
  const noteMissing: number[] = [];
  for (const i of items) {
    const a = answers.get(i.id);
    if (!a?.result) {
      if (i.mandatory) unanswered.push(i.id);
    } else if (!a.note.trim() && (a.result === "not_ok" || (a.result === "na" && i.mandatory))) noteMissing.push(i.id);
  }
  return { unanswered, noteMissing };
}

/** "Door" 7 → codes "DOOR-007", "DOOR-008", … skipping the ones already used in the list. */
export function suggestItems(elements: Pick<ElementRow, "global_id" | "name" | "ifc_class">[], prefix: string, start: number): BulkItem[] {
  const base = prefix.trim().toUpperCase().replace(/[-\s]+$/, "");
  return elements.map((e, i) => ({
    global_id: e.global_id,
    code: `${base}-${String(start + i).padStart(3, "0")}`,
    name: (e.name?.trim() || e.ifc_class).slice(0, 200),
  }));
}

/** "IfcDoor" or "IFCDOOR" → "DOOR": the suggested start of a code. */
export const codePrefix = (ifcClass: string) => ifcClass.replace(/^ifc/i, "").toUpperCase().slice(0, 16) || "ASSET";

/** Fields that changed, compared as the form shows them. */
export function changedFields<T extends object>(before: object, after: T): Partial<T> {
  return Object.fromEntries(
    Object.entries(after).filter(([k, v]) => JSON.stringify(v ?? null) !== JSON.stringify((before as Record<string, unknown>)[k] ?? null)),
  ) as Partial<T>;
}

/** Spaces, storeys and other places, and openings: the server does not register these as equipment. */
export const isPlace = (ifcClass: string) => /^ifc(project|site|building|buildingstorey|space|spatialzone|facility\w*|openingelement|openingstandardcase)$/i.test(ifcClass);

// --- CP2: maintenance plans and the service overlay ----------------------------------------------------------------

export const planNumber = (n: number) => `MP-${n}`;

/** The service colours in the 3D view: one map, the first state that applies (backend read.asset_state). Location
 * uncertain is never coloured, and "no plan" is neutral, never green. The state is also always shown as text. */
export const SERVICE_COLOR: Record<ServiceState, string> = {
  out_of_service: "#6b7280", // grey
  overdue: "#b91c1c", // dark red
  in_progress: "#f97316", // orange
  due_soon: "#facc15", // yellow
  up_to_date: "#16a34a", // green
  no_plan: "#cbd5e1", // light slate: registered, nothing planned
};

/** GlobalId -> colour; nothing for historical versions (the server says unavailable). */
export function serviceColors(overlay: ServiceOverlay | null): Record<string, string> {
  if (!overlay?.available) return {};
  return Object.fromEntries(overlay.elements.map((e) => [e.global_id, SERVICE_COLOR[e.state]]));
}

export type OverlayMode = "construction" | "service" | "none";

/** The colour layers a role may switch between in the 3D view: construction progress for owners, managers and
 * workers; service status for owners, facility managers and technicians; and none. Empty: no panel at all. */
export function overlayModes(role: Role | null | undefined): OverlayMode[] {
  const modes: OverlayMode[] = [];
  if (role === "owner" || role === "manager" || role === "worker") modes.push("construction");
  if (hasService(role)) modes.push("service");
  if (modes.length) modes.push("none");
  return modes;
}

/** The layer shown first: construction where the role has it (as before v0.6.0 CP2), else service. */
export const defaultMode = (role: Role | null | undefined): OverlayMode => overlayModes(role)[0] ?? "none";

/** "every 3 months", "every week" (English and Finnish through the i18n keys of the units). */
export function intervalKey(unit: PlanUnit, count: number): { key: `svc.unit.${PlanUnit}.${"one" | "many"}`; count: number } {
  return { key: `svc.unit.${unit}.${count === 1 ? "one" : "many"}`, count };
}

/** Which due-list flag is shown first for a row (its most urgent one). */
export const FLAG_ORDER: DueFlag[] = ["location_uncertain", "reset_needed", "overdue", "unassigned_or_blocked", "awaiting_review", "due_soon", "skipped", "disabled", "upcoming"];
export const firstFlag = (flags: DueFlag[]): DueFlag | null => FLAG_ORDER.find((f) => flags.includes(f)) ?? null;

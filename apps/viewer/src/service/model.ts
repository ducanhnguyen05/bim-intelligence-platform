/**
 * Service rules the interface needs, mirroring the backend (backend/service/). The server decides; these only
 * avoid offering what it would refuse. No DOM here.
 */
import type { Role } from "../api/client";
import type { BulkItem, ChecklistItem, ElementRow, OrderKind, OrderStatus, Review, WorkOrder } from "../api/service";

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

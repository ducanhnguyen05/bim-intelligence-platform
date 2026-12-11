/**
 * Logistics API (v0.4.0, ADR-004). The server shapes every response for the caller's role: managers and workers
 * never receive suppliers, delivery references, prices or the ledger, so the UI has nothing to hide.
 *
 * Quantities travel as decimal strings ("2.5", "20"); the UI shows them and never does arithmetic on them.
 */
import { type Page, type Priority, type Readiness, type ReadinessState, query, RawFile, request } from "./client";
import type { TaskStatus } from "../tasks/colors";

export type Unit = "pcs" | "m" | "m2" | "m3" | "kg";
export const UNITS: Unit[] = ["pcs", "m", "m2", "m3", "kg"];

export interface StockFigures {
  on_hand: string;
  reserved: string;
  available: string;
  /** Ordered and not yet received: never part of on hand or available. */
  incoming: string;
  overdue_incoming: string;
  next_expected: string | null;
  /** Missing on approved requirements of open tasks. */
  open_demand: string;
  shortage: string;
}

export interface Material extends StockFigures {
  id: string;
  code: string;
  name: string;
  unit: Unit;
  category: string;
  archived: boolean;
  // owners and logistics only
  description?: string;
  manufacturer?: string;
  manufacturer_code?: string;
  issued?: string;
  row_version?: number;
  incoming_lines?: (DeliveryLine & { delivery: DeliveryBrief })[];
}

export interface Estimate {
  /** stock: in stock, waiting for a reservation; incoming: a planned delivery; overdue: late, no date; none. */
  source: "stock" | "incoming" | "overdue" | "none";
  date: string | null;
}

export type RequirementStatus = "pending_review" | "approved" | "changes_requested" | "cancelled";

export interface Requirement {
  id: string;
  material: { id?: string; code: string; name: string; unit: Unit; archived?: boolean };
  required: string;
  reserved: string;
  issued: string;
  missing: string;
  status: RequirementStatus;
  note: string;
  review_comment: string;
  /** An estimate, never a commitment: only a reservation commits stock. */
  estimate: Estimate | null;
  // owners, managers and logistics
  available?: string | null;
  reviewed_by?: string | null;
  row_version?: number;
}

export interface TaskBrief {
  id: string;
  title: string;
  status: TaskStatus;
  priority: Priority;
  deadline: string | null;
  overdue: boolean;
  assignee: string | null;
  element: {
    model: { id: string; name: string };
    global_id: string;
    ifc_class: string;
    name: string | null;
    storey: string | null;
    status: "active" | "removed";
    needs_review: boolean;
  };
}

export interface TaskMaterials {
  task: TaskBrief;
  readiness: Readiness;
  materials_not_required: boolean;
  requirements: Requirement[];
}

export interface Txn {
  id: number;
  at: string;
  kind: TxnKind | "opening";
  material: { id: string; code: string; unit: Unit };
  on_hand_delta: string;
  reserved_delta: string;
  issued_delta: string;
  requirement: { id: string; task: { id: string; title: string } } | null;
  delivery_line: { id: string; delivery_reference: string } | null;
  reason: string;
  actor: string;
}

export type TxnKind = "receipt" | "correction" | "reserve" | "release" | "issue" | "return";

export interface DeliveryLine {
  id: string;
  material: { id: string; code: string; name: string; unit: Unit };
  ordered: string;
  received: string;
  remaining: string;
  expected_date: string;
  overdue: boolean;
  status: "open" | "partially_received" | "received" | "closed";
  unit_price: string | null;
  currency: string;
  closed_at: string | null;
  close_reason: string;
  row_version: number;
}

export interface DeliveryBrief {
  id: string;
  reference: string;
  supplier: { id: string; name: string };
}

export interface Delivery extends DeliveryBrief {
  note: string;
  created_at: string;
  status: DeliveryLine["status"];
  overdue: boolean;
  value: string | null;
  currency: string;
  lines: DeliveryLine[];
}

export interface Supplier {
  id: string;
  name: string;
}

export interface LogisticsSummary {
  materials: number;
  shortages: number;
  pending_reviews: number;
  changes_requested: number;
  incoming_lines: number;
  overdue_lines: number;
  tasks: { by_state: Record<ReadinessState, number>; at_risk: number };
  reservations_on_completed_tasks: number;
}

export interface Movement {
  transaction: Txn;
  replayed: boolean;
  material: Material;
  requirement?: Requirement | null;
  readiness?: Readiness;
  delivery_line?: DeliveryLine;
}

export interface ImportIssue {
  sheet: string;
  row: number | null;
  column: string | null;
  message: string;
}

export interface ImportSummary {
  materials_new: number;
  materials_updated: number;
  materials_unchanged: number;
  opening_stock: number;
  deliveries: number;
  delivery_lines: number;
  suppliers_new: number;
  errors: number;
  warnings: number;
}

export interface ImportRows {
  materials: { row: number; code: string; name: string; unit: Unit; action: "create" | "update" | "none"; changes?: Record<string, [string, string]> }[];
  opening: { row: number; code: string; quantity: string }[];
  deliveries: {
    reference: string;
    supplier: string;
    new_supplier: boolean;
    lines: { row: number; code: string; ordered: string; expected_date: string | null; unit_price: string | null }[];
  }[];
}

export interface MaterialImport {
  id: string;
  file_name: string;
  size_bytes: number;
  status: "preview" | "rejected" | "applied" | "expired";
  summary: ImportSummary;
  created_by: string | null;
  created_at: string;
  expires_at: string;
  applied_by: string | null;
  applied_at: string | null;
  /** What a confirmation names: the server applies its own stored rows, never rows sent by the browser. */
  digest: string;
  // detail only
  errors?: ImportIssue[];
  warnings?: ImportIssue[];
  rows?: ImportRows;
  currency?: string;
}

export type MaterialFields = Partial<Pick<Material, "name" | "category" | "description" | "manufacturer" | "manufacturer_code">>;

export interface NewDeliveryLine {
  material_id: string;
  ordered_quantity: string;
  expected_date: string;
  unit_price?: string | null;
}

export interface MovementBody {
  kind: TxnKind;
  quantity: string;
  requirement_id?: string;
  delivery_line_id?: string;
  material_id?: string;
  row_version?: number;
  reason?: string;
}

const XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";

/** A new id per user action: a repeated request (double click, retry) is recorded once. */
export function requestId(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  // randomUUID needs a secure context (HTTPS or localhost); getRandomValues does not.
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

export const logistics = {
  materials: (projectId: string, params: { q?: string; shortage?: boolean; include_archived?: boolean; page?: number } = {}) =>
    request<Page<Material>>(
      "GET",
      `/api/projects/${projectId}/materials/${query({
        q: params.q,
        shortage: params.shortage ? "1" : undefined,
        include_archived: params.include_archived ? "1" : undefined,
        page: params.page ? String(params.page) : undefined,
      })}`,
    ),
  material: (id: string) => request<Material>("GET", `/api/materials/${id}/`),
  createMaterial: (projectId: string, body: MaterialFields & { code: string; unit: Unit; name: string }) =>
    request<Material>("POST", `/api/projects/${projectId}/materials/`, body),
  updateMaterial: (id: string, rowVersion: number, fields: MaterialFields & { archived?: boolean }) =>
    request<Material>("PATCH", `/api/materials/${id}/`, { row_version: rowVersion, ...fields }),

  transactions: (projectId: string, params: { material?: string; page?: number } = {}) =>
    request<Page<Txn>>(
      "GET",
      `/api/projects/${projectId}/inventory/transactions/${query({ material: params.material, page: params.page ? String(params.page) : undefined })}`,
    ),
  move: (projectId: string, body: MovementBody, id = requestId()) =>
    request<Movement>("POST", `/api/projects/${projectId}/inventory/transactions/`, { ...body, request_id: id }),

  suppliers: (projectId: string) => request<Supplier[]>("GET", `/api/projects/${projectId}/suppliers/`),
  createSupplier: (projectId: string, name: string) => request<Supplier>("POST", `/api/projects/${projectId}/suppliers/`, { name }),
  deliveries: (projectId: string, params: { open?: boolean; overdue?: boolean; page?: number } = {}) =>
    request<Page<Delivery>>(
      "GET",
      `/api/projects/${projectId}/deliveries/${query({
        open: params.open ? "1" : undefined,
        overdue: params.overdue ? "1" : undefined,
        page: params.page ? String(params.page) : undefined,
      })}`,
    ),
  delivery: (id: string) => request<Delivery>("GET", `/api/deliveries/${id}/`),
  createDelivery: (projectId: string, body: { supplier_id: string; reference: string; note?: string; lines: NewDeliveryLine[] }) =>
    request<Delivery>("POST", `/api/projects/${projectId}/deliveries/`, body),
  updateLine: (id: string, rowVersion: number, body: { expected_date?: string; closed?: true; close_reason?: string }) =>
    request<DeliveryLine>("PATCH", `/api/delivery-lines/${id}/`, { row_version: rowVersion, ...body }),

  taskMaterials: (taskId: string) => request<TaskMaterials>("GET", `/api/tasks/${taskId}/materials/`),
  addRequirement: (taskId: string, body: { material_id: string; quantity: string; note?: string }) =>
    request<TaskMaterials>("POST", `/api/tasks/${taskId}/materials/`, body),
  updateRequirement: (id: string, rowVersion: number, body: { quantity?: string; note?: string }) =>
    request<TaskMaterials>("PATCH", `/api/requirements/${id}/`, { row_version: rowVersion, ...body }),
  cancelRequirement: (id: string, rowVersion: number) =>
    request<TaskMaterials>("POST", `/api/requirements/${id}/cancel/`, { row_version: rowVersion }),
  reviewRequirement: (id: string, rowVersion: number, decision: "approve" | "request_changes", comment = "") =>
    request<TaskMaterials>("POST", `/api/requirements/${id}/review/`, { row_version: rowVersion, decision, comment }),
  queue: (
    projectId: string,
    params: { review?: string; readiness?: string; material?: string; missing?: boolean; at_risk?: boolean; reserved_on_completed?: boolean; bim_object?: string; page?: number } = {},
  ) =>
    request<Page<TaskMaterials>>(
      "GET",
      `/api/projects/${projectId}/requirements/${query({
        review: params.review,
        readiness: params.readiness,
        material: params.material,
        bim_object: params.bim_object,
        missing: params.missing ? "1" : undefined,
        at_risk: params.at_risk ? "1" : undefined,
        reserved_on_completed: params.reserved_on_completed ? "1" : undefined,
        page: params.page ? String(params.page) : undefined,
      })}`,
    ),
  summary: (projectId: string) => request<LogisticsSummary>("GET", `/api/projects/${projectId}/logistics/summary/`),

  templateUrl: (projectId: string) => `/api/projects/${projectId}/imports/template/`,
  imports: (projectId: string, page = 1) => request<Page<MaterialImport>>("GET", `/api/projects/${projectId}/imports/${query({ page: page > 1 ? String(page) : undefined })}`),
  importDetail: (id: string) => request<MaterialImport>("GET", `/api/imports/${id}/`),
  /** Uploads a workbook for a preview. Nothing is applied until the preview is confirmed. */
  uploadImport: (projectId: string, bytes: Uint8Array, fileName: string) =>
    request<MaterialImport>("POST", `/api/projects/${projectId}/imports/`, new RawFile(bytes, fileName, XLSX)),
  /** Confirms the stored preview identified by its digest. No rows are sent: the server applies what it stored. */
  confirmImport: (id: string, digest: string) => request<MaterialImport>("POST", `/api/imports/${id}/confirm/`, { digest }),
};

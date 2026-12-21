/**
 * Client for the service endpoints (v0.6.0): assets, work orders, completion records and requests (CP1); maintenance
 * plans, the due list, location confirmation and the service overlay (CP2).
 * The server decides who sees and may do what. Fields marked "managers" are only sent to owners and facility
 * managers; a technician's answer does not contain them.
 */
import { type Page, type Priority, query, request, type Role } from "./client";
import { requestId } from "./logistics";

export { requestId };

export type AssetStatus = "in_service" | "out_of_service" | "retired";
export type Condition = "good" | "fair" | "poor" | "unknown";
export type ObservedCondition = Exclude<Condition, "unknown">;
export type Criticality = "normal" | "high";
export type OrderKind = "preventive" | "corrective" | "inspection";
export type OrderStatus = "open" | "in_progress" | "blocked" | "awaiting_review" | "completed" | "cancelled";
export type Review = "pending" | "approved" | "rejected" | "not_required";
export type RequestKind = "defect" | "clarification";
export type RequestStatus = "submitted" | "needs_clarification" | "accepted" | "answered" | "rejected" | "withdrawn";
export type Decision = "accept" | "answer" | "reject" | "clarify";
export type ChecklistResult = "ok" | "not_ok" | "na";
export type HeldReason = "element_removed" | "element_needs_review" | "element_reappeared";

export interface PersonRef {
  id: number;
  username: string;
}

export interface ServiceElement {
  bim_object_id: string;
  global_id: string;
  ifc_class: string;
  name: string | null;
  storey: string | null;
  model: { id: string; name: string };
}

export interface AssetLocation {
  held: boolean;
  reason: HeldReason | null;
}

export interface ServiceEventDto {
  id: number;
  at: string;
  kind: string;
  /** null: someone else (technicians are not told who). */
  actor: string | null;
  on_behalf_of?: string | null;
  /** Set when the scheduler wrote the event (actor is then null): "service_tick". */
  operation?: string | null;
  changes: Record<string, [unknown, unknown]>;
  comment: string;
}

export interface Asset {
  id: string;
  code: string;
  name: string;
  status: AssetStatus;
  condition: Condition;
  condition_on: string | null;
  criticality: Criticality;
  element: ServiceElement;
  location: AssetLocation;
  responsible: PersonRef | null;
  // managers
  open_orders?: number;
  overdue_orders?: number;
  row_version?: number;
  updated_at?: string;
}

/** Earlier accepted work on an asset as a technician sees it. Managers get full records instead. */
export interface PastWork {
  performed_on: string;
  kind: OrderKind;
  title: string;
  work_done: string;
  condition: Condition;
  defects: string;
  follow_up: string;
  amendments: { at: string; text: string }[];
}

interface AssetShort {
  id: string;
  code: string;
  name: string;
}

export interface AssetDetail extends Asset {
  manufacturer: string;
  model_number: string;
  serial_number: string;
  installed_on: string | null;
  commissioned_on: string | null;
  warranty_until: string | null;
  notes: string;
  history: (PastWork | CompletionRecord)[];
  // managers
  confirmed_version?: { id: string; number: number };
  retired_at?: string | null;
  replaced_by?: AssetShort | null;
  replaces?: AssetShort | null;
  created_by?: string | null;
  created_at?: string;
  orders?: { id: string; number: number; kind: OrderKind; title: string; status: OrderStatus; due_date: string | null; assignee: PersonRef | null }[];
  events?: ServiceEventDto[];
  plans?: Plan[];
  /** The element is back in the current version after it was missing: a manager may confirm the location. */
  location_confirmable?: boolean;
}

export interface ChecklistItem {
  id: number;
  text: string;
  mandatory: boolean;
}

export interface ChecklistAnswer extends ChecklistItem {
  result: ChecklistResult | null;
  note: string;
}

export interface WorkOrder {
  id: string;
  number: number;
  kind: OrderKind;
  title: string;
  priority: Priority;
  status: OrderStatus;
  due_date: string | null;
  overdue: boolean;
  assignee: PersonRef | null;
  review_required: boolean;
  row_version: number;
  completed_at: string | null;
  /** status, element and location are missing once a technician's work on it has ended. */
  asset: AssetShort & { status?: AssetStatus; element?: ServiceElement; location?: AssetLocation };
  /** The plan date this order was created for (orders from a plan only). */
  occurrence_date: string | null;
  // managers
  plan?: { id: string; number: number; title: string } | null;
}

export interface WorkOrderDetail extends WorkOrder {
  instructions: string;
  checklist: ChecklistItem[];
  started_at: string | null;
  records: CompletionRecord[];
  events: ServiceEventDto[];
  // managers
  created_by?: string | null;
  cancelled_at?: string | null;
  request?: { id: string; description: string; requester: string } | null;
  can_review?: boolean;
}

export interface Amendment {
  id: string;
  at: string;
  text: string;
  reason: string;
  author?: string;
}

export interface CompletionRecord {
  id: string;
  work_order: string;
  sequence: number;
  performed_on: string;
  submitted_at: string;
  work_done: string;
  condition: Condition;
  checklist: ChecklistAnswer[];
  defects: string;
  parts_text: string;
  minutes: number | null;
  follow_up: string;
  /** The order and asset as they were named when the work was submitted. */
  context: {
    order: { id: string; number: number; kind: OrderKind; title: string };
    asset: AssetShort;
  };
  review: Review;
  reviewed_at: string | null;
  review_note: string;
  own_work: boolean;
  on_behalf: boolean;
  amendments: Amendment[];
  // managers
  performed_by?: string;
  submitted_by?: string;
  reviewed_by?: string | null;
}

export interface ServiceRequest {
  id: string;
  kind: RequestKind;
  description: string;
  priority: Priority;
  status: RequestStatus;
  created_at: string;
  decided_at: string | null;
  decision_note: string;
  row_version: number;
  asset: AssetShort;
  source_order: { id: string; number: number; title: string };
  // managers
  requester?: string;
  decided_by?: string | null;
  work_order?: { id: string; number: number; status: OrderStatus } | null;
}

export interface ServiceRequestDetail extends ServiceRequest {
  events: ServiceEventDto[];
}

export interface ServiceSummary {
  role: Role;
  orders: Partial<Record<OrderStatus, number>>;
  overdue: number;
  requests: { submitted: number; needs_clarification: number };
  // managers
  unassigned?: number;
  assets?: { current: number; out_of_service: number; location_held: number };
  plans?: Record<PlanState | "reset_needed", number>;
  due?: Record<DueFlag, number>;
  scheduler?: SchedulerHealth;
}

// --- maintenance plans (CP2): owners and facility managers only -----------------------------------------------------

export type PlanKind = "preventive" | "inspection";
export type PlanBasis = "calendar" | "completion";
export type PlanUnit = "day" | "week" | "month" | "year";
export type PlanState = "enabled" | "paused" | "retired";
export type DueFlag = "overdue" | "due_soon" | "upcoming" | "awaiting_review" | "unassigned_or_blocked" | "skipped" | "location_uncertain" | "disabled" | "reset_needed";
export const DUE_FLAGS: DueFlag[] = ["overdue", "due_soon", "upcoming", "awaiting_review", "unassigned_or_blocked", "skipped", "location_uncertain", "disabled", "reset_needed"];

export interface PlanAsset extends AssetShort {
  status: AssetStatus;
  location: AssetLocation;
  global_id: string;
  model: string;
}

export interface PlanOrder {
  id: string;
  number: number;
  status: OrderStatus;
  due_date: string | null;
  occurrence_date: string | null;
  assignee: PersonRef | null;
  overdue: boolean;
  title?: string;
  kind?: OrderKind;
}

export interface Plan {
  id: string;
  number: number;
  kind: PlanKind;
  title: string;
  priority: Priority;
  review_required: boolean;
  default_assignee: PersonRef | null;
  basis: PlanBasis;
  interval: { unit: PlanUnit; count: number };
  first_due: string;
  lead_days: number;
  state: PlanState;
  next_due: string | null;
  /** When the plan's work is due next: its earliest unfinished order, or the next date it will create one for. */
  due: string | null;
  needs_reset: boolean;
  missed_total: number;
  asset: PlanAsset;
  orders: PlanOrder[];
  flags: DueFlag[];
  row_version: number;
  updated_at: string;
}

export interface PlanDetail extends Plan {
  instructions: string;
  checklist: ChecklistItem[];
  paused_at: string | null;
  retired_at: string | null;
  created_by: string | null;
  created_at: string;
  next_dates: PreviewDate[];
  history: PlanOrder[];
  events: ServiceEventDto[];
}

export interface PreviewDate {
  due: string;
  created_on: string;
  past?: boolean;
}

export interface PlanPreview {
  dates: PreviewDate[];
  skipped: { count: number; dates: string[]; more: number };
}

export interface PlanFields {
  title?: string;
  instructions?: string;
  checklist?: { text: string; mandatory: boolean }[];
  priority?: Priority;
  review_required?: boolean;
  default_assignee_id?: number | null;
  lead_days?: number;
}

export interface NewPlan extends PlanFields {
  kind: PlanKind;
  basis: PlanBasis;
  interval_unit: PlanUnit;
  interval_count: number;
  first_due: string;
  title: string;
}

export interface DueRow {
  type: "plan" | "order";
  plan?: Plan;
  order?: PlanOrder;
  due: string | null;
  flags: DueFlag[];
  asset: PlanAsset;
}

export interface DueList {
  today: string;
  soon_days: number;
  counts: Record<DueFlag, number>;
  results: DueRow[];
}

export interface SchedulerHealth {
  last_tick: string | null;
  late: boolean;
  reference_date?: string;
  source?: string;
  orders_created?: number;
  skipped_occurrences?: number;
  failures?: number;
}

export type ServiceState = "out_of_service" | "overdue" | "in_progress" | "due_soon" | "up_to_date" | "no_plan";
export const SERVICE_STATES: ServiceState[] = ["out_of_service", "overdue", "in_progress", "due_soon", "up_to_date", "no_plan"];

export interface ServiceOverlay {
  available: boolean;
  reason?: "historical_version";
  scope?: "project" | "mine";
  version?: string;
  soon_days?: number;
  counts?: Record<ServiceState, number>;
  elements: { asset_id: string; code: string; name: string; global_id: string; state: ServiceState }[];
  uncertain: { asset_id: string; code: string; name: string; global_id: string; reason: HeldReason }[];
}

export interface ServicePeople {
  technicians: (PersonRef & { active_orders: number })[];
  responsible: PersonRef[];
}

export interface AssetFields {
  code?: string;
  name?: string;
  manufacturer?: string;
  model_number?: string;
  serial_number?: string;
  notes?: string;
  installed_on?: string | null;
  commissioned_on?: string | null;
  warranty_until?: string | null;
  status?: Exclude<AssetStatus, "retired">;
  condition?: Condition;
  criticality?: Criticality;
  responsible_id?: number | null;
}

export interface OrderFields {
  title?: string;
  instructions?: string;
  checklist?: { text: string; mandatory: boolean }[];
  priority?: Priority;
  due_date?: string | null;
  assignee_id?: number | null;
  review_required?: boolean;
}

export interface BulkItem {
  global_id: string;
  code: string;
  name: string;
}

export interface BulkResult extends BulkItem {
  ok: boolean;
  reason: { code: string; detail: string } | null;
}

export interface Submission {
  performed_on: string;
  work_done: string;
  condition: ObservedCondition;
  checklist: { id: number; result: ChecklistResult; note: string }[];
  defects: string;
  parts_text: string;
  minutes: number | null;
  follow_up: string;
}

/** One element of a model version, as the element list returns it. */
export interface ElementRow {
  global_id: string;
  ifc_class: string;
  name: string | null;
  storey_global_id: string | null;
  storey_name: string | null;
  is_spatial: boolean;
}

type Params = Record<string, string | undefined>;
const p = (projectId: string) => `/api/projects/${projectId}`;

export const service = {
  summary: (projectId: string) => request<ServiceSummary>("GET", `${p(projectId)}/service/summary/`),
  people: (projectId: string) => request<ServicePeople>("GET", `${p(projectId)}/service/people/`),

  assets: (projectId: string, params: Params = {}) => request<Page<Asset>>("GET", `${p(projectId)}/assets/${query(params)}`),
  asset: (id: string) => request<AssetDetail>("GET", `/api/assets/${id}/`),
  registerAsset: (projectId: string, body: { version_id: string; global_id: string } & AssetFields) =>
    request<AssetDetail>("POST", `${p(projectId)}/assets/`, body),
  previewAssets: (projectId: string, versionId: string, items: BulkItem[]) =>
    request<{ items: BulkResult[] }>("POST", `${p(projectId)}/assets/bulk/`, { mode: "preview", version_id: versionId, items }),
  confirmAssets: (projectId: string, versionId: string, items: BulkItem[]) =>
    request<{ assets: Asset[] }>("POST", `${p(projectId)}/assets/bulk/`, { mode: "confirm", version_id: versionId, items }),
  updateAsset: (id: string, rowVersion: number, fields: AssetFields) =>
    request<AssetDetail>("PATCH", `/api/assets/${id}/`, { row_version: rowVersion, ...fields }),
  retireAsset: (id: string, rowVersion: number, reason: string) =>
    request<AssetDetail>("POST", `/api/assets/${id}/retire/`, { row_version: rowVersion, reason }),
  replaceAsset: (id: string, rowVersion: number, reason: string, fields: AssetFields) =>
    request<AssetDetail>("POST", `/api/assets/${id}/replace/`, { row_version: rowVersion, reason, ...fields }),

  orders: (projectId: string, params: Params = {}) => request<Page<WorkOrder>>("GET", `${p(projectId)}/work-orders/${query(params)}`),
  order: (id: string) => request<WorkOrderDetail>("GET", `/api/work-orders/${id}/`),
  createOrder: (projectId: string, body: { asset_id: string; kind: OrderKind; title: string } & OrderFields) =>
    request<WorkOrderDetail>("POST", `${p(projectId)}/work-orders/`, body),
  updateOrder: (id: string, rowVersion: number, fields: OrderFields) =>
    request<WorkOrderDetail>("PATCH", `/api/work-orders/${id}/`, { row_version: rowVersion, ...fields }),
  /** `onBehalfOf`: the assigned technician's id when a manager records the step for them. */
  setOrderStatus: (id: string, rowVersion: number, status: "in_progress" | "blocked" | "cancelled", comment = "", onBehalfOf?: number) =>
    request<WorkOrderDetail>("POST", `/api/work-orders/${id}/status/`, { row_version: rowVersion, status, comment, on_behalf_of: onBehalfOf }),
  submitOrder: (id: string, rowVersion: number, body: Submission, onBehalfOf?: number) =>
    request<WorkOrderDetail>("POST", `/api/work-orders/${id}/submit/`, { row_version: rowVersion, ...body, on_behalf_of: onBehalfOf }),
  reviewOrder: (id: string, rowVersion: number, decision: "approve" | "reject", note: string) =>
    request<WorkOrderDetail>("POST", `/api/work-orders/${id}/review/`, { row_version: rowVersion, decision, note }),

  records: (projectId: string, params: Params = {}) =>
    request<Page<CompletionRecord>>("GET", `${p(projectId)}/service-records/${query(params)}`),
  record: (id: string) => request<CompletionRecord>("GET", `/api/service-records/${id}/`),
  amend: (id: string, text: string, reason: string) =>
    request<CompletionRecord>("POST", `/api/service-records/${id}/amendments/`, { text, reason }),

  requests: (projectId: string, params: Params = {}) =>
    request<Page<ServiceRequest>>("GET", `${p(projectId)}/service-requests/${query(params)}`),
  request: (id: string) => request<ServiceRequestDetail>("GET", `/api/service-requests/${id}/`),
  /** `id` is made once per form, so a double click or a retry is recorded once. */
  report: (projectId: string, id: string, body: { work_order_id: string; kind: RequestKind; description: string; priority: Priority }) =>
    request<ServiceRequestDetail>("POST", `${p(projectId)}/service-requests/`, { request_id: id, ...body }),
  decide: (id: string, rowVersion: number, decision: Decision, note: string, order?: OrderFields) =>
    request<ServiceRequestDetail>("POST", `/api/service-requests/${id}/decide/`, { row_version: rowVersion, decision, note, order }),
  reply: (id: string, rowVersion: number, text: string) =>
    request<ServiceRequestDetail>("POST", `/api/service-requests/${id}/reply/`, { row_version: rowVersion, text }),
  withdraw: (id: string, rowVersion: number, reason: string) =>
    request<ServiceRequestDetail>("POST", `/api/service-requests/${id}/withdraw/`, { row_version: rowVersion, reason }),

  elements: (versionId: string, params: Params = {}) => request<Page<ElementRow>>("GET", `/api/versions/${versionId}/elements/${query(params)}`),

  confirmLocation: (assetId: string, rowVersion: number, versionId: string, reason: string) =>
    request<AssetDetail>("POST", `/api/assets/${assetId}/confirm-location/`, { row_version: rowVersion, version_id: versionId, reason }),
  assetPlans: (assetId: string) => request<{ results: Plan[] }>("GET", `/api/assets/${assetId}/plans/`),
  previewPlan: (assetId: string, body: NewPlan) =>
    request<{ preview: PlanPreview }>("POST", `/api/assets/${assetId}/plans/`, { ...body, preview: true }),
  createPlan: (assetId: string, body: NewPlan) => request<PlanDetail & { preview: PlanPreview }>("POST", `/api/assets/${assetId}/plans/`, body),
  plans: (projectId: string, params: Params = {}) => request<Page<Plan>>("GET", `${p(projectId)}/maintenance-plans/${query(params)}`),
  plan: (id: string) => request<PlanDetail>("GET", `/api/maintenance-plans/${id}/`),
  updatePlan: (id: string, rowVersion: number, fields: PlanFields) =>
    request<PlanDetail>("PATCH", `/api/maintenance-plans/${id}/`, { row_version: rowVersion, ...fields }),
  setPlanState: (id: string, rowVersion: number, state: PlanState, reason: string) =>
    request<PlanDetail>("POST", `/api/maintenance-plans/${id}/state/`, { row_version: rowVersion, state, reason }),
  previewSchedule: (id: string, rowVersion: number, body: { first_due: string; interval_unit?: PlanUnit; interval_count?: number; reason: string }) =>
    request<{ preview: PlanPreview }>("POST", `/api/maintenance-plans/${id}/schedule/`, { row_version: rowVersion, ...body, preview: true }),
  reschedule: (id: string, rowVersion: number, body: { first_due: string; interval_unit?: PlanUnit; interval_count?: number; reason: string }) =>
    request<PlanDetail>("POST", `/api/maintenance-plans/${id}/schedule/`, { row_version: rowVersion, ...body }),
  due: (projectId: string, flag?: DueFlag) => request<DueList>("GET", `${p(projectId)}/service/due/${query({ flag })}`),
  overlay: (versionId: string) => request<ServiceOverlay>("GET", `/api/versions/${versionId}/service-overlay/`),
};

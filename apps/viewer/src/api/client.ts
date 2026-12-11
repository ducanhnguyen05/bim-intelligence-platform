/**
 * Typed client for the BIM Intelligence Platform backend (same origin, /api).
 * Session cookie auth; state-changing requests carry Django's CSRF token from the csrftoken cookie.
 * Used only for signed-in features. The guest viewer never sends model data through it.
 */
import type { TaskStatus } from "../tasks/colors";

export type { TaskStatus };

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string | undefined,
    message: string,
    /** The parsed error body, for endpoints that return more than a code (e.g. the proposal's card). */
    public body?: unknown,
  ) {
    super(message);
  }
}

export interface Me {
  authenticated: boolean;
  id?: number;
  username?: string;
  signup_enabled: boolean;
}

export type Role = "owner" | "manager" | "logistics" | "worker" | "viewer" | "facility_manager" | "technician";

export interface Project {
  id: string;
  name: string;
  description: string;
  role: Role | null;
  model_count: number;
  created_at: string;
}

export type VersionStatus = "queued" | "processing" | "ready" | "ready_with_warnings" | "failed";

export interface VersionBrief {
  id: string;
  number: number;
  status: VersionStatus;
  original_filename: string;
  uploaded_at: string;
  ifc_schema: string;
}

export interface IfcModelDto {
  id: string;
  project: string;
  name: string;
  current_version: VersionBrief | null;
  latest_version: VersionBrief | null;
}

export interface VersionError {
  stage: string;
  code: string;
  message: string;
}

export interface Version extends VersionBrief {
  model: string;
  is_current: boolean;
  uploaded_by: string | null;
  size_bytes: number;
  sha256: string;
  attempts: number;
  error: VersionError | null;
  warnings: { code: string; message?: string }[];
  stats: { elements?: number; records?: number };
}

type Sets = Record<string, Record<string, string | number | boolean | null>>;

export interface StoredElement {
  version: string;
  global_id: string;
  step_id: number;
  ifc_class: string;
  predefined_type: string | null;
  name: string | null;
  description: string | null;
  type_class: string | null;
  type_name: string | null;
  container_class: string | null;
  container_name: string | null;
  storey_name: string | null;
  materials: { instance: string[]; type: string[] };
  psets: Sets;
  type_psets: Sets;
  qtos: Sets;
  type_qtos: Sets;
  /** Elements in this version's file that carried this GlobalId (> 1: ambiguous). */
  duplicate_count: number;
  bim_object: {
    id: string;
    status: "active" | "removed";
    first_version: number;
    last_seen_version: number;
    /** The reference may now stand for a different physical element; a person has to confirm it. */
    needs_review: boolean;
    review_reasons: ReviewReason[];
  };
}

export interface ReviewReason {
  code: "duplicate_global_id" | "class_changed" | string;
  version: number;
  from?: string;
  to?: string;
  elements?: number;
}

export const USABLE: VersionStatus[] = ["ready", "ready_with_warnings"];

// ---- v0.3.0: members and tasks ----------------------------------------------------------------

export type Priority = "low" | "normal" | "high";

export interface Member {
  user_id: number;
  username: string;
  role: Role;
  open_task_count: number;
  /** Active service work orders; only sent to owners and facility managers. */
  open_work_order_count?: number;
}

/** What a role change or removal released: work that now needs somebody else. Service counts only when not zero. */
export interface Released {
  unassigned_tasks: number;
  unassigned_work_orders?: number;
  cleared_responsibilities?: number;
}

export interface TaskElement {
  bim_object_id: string;
  global_id: string;
  ifc_class: string;
  name: string | null;
  storey: string | null;
  status: "active" | "removed";
  needs_review: boolean;
}

export interface Task {
  id: string;
  title: string;
  status: TaskStatus;
  priority: Priority;
  deadline: string | null;
  overdue: boolean;
  assignee: { id: number; username: string } | null;
  model: { id: string; name: string };
  element: TaskElement;
  created_on_version: string;
  row_version: number;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
  /** A manager marked the task as needing no materials. */
  materials_not_required: boolean;
  /** Material readiness (v0.4.0), independent of the task status. */
  readiness: Readiness | null;
}

export type ReadinessState = "not_defined" | "not_required" | "awaiting_review" | "not_ready" | "partial" | "ready";

export interface Readiness {
  state: ReadinessState;
  /** Requirements still short of their quantity. */
  missing_count: number;
  at_risk: boolean;
  /** The element's identity is unresolved: materials may be allocated, the location is not verified. */
  element_issue: "removed" | "needs_review" | null;
}

export interface ReadinessCounts {
  by_state: Record<ReadinessState, number>;
  at_risk: number;
}

export interface TaskEventDto {
  id: number;
  at: string;
  kind: "created" | "status" | "assignment" | "edit" | "materials";
  actor: string;
  changes: Record<string, [unknown, unknown]>;
  comment: string;
}

export interface TaskDetail extends Task {
  instructions: string;
  created_by: string | null;
  history: TaskEventDto[];
  /** Events before the caller's assignment (workers): counted, not shown. */
  earlier_events: number;
}

export interface Page<T> {
  count: number;
  next: string | null;
  previous: string | null;
  results: T[];
}

export type StatusCounts = Record<TaskStatus, number>;

export interface ProjectSummary {
  total: number;
  by_status: StatusCounts;
  completion_pct: number | null;
  verified_completion_pct: number | null;
  unverified_completed: number;
  unverified_open: number;
  overdue: number;
  blocked: number;
  unassigned: number;
  needs_attention: { removed_elements: number; needs_review: number };
  /** Open tasks by material readiness. */
  readiness?: ReadinessCounts;
}

export interface MySummary {
  total: number;
  by_status: StatusCounts;
  overdue: number;
  next_deadlines: { id: string; title: string; deadline: string; status: TaskStatus }[];
  readiness?: ReadinessCounts;
}

export interface OverlayElement {
  global_id: string;
  status: TaskStatus;
  counts: Partial<StatusCounts>;
  task_ids: string[];
}

export interface TaskOverlay {
  available: boolean;
  reason?: "historical_version";
  detail?: string;
  elements: OverlayElement[];
  suppressed: { global_id: string; reason: "needs_review"; task_ids: string[] }[];
  removed: { global_id: string; task_ids: string[] }[];
}

export interface NewTask {
  version_id: string;
  global_id: string;
  title: string;
  instructions?: string;
  assignee_id?: number | null;
  deadline?: string | null;
  priority?: Priority;
}

export type TaskEdit = Partial<Pick<NewTask, "title" | "instructions" | "deadline" | "priority" | "assignee_id">> & {
  materials_not_required?: boolean;
};

export type TaskFilters = Partial<
  Record<"status" | "assignee" | "priority" | "model" | "storey" | "overdue" | "global_id" | "readiness" | "at_risk" | "page", string>
>;

export const query = (params: Record<string, string | undefined>) => {
  const q = new URLSearchParams(Object.entries(params).filter((e): e is [string, string] => !!e[1]));
  return q.toString() ? `?${q}` : "";
};

function cookie(name: string): string | null {
  const m = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
  return m ? decodeURIComponent(m[1]) : null;
}

async function csrfToken(): Promise<string> {
  const existing = cookie("csrftoken");
  if (existing) return existing;
  const r = await fetch("/api/auth/csrf", { credentials: "same-origin" });
  const body = (await r.json()) as { csrfToken: string };
  return body.csrfToken;
}

/** A file sent as the raw request body (the backend accepts no multipart or form requests). */
export class RawFile {
  constructor(
    readonly bytes: Uint8Array,
    readonly name: string,
    readonly type = "application/octet-stream",
  ) {}
}

export async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  let payload: BodyInit | undefined;
  if (body instanceof RawFile) {
    headers["Content-Type"] = body.type;
    headers["X-File-Name"] = encodeURIComponent(body.name);
    payload = body.bytes as BlobPart as BodyInit;
  } else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  if (method !== "GET") headers["X-CSRFToken"] = await csrfToken();
  const r = await fetch(path, { method, headers, body: payload, credentials: "same-origin", signal });
  if (r.status === 204) return undefined as T;
  const data: unknown = (r.headers.get("Content-Type") ?? "").includes("json") ? await r.json() : null;
  if (!r.ok) {
    const d = (data ?? {}) as { detail?: unknown; code?: string };
    // Field errors ({field: message}) name the field; anything else gets a generic message.
    const field = Object.entries(d).find(([k, v]) => k !== "code" && (typeof v === "string" || (Array.isArray(v) && typeof v[0] === "string")));
    const message =
      typeof d.detail === "string" ? d.detail : field ? `${field[0]}: ${String(field[1])}` : `Request failed (HTTP ${r.status}).`;
    throw new ApiError(r.status, d.code, message, data);
  }
  return data as T;
}

export const api = {
  me: () => request<Me>("GET", "/api/auth/me"),
  login: (username: string, password: string) => request<Me>("POST", "/api/auth/login", { username, password }),
  register: (username: string, password: string) => request<Me>("POST", "/api/auth/register", { username, password }),
  logout: () => request<void>("POST", "/api/auth/logout"),

  projects: () => request<Project[]>("GET", "/api/projects/"),
  project: (id: string) => request<Project>("GET", `/api/projects/${id}/`),
  createProject: (name: string) => request<Project>("POST", "/api/projects/", { name }),
  models: (projectId: string) => request<IfcModelDto[]>("GET", `/api/projects/${projectId}/models/`),
  createModel: (projectId: string, name: string) =>
    request<IfcModelDto>("POST", `/api/projects/${projectId}/models/`, { name }),

  versions: (modelId: string) => request<Version[]>("GET", `/api/models/${modelId}/versions/`),
  version: (id: string) => request<Version>("GET", `/api/versions/${id}/`),
  retry: (id: string) => request<Version>("POST", `/api/versions/${id}/retry/`, {}),
  /** Uploads a file to a model. Only ever called from an explicit user action. */
  upload: (modelId: string, bytes: Uint8Array, fileName: string) =>
    request<Version>("POST", `/api/models/${modelId}/versions/`, new RawFile(bytes, fileName)),
  fileBytes: async (versionId: string): Promise<Uint8Array> => {
    const r = await fetch(`/api/versions/${versionId}/file`, { credentials: "same-origin" });
    if (!r.ok) throw new ApiError(r.status, undefined, `Could not download the model (HTTP ${r.status}).`);
    return new Uint8Array(await r.arrayBuffer());
  },
  model: (id: string) => request<IfcModelDto>("GET", `/api/models/${id}/`),

  members: (projectId: string) => request<Member[]>("GET", `/api/projects/${projectId}/members/`),
  addMember: (projectId: string, username: string, role: Role) =>
    request<Member>("POST", `/api/projects/${projectId}/members/`, { username, role }),
  changeRole: (projectId: string, userId: number, role: Role) =>
    request<{ member: Member } & Released>("PATCH", `/api/projects/${projectId}/members/${userId}/`, { role }),
  removeMember: (projectId: string, userId: number) =>
    request<Released>("DELETE", `/api/projects/${projectId}/members/${userId}/`),

  tasks: (projectId: string, filters: TaskFilters = {}) =>
    request<Page<Task>>("GET", `/api/projects/${projectId}/tasks/${query(filters)}`),
  task: (id: string) => request<TaskDetail>("GET", `/api/tasks/${id}/`),
  createTask: (projectId: string, body: NewTask) => request<TaskDetail>("POST", `/api/projects/${projectId}/tasks/`, body),
  updateTask: (id: string, rowVersion: number, edit: TaskEdit) =>
    request<TaskDetail>("PATCH", `/api/tasks/${id}/`, { row_version: rowVersion, ...edit }),
  setTaskStatus: (id: string, rowVersion: number, status: TaskStatus, comment = "") =>
    request<TaskDetail>("POST", `/api/tasks/${id}/status/`, { row_version: rowVersion, status, comment }),
  summary: (projectId: string) => request<ProjectSummary>("GET", `/api/projects/${projectId}/tasks/summary/`),
  mySummary: (projectId: string) => request<MySummary>("GET", `/api/projects/${projectId}/tasks/mine/summary/`),
  overlay: (versionId: string, scope: "mine" | "project") =>
    request<TaskOverlay>("GET", `/api/versions/${versionId}/task-overlay/?scope=${scope}`),
  confirmIdentity: (modelId: string, globalId: string, versionId: string, note: string) =>
    request<unknown>("POST", `/api/models/${modelId}/objects/${encodeURIComponent(globalId)}/confirm-identity/`, {
      version_id: versionId,
      note,
    }),

  /** Stored element data, or null if the version has no element with this GlobalId. */
  element: async (versionId: string, globalId: string): Promise<StoredElement | null> => {
    try {
      return await request<StoredElement>("GET", `/api/versions/${versionId}/elements/${encodeURIComponent(globalId)}/`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) return null;
      throw e;
    }
  },
};

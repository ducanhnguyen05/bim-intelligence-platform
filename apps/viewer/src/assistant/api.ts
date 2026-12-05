/** The assistant endpoints (v0.5.0, ADR-005). Answers, cards and viewer targets are built by the server. */
import { request } from "../api/client";

export interface ProviderInfo {
  name: "local" | "fake";
  model: string;
  label: string;
  /** false for the scripted test provider, which must never pass for AI. */
  is_ai: boolean;
}

export interface AssistantStatus {
  /** The server has the assistant switched on at all (AI_ENABLED and a provider). */
  server: boolean;
  enabled: boolean;
  code: string | null;
  tools: string[];
  provider: ProviderInfo | null;
  available: boolean;
  /** The propose_* tools of the caller's role (offered only when a question asks for a change). */
  proposal_tools?: string[];
  proposal_minutes?: number;
}

// ---- proposals (CP3): prepared by the assistant, confirmed or rejected only by a click ------------------------

export type ProposalKind = "create_task" | "update_task" | "reserve_material";
export type ProposalState = "pending" | "confirmed" | "rejected" | "expired" | "failed";
type Pair = [string, string];

export interface CreateTaskPreview {
  title: string;
  element: { name: string | null; ifc_class: string; global_id: string; storey: string | null; model: string; version: number | null };
  assignee: string | null;
  deadline: string | null;
  priority: string;
  initial_status: string;
  instructions: string | null;
  warnings: { code: string; tasks?: string[] }[];
}

export interface UpdateTaskPreview {
  task: { title: string; status: string; element: string; element_name: string | null };
  changes: { field: string; from: string | null; to: string | null }[];
  comment: string | null;
  warnings: { code: string }[];
}

export interface ReservationPreview {
  task: { title: string; status: string };
  requirement: { code: string; name: string; unit: string; required: string; reserved: Pair; issued: string; missing: Pair };
  quantity: string;
  stock: { on_hand: Pair; reserved: Pair; available: Pair };
  readiness: Pair;
  note: string;
  warnings: { code: string }[];
}

export interface TaskResult {
  task: { id: string; title: string; status: string; priority: string; deadline: string | null; assignee: string | null; row_version: number; material_readiness: string };
  events: number[];
}

export interface ReservationResult {
  txn: string;
  replayed: boolean;
  requirement: { reserved: string; issued: string; missing: string; row_version: number };
  stock: { on_hand: string; reserved: string; available: string };
  readiness: string;
  task_id: string;
}

interface CardBase {
  id: string;
  state: ProposalState;
  sequence: number;
  created_at: string;
  expires_at: string;
  /** Computed by the server, so the countdown does not depend on the browser's clock. */
  seconds_left: number;
  failure_code: string | null;
  /** The failure means the target changed after the proposal was made. */
  stale: boolean;
  decided_at: string | null;
}

export type ProposalCard =
  | (CardBase & { kind: "create_task"; preview: CreateTaskPreview; result: TaskResult | null })
  | (CardBase & { kind: "update_task"; preview: UpdateTaskPreview; result: TaskResult | null })
  | (CardBase & { kind: "reserve_material"; preview: ReservationPreview; result: ReservationResult | null });

export interface ElementCard {
  kind: "element";
  model: { id: string; name: string };
  version: string | null;
  version_number: number | null;
  global_id: string;
  ifc_class: string;
  name: string | null;
  storey: string | null;
  has_geometry: boolean | null;
  identity: "verified" | "needs_review" | "removed";
}

export interface TaskCard {
  kind: "task";
  title: string;
  status: string;
  priority: string;
  deadline: string | null;
  overdue: boolean;
  assignee: string | null;
  material_readiness: { state: string; missing_requirements: number; at_risk: boolean };
  element: ElementCard;
}

export interface MaterialCard {
  kind: "material";
  code: string;
  name: string;
  unit: string;
  category: string | null;
  on_hand: string;
  reserved: string;
  available: string;
  incoming: string;
  overdue_incoming: string;
  next_expected: string | null;
  shortage: string;
}

export interface DeliveryLineCard {
  kind: "delivery_line";
  reference: string;
  supplier: string;
  material_code: string;
  material_name: string;
  unit: string;
  ordered: string;
  received: string;
  remaining: string;
  expected_date: string;
  overdue: boolean;
  status: string;
}

export interface ModelCard {
  kind: "model";
  id: string;
  name: string;
  current_version: number | null;
}

export type Card = TaskCard | ElementCard | MaterialCard | DeliveryLineCard | ModelCard;

export interface Target {
  ref: string;
  model: string;
  version: string;
  global_id: string;
}

export interface Skipped {
  ref: string;
  reason: string;
}

export type ViewerActionType = "highlight" | "isolate" | "focus";

export interface OfferedTargets {
  /** "suggestion": the question asked for a 3D action and the model suggested these; "references": cited objects. */
  source: "suggestion" | "references";
  suggested: ViewerActionType | null;
  requested: boolean;
  targets: Target[];
  skipped: Skipped[];
  more: number;
}

export interface Usage {
  model_calls: number;
  tool_calls: number;
  repairs: number;
  input_tokens: number;
  output_tokens: number;
  max_prompt_tokens: number;
  duration_ms: number;
  tools: { name: string; outcome: string; ms: number; records: number }[];
}

export interface Answer {
  run_id: string;
  status: "answered" | "no_data" | "not_permitted" | "needs_clarification" | "refused";
  language: "en" | "fi";
  answer: { text: string; segments: ({ text: string } | { ref: string })[] };
  references: Record<string, Card>;
  evidence: string[];
  viewer_targets: OfferedTargets;
  uncertainty: "none" | "partial" | "high";
  unavailable: { topic: string; reason: string }[];
  conversation: string;
  provider: ProviderInfo;
  usage: Usage;
  /** The proposals this answer prepared (CP3), each to be confirmed or rejected on its own. */
  proposals?: ProposalCard[];
  /** The question asked for a change (CP3): the panel states how many proposals the server stored. */
  operation?: boolean;
  /** Which workflow answered (CP3.1). */
  workflow?: Workflow;
  /** One outcome per requested operation, decided by the server (CP3.1). */
  operations?: Outcome[];
  /** The drafts of this conversation that still wait for information, after this answer (CP3.1). */
  drafts?: DraftView[];
}

// ---- operations and drafts (CP3.1): the server's outcome per requested change ---------------------------------

export type Workflow = "read_only" | "operational" | "operational_to_read" | "draft_action" | "chat_confirmation";
export type OutcomeState =
  | "prepared"
  | "already_pending"
  | "needs_input"
  | "choose"
  | "not_permitted"
  | "not_found"
  | "invalid"
  | "unsupported"
  | "too_many"
  | "unclear"
  | "cancelled";
/** What a draft can still ask for: a field, the target ("target") or what to change ("change"). */
export type DraftField =
  | "title"
  | "instructions"
  | "status"
  | "comment"
  | "priority"
  | "deadline"
  | "assignee"
  | "quantity"
  | "material"
  | "additional_task"
  | "target"
  | "change";

export interface Outcome {
  n: number;
  kind: ProposalKind | "other";
  state: OutcomeState;
  /** The task or element as the server resolved it in the user's scope (never the model's words). */
  target: string | null;
  /** The user's words for the target, only while the operation waits for an answer. */
  words: string | null;
  /** The stored proposal (prepared, already_pending): its card is the only way to confirm. */
  proposal: string | null;
  /** The open draft that waits for the missing information (needs_input, choose). Never confirmable. */
  draft: number | null;
  missing: DraftField[];
  /** Model-written proposals for a missing text field, applied only if the user accepts or edits them. */
  suggestions: { field: DraftField; text: string; ai_generated: true }[];
  candidates: { ref: string; label: string }[];
  choice: "target" | "material" | "assignee" | null;
  reason: string | null;
  detail: Record<string, unknown>;
  changes: { field: string; from: string | null; to: string | null }[];
  summary: Record<string, string>;
}

export interface DraftView {
  id: number;
  kind: ProposalKind;
  missing: DraftField[];
  choice: "target" | "material" | "assignee" | null;
  /** Seconds until the server drops the draft. */
  expires_in: number;
}

/** A click on a draft's controls: no model is involved; the server checks the value like any other input. */
export type DraftAction =
  | { draft: number; action: "accept"; field: DraftField }
  | { draft: number; action: "set"; field: DraftField; value: string | boolean }
  | { draft: number; action: "choose"; choice: string }
  | { draft: number; action: "cancel" };

export interface ViewerContext {
  version: string;
  selected?: string;
}

export interface AskBody {
  question: string;
  language: "en" | "fi";
  conversation?: string | null;
  run_id: string;
  viewer?: ViewerContext;
  /** CP3.1: a draft's controls instead of a question (question is then empty). */
  draft_action?: DraftAction;
}

export const assistantApi = {
  status: (projectId: string) => request<AssistantStatus>("GET", `/api/projects/${projectId}/assistant/`),
  ask: (projectId: string, body: AskBody, signal?: AbortSignal) =>
    request<Answer>("POST", `/api/projects/${projectId}/assistant/ask/`, body, signal),
  cancel: (runId: string) => request<unknown>("POST", `/api/assistant/runs/${runId}/cancel/`, {}),
  targets: (projectId: string, conversation: string, refs: string[]) =>
    request<{ targets: Target[]; skipped: Skipped[]; more: number }>("POST", `/api/projects/${projectId}/assistant/targets/`, {
      conversation,
      refs,
    }),
  pending: (projectId: string) => request<{ proposals: ProposalCard[] }>("GET", `/api/projects/${projectId}/assistant/proposals/`),
  confirm: (id: string) => request<{ proposal: ProposalCard; executed: boolean }>("POST", `/api/assistant/proposals/${id}/confirm/`, {}),
  reject: (id: string) => request<{ proposal: ProposalCard }>("POST", `/api/assistant/proposals/${id}/reject/`, {}),
};

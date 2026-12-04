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
}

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
}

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
};

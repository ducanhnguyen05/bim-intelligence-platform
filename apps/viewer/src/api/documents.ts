/**
 * Client for operational documents (v0.6.0 CP3.1, ADR-007): the library, revisions, links, search, equipment types
 * and the asset's warranty. The server decides who sees what: fields marked "managers" are only sent to owners and
 * facility managers. PDFs are opened through the API only (session cookie, no token in any address).
 */
import { type Page, query, RawFile, request } from "./client";
import type { AssetDetail } from "./service";

export type Category =
  | "manual"
  | "om_package"
  | "datasheet"
  | "warranty"
  | "commissioning"
  | "inspection"
  | "maintenance_report"
  | "building_instruction"
  | "drawing"
  | "other";
export type Language = "fi" | "en" | "sv" | "other";
export type Audience = "managers" | "technicians";
export type SystemTag = "" | "hvac" | "plumbing" | "electrical" | "fire_safety" | "envelope" | "other";
export type ReviewState = "draft" | "in_review" | "published" | "rejected" | "superseded" | "withdrawn" | "discarded";
export type ExtractionState = "queued" | "running" | "deferred" | "ready" | "partial" | "no_text" | "unsupported" | "failed";
export type RevisionAction = "submit" | "publish" | "reject" | "discard" | "retry";

export const CATEGORIES: Category[] = ["manual", "datasheet", "warranty", "commissioning", "inspection", "maintenance_report", "building_instruction", "drawing", "om_package", "other"];
export const LANGUAGES: Language[] = ["fi", "en", "sv", "other"];
export const TAGS: SystemTag[] = ["", "hvac", "plumbing", "electrical", "fire_safety", "envelope", "other"];
export const PENDING: ExtractionState[] = ["queued", "running", "deferred"];
export const PUBLISHABLE: ExtractionState[] = ["ready", "partial", "no_text"];

export interface DocMeta {
  title: string;
  category: Category;
  language: Language;
  issuer: string;
  audience: Audience;
  system_tag: SystemTag;
}

export interface Revision extends DocMeta {
  id: string;
  number: number;
  original_title: string;
  original_reference: string;
  issued_on: string | null;
  review_state: ReviewState;
  extraction_state: ExtractionState;
  page_count: number | null;
  pages_with_text: number | null;
  size_bytes: number;
  published_at: string | null;
  // managers
  origin?: "import" | "technician_report";
  source_reference?: string;
  original_filename?: string;
  uploaded_by?: string;
  uploaded_at?: string;
  submitted_at?: string | null;
  decided_by?: string | null;
  decided_at?: string | null;
  decision_reason?: string;
  ended_at?: string | null;
  ended_by?: string | null;
  end_reason?: string;
  extraction_code?: string;
  extraction_detail?: string;
  extraction_attempts?: number;
  extracted_at?: string | null;
  engine?: string;
  text_chars?: number | null;
  accepted_scope?: Record<string, unknown> | null;
  row_version?: number;
}

export type LinkKind = "project" | "equipment_type" | "asset" | "work_order";

export interface DocLink {
  kind: LinkKind;
  id?: string;
  code?: string;
  name?: string;
  number?: number;
  title?: string;
  // managers
  link_id?: string;
  created_by?: string;
  created_at?: string;
}

export interface DocItem extends DocMeta {
  id: string;
  status: "active" | "archived";
  current_revision: Revision | null;
  links: DocLink[];
  // managers
  pending_revision?: Revision | null;
  row_version?: number;
  updated_at?: string;
}

export interface DocDetail extends DocItem {
  // managers
  revisions?: Revision[];
  archived_at?: string | null;
  archived_by?: string | null;
  created_at?: string;
  created_by?: string | null;
  warranty_of?: { id: string; code: string; name: string; revision: string }[];
}

export interface DocEvent {
  at: string;
  kind: string;
  actor: string | null;
  operation: string | null;
  revision: number | null;
  changes: Record<string, unknown>;
  reason: string;
}

export interface DocSummary {
  documents: number;
  published: number;
  drafts: number;
  in_review: number;
  processing: number;
  failed: number;
  used_bytes: number;
  quota_bytes: number;
  max_upload_bytes: number;
}

export interface SearchHit {
  document: string;
  title: string;
  category: Category;
  revision: string;
  revision_number: number;
  page: number;
  label: string;
  quality: "text" | "partial" | "no_text";
  snippet: string;
}

export interface SearchResult {
  query: string;
  count: number;
  page: number;
  page_size: number;
  has_more: boolean;
  results: SearchHit[];
  documents: { id: string; title: string; category: Category; revision: string }[];
  markers: [string, string];
}

export interface PageText {
  page: number;
  label: string;
  quality: "text" | "partial" | "no_text";
  has_images: boolean;
  text: string;
}

export interface EquipmentType {
  id: string;
  code: string;
  name: string;
  manufacturer: string;
  model_designation: string;
  notes: string;
  assets: number;
  documents: number;
  row_version: number;
}

export interface EquipmentTypeDetail extends EquipmentType {
  asset_list: { id: string; code: string; name: string; status: string }[];
  events: DocEvent[];
}

export interface TypeRef {
  id: string;
  code: string;
  name: string;
  manufacturer: string;
  model_designation: string;
}

export interface WarrantyEvidence {
  state: "current" | "needs_review";
  reasons: ("superseded" | "withdrawn" | "not_current" | "archived" | "unlinked" | "not_warranty")[];
}

/** The asset detail with the fields that come with documents (CP3-D8). */
export interface AssetWithDocs extends AssetDetail {
  equipment_type: TypeRef | null;
  warranty_from: string | null;
  // managers
  warranty_issuer?: string;
  warranty_contact?: string;
  warranty_source?: { document: string; title: string; revision: string; number: number } | null;
  warranty_evidence?: WarrantyEvidence | null;
}

export type DocFilters = Partial<Record<"category" | "language" | "system_tag" | "asset" | "status" | "state" | "q" | "page", string>>;
export type NewMeta = Partial<DocMeta> & { original_title?: string; original_reference?: string; issued_on?: string | null; source_reference?: string };

const enc = (meta: object) => encodeURIComponent(JSON.stringify(meta));

export const documents = {
  list: (projectId: string, f: DocFilters = {}) => request<Page<DocItem>>("GET", `/api/projects/${projectId}/documents/${query(f)}`),
  summary: (projectId: string) => request<DocSummary>("GET", `/api/projects/${projectId}/documents/summary/`),
  search: (projectId: string, q: string, page = 1, f: DocFilters = {}) =>
    request<SearchResult>("GET", `/api/projects/${projectId}/documents/search/${query({ ...f, q, page: String(page) })}`),
  /** Uploads a PDF as a new document. Only ever called from an explicit user action. */
  upload: (projectId: string, bytes: Uint8Array, fileName: string, meta: NewMeta) =>
    request<DocDetail>("POST", `/api/projects/${projectId}/documents/?meta=${enc(meta)}`, new RawFile(bytes, fileName, "application/pdf")),
  uploadRevision: (id: string, rowVersion: number, bytes: Uint8Array, fileName: string, meta: NewMeta) =>
    request<DocDetail>("POST", `/api/documents/${id}/revisions/?row_version=${rowVersion}&meta=${enc(meta)}`, new RawFile(bytes, fileName, "application/pdf")),
  get: (id: string) => request<DocDetail>("GET", `/api/documents/${id}/`),
  history: (id: string) => request<{ events: DocEvent[] }>("GET", `/api/documents/${id}/history/`),
  correct: (id: string, rowVersion: number, fields: Partial<DocMeta>, reason: string, applies = false) =>
    request<DocDetail>("PATCH", `/api/documents/${id}/`, { row_version: rowVersion, reason, applies, ...fields }),
  link: (id: string, rowVersion: number, target: { kind: LinkKind; id?: string }, applies: boolean, reason: string) =>
    request<DocDetail>("POST", `/api/documents/${id}/links/`, { row_version: rowVersion, target, applies, reason }),
  unlink: (linkId: string, rowVersion: number, reason: string) =>
    request<DocDetail>("POST", `/api/document-links/${linkId}/remove/`, { row_version: rowVersion, reason }),
  withdraw: (id: string, rowVersion: number, reason: string) => request<DocDetail>("POST", `/api/documents/${id}/withdraw/`, { row_version: rowVersion, reason }),
  archive: (id: string, rowVersion: number, reason: string) => request<DocDetail>("POST", `/api/documents/${id}/archive/`, { row_version: rowVersion, reason }),

  revision: (id: string) => request<Revision>("GET", `/api/document-revisions/${id}/`),
  editRevision: (id: string, rowVersion: number, fields: NewMeta) => request<Revision>("PATCH", `/api/document-revisions/${id}/`, { row_version: rowVersion, ...fields }),
  act: (id: string, action: RevisionAction, rowVersion: number, body: { applies?: boolean; same_product?: boolean; reason?: string; note?: string } = {}) =>
    request<Revision>("POST", `/api/document-revisions/${id}/${action}/`, { row_version: rowVersion, ...body }),
  pages: (id: string, from = 1) => request<{ revision: string; page_count: number | null; from: number; pages: PageText[] }>("GET", `/api/document-revisions/${id}/pages/?from=${from}`),
  /** The PDF in the browser's own viewer (at a page with #page=N), or as a download. Same-origin, session only. */
  fileUrl: (revisionId: string, opts: { download?: boolean; page?: number } = {}) =>
    `/api/document-revisions/${revisionId}/file${opts.download ? "?download=1" : ""}${opts.page ? `#page=${opts.page}` : ""}`,

  types: (projectId: string) => request<{ equipment_types: EquipmentType[] }>("GET", `/api/projects/${projectId}/equipment-types/`),
  type: (id: string) => request<EquipmentTypeDetail>("GET", `/api/equipment-types/${id}/`),
  createType: (projectId: string, fields: Pick<EquipmentType, "code" | "name" | "manufacturer" | "model_designation"> & { notes?: string }) =>
    request<EquipmentTypeDetail>("POST", `/api/projects/${projectId}/equipment-types/`, fields),
  updateType: (id: string, rowVersion: number, fields: Partial<Pick<EquipmentType, "code" | "name" | "manufacturer" | "model_designation" | "notes">>, reason = "") =>
    request<EquipmentTypeDetail>("PATCH", `/api/equipment-types/${id}/`, { row_version: rowVersion, reason, ...fields }),

  asset: (assetId: string) => request<AssetWithDocs>("GET", `/api/assets/${assetId}/`),
  assignType: (assetId: string, rowVersion: number, typeId: string | null, confirmMismatch = false, reason = "") =>
    request<AssetWithDocs>("POST", `/api/assets/${assetId}/equipment-type/`, { row_version: rowVersion, equipment_type: typeId, confirm_mismatch: confirmMismatch, reason }),
  setWarranty: (assetId: string, rowVersion: number, fields: { warranty_from?: string | null; warranty_until?: string | null; warranty_issuer?: string; warranty_contact?: string; source_revision_id?: string | null }, reason = "") =>
    request<AssetWithDocs>("POST", `/api/assets/${assetId}/warranty/`, { row_version: rowVersion, reason, ...fields }),
  forAsset: (assetId: string) => request<{ documents: DocItem[] }>("GET", `/api/assets/${assetId}/documents/`),
  forOrder: (orderId: string) => request<{ documents: DocItem[] }>("GET", `/api/work-orders/${orderId}/documents/`),
};

/** Splits a snippet at the server's markers into text and highlighted parts (rendered with textContent only). */
export function snippetParts(snippet: string, markers: [string, string]): { text: string; hit: boolean }[] {
  const [start, stop] = markers;
  const out: { text: string; hit: boolean }[] = [];
  let rest = snippet;
  while (rest.length) {
    const i = rest.indexOf(start);
    if (i < 0) {
      out.push({ text: rest, hit: false });
      break;
    }
    if (i > 0) out.push({ text: rest.slice(0, i), hit: false });
    const j = rest.indexOf(stop, i + start.length);
    const end = j < 0 ? rest.length : j;
    out.push({ text: rest.slice(i + start.length, end), hit: true });
    rest = j < 0 ? "" : rest.slice(j + stop.length);
  }
  return out.filter((p) => p.text.length);
}

/** Human size: 1.2 MB. */
export function sizeText(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} kB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
}

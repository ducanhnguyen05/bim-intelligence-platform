# ADR-007: Service documents: revisions, review, links, text search and warranty evidence

- Status: **proposed for owner review** (v0.6.0 CP3.1, 2026-12-22). Decisions CP3-D1 to CP3-D12 were approved by the
  owner on 2026-12-22 ([cp30-approved-decisions.md](../service/cp30-approved-decisions.md)); this ADR records how they
  were built.
- Code: `backend/documents/` (`models.py`, `policy.py`, `services.py`, `storage.py`, `extraction.py`, `pdf_child.py`,
  `search.py`, `read.py`, `api.py`, `checks.py`, `synthetic.py`, migrations `0001`–`0002`, commands `documents_check`,
  `seed_harbour_documents`), `backend/service/migrations/0005_asset_type_and_warranty_source.py`, `projects/access.py`,
  `projects/locks.py`, `bim/worker.py`; viewer: `apps/viewer/src/api/documents.ts`, `src/service/documentPages.ts`
- Tests: `backend/tests/test_documents_*.py`, `test_permissions.py`; viewer: `tests/unit/documents.test.ts`,
  `tests/e2e/service-documents.spec.ts`; Compose: `deploy/tests/smoke.py documents`
- API: [backend/README.md](../../backend/README.md#service-documents-v060-cp31)

## Context

A building in operation is run from its manuals, data sheets, warranty certificates and inspection records. Facility
managers need them in one place, linked to the equipment they concern. Technicians need the right manual at the job,
and nothing else. A document is evidence: it must be clear later which revision was in force, who published it, what it
was confirmed to apply to, and why it was withdrawn. CP3.0 compared the options; the owner approved the scope (CP3-D1 to
D12): operational documents only (Flow A), PDF only, pypdf as the only new dependency, no AI, no OCR, no deletion.

## Decision

### Who sees what

| Capability (`access.CAN`) | Owner | Facility Manager | Service Technician | Manager, Worker, Logistics, Viewer |
|---|---|---|---|---|
| `documents.view` | everything | everything | current published revision, technicians' audience, linked to their unfinished work | – (403) |
| `documents.manage` (upload, link, review, publish, withdraw, types, warranty) | yes | yes | – | – |

`documents/policy.py` is the only place that decides visibility; every surface (lists, counts, search, pages, file,
history, asset and order panels, warranty source) goes through it, and reads membership, order and links again on each
request. A technician's access ends on the next request after the order is completed, cancelled or reassigned, the link
is removed, the type changes, or the revision is superseded or withdrawn. Anything outside their scope is `404`, so
nothing confirms that it exists. A technician sees only the links that make a document visible to them: a shared type
manual reveals no other asset, order or assignee. Combined O&M packages (`om_package`) are for managers only.

### Data

- **Document**: title, category, language, issuer, audience, system tag, status (`active`, `archived`) and a pointer to
  its current revision. One domain (`service`) in CP3.1.
- **DocumentRevision**: one uploaded PDF. Its bytes never change. It carries its own metadata, a review state (`draft`,
  `in_review`, `published`, `rejected`, `superseded`, `withdrawn`, `discarded`) and an extraction state. Publication
  writes `accepted_scope` once: the metadata, links, applicability confirmation and extraction result that were accepted.
  Later corrections of the document do not change it. One unpublished revision per document at a time.
- **DocumentBlob**: the bytes, content-addressed by SHA-256 **per project**. The same PDF uploaded twice in a project is
  stored once; the same PDF in two projects is stored twice, so a project never learns about another one's files.
  Quota is charged per revision (`size_bytes`), whether or not the bytes were shared (logical quota).
- **DocumentPage**: extracted text of one physical page, its printed label and a quality flag, with a `tsvector`.
- **DocumentLink**: to the building (project), an equipment type, an asset or a work order. Links are set by people;
  nothing is inferred from class, name or geometry. Removed links keep their row with who and why.
- **EquipmentType**: a verified product (code, manufacturer, model designation). A person assigns it to an asset after
  checking the nameplate; a mismatch with the asset's manufacturer or model number needs an explicit confirmation.
- **DocumentEvent**: append-only history with person, time and reason.
- **Service asset** additions: `equipment_type`, `warranty_from`, `warranty_issuer`, `warranty_contact` and
  `warranty_source` (a revision). `warranty_until` stays the canonical end date (CP3-D8).

Database triggers refuse deletes of every document table, changes of stored bytes, a revision's document or project,
edits of a revision's metadata once it left draft, changes of `accepted_scope`, a current revision that is not the
document's published one, page rewrites, cross-project links, changes to an archived document, and an equipment type
or warranty source from another project on an asset. (That a warranty source is a published warranty certificate is
checked by the service layer.) A project with documents cannot be deleted (`409
has_documents`); CP3-D10 keeps all history and bytes.

### Lifecycle

Upload (owner or facility manager) → queued draft → text extraction by the worker → optional review by another owner or
facility manager (`submit`) → **publish** after the publisher confirms that the document applies to everything it is
linked to, and, for a later revision, that it is the same product. The previous revision becomes `superseded`.
Withdraw leaves the document without a current revision; archive withdraws and freezes it. Imports may be self-published
after that confirmation (CP3-D3); a technician's report would need a different reviewer (`own_report`; the report flow
itself, S8, is deferred). A file that failed or is not supported can neither be published nor sent for review.

### Warranty evidence

An asset has one primary warranty (CP3-D8). Its source is a published warranty certificate revision of the same
project. When that revision is superseded or withdrawn, the document archived, unlinked from the asset, or recategorised,
the asset shows **needs review** with the reasons. The dates and the pointer stay as they were; a person decides.

### Extraction

The worker runs extraction between IFC jobs. Each PDF is read by `pdf_child.py` in a separate process: `python -I -B`,
a minimal environment, working directory `/`, resource limits (address space `DOCUMENT_EXTRACT_MEMORY_MB`, CPU time, no
file writes, 32 file descriptors, no core dumps), killed with its parent, and a wall-clock deadline. It writes JSON lines;
the parent validates them, normalises text (NFC, control characters removed), extracts equipment codes and saves all
pages in one transaction, only if it still owns the job (`claim_token`). Encrypted PDFs are refused, including those
with only an owner password (CP3 safeguard). Page, per-page and total text limits mark a file `unsupported`. Claims use
`SKIP LOCKED`; a stale claim is requeued; discarding or rejecting a pending revision cancels its extraction.

### Search

PostgreSQL full text, no extension: per page a `tsvector` with Finnish and English stems, the text as written, and
equipment codes with weight A in a punctuation-free form (`AHU-01` → `ahu01`). Query words are stemmed by
`ts_lexize`; every word must match (as a code, or each of its parts as a word prefix). Only current, published pages the
caller may see are searched (`policy.authorised_pages`, the starting point for later retrieval). Snippets are marked
with private-use characters, never HTML, and the viewer builds text nodes from them. Document titles and visible link
labels give a second list of hits.

### Storage and capacity

Files live under `STORAGE_ROOT/documents/<project>/<sha[:2]>/<sha>.pdf`, written through a staging file and renamed,
read only after the size and SHA-256 match (no symlinks followed). Uploads are refused before reading the body when the
logical quota, the per-user or per-project pending limits, or the free space on the storage or database disk would be
breached; extraction waits (`deferred`) instead of filling the database disk. `documents_check` reports missing,
orphaned, damaged and stale files; it deletes only with `--delete`, only unreferenced files older than
`--min-age-hours` (default 24, at least 1), each re-checked under the same lock as uploads.

### File delivery

`GET …/file` streams the PDF with `Content-Type: application/pdf`, `Cache-Control: private, no-store`,
`X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN` and `Content-Security-Policy: default-src 'none';
frame-ancestors 'self'`. The session cookie authorises it; no token is put in a URL. The viewer opens it with the
browser's own PDF viewer (CP3-D7); no PDF.js.

## Alternatives considered (CP3.0)

A document management system integration, a generic file store with tags, PDF.js rendering, OCR, pgvector or embedding
search, and inferring links from IFC classes or names. See the CP3.0 review for why each was deferred or refused.

## Consequences

- Documents cannot be deleted, so storage only grows; the quota and the capacity guards are the controls.
- Scanned PDFs are stored and can be opened, but have no searchable text (no OCR).
- Finnish compound words are found only by their stems or prefixes as written; a part in the middle of a compound
  word is not found.
- The worker must run, or uploaded PDFs stay queued.
- Network isolation of the extraction process is not available in the development container (`unshare` is not
  permitted); the child gets no network credentials, but could open a socket. See `docs/limitations.md`.

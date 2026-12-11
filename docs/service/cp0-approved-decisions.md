# v0.6.0: approved CP0 decisions

Approved by the project owner on 2026-12-11, after the [CP0 architecture review](cp0-architecture-review.md).
**Where the two differ, this document applies.** The review is kept unchanged as the research behind the decisions.

Approval of the direction is not approval to build. Each checkpoint, and each new dependency, model or parser, needs its
own approval.

## Decisions

| # | Approved | Compared with the review |
|---|---|---|
| D1 | Upgrade the native development server to PostgreSQL 16.16 in its own checkpoint (CP0.1), before CP1. Keep the old installation and cluster until the owner accepts the result. Compose and CI stay on 17. | As recommended |
| D2 | Vectors in ordinary `bytea` columns, exact cosine search in NumPy, behind a replaceable interface. No pgvector now. Measure real end-to-end search time in the RAG checkpoint. | As recommended, with the measurement added |
| D3 | Vertical slices. RAG is **required** for v0.6.0. CP3 is a point to pause and resume. | **Changed:** the review allowed a release after CP3. That now needs a new explicit owner decision. |
| D4 | Facility Managers and Service Technicians may view and download the complete original IFC. Application business data stays restricted. | As recommended. The documentation must say that a download exposes everything embedded in the IFC file. |
| D5 | No link between maintenance and the stock ledger yet. Parts are text, labelled as not changing inventory. | **Narrowed:** stock corrections must not become a permanent substitute for maintenance accounting. |
| D6 | Basic owner-approved sharing bundles are **part of the v0.6.0 target** (CP4.1): request, decision, preview, publication, revocation. Each field is approved explicitly. No live access grants. | **Changed:** was an optional item |
| D7 | Review is required by default for corrective work and inspections; preventive work may follow its plan. Technicians keep read-only access to their own completed records, not to the asset's manuals and history. | **Changed:** the review let a single owner approve their own work. Any such exception must first be designed, audited and approved. |
| Analytics | Inventory shortage projection, condition monitoring and simple trend forecasts, if feasible after the core scope. | Trained failure prediction and live IoT are future work |

Still open:

- **D8** evaluation thresholds and set sizes: preliminary, to be confirmed before freezing.
- **D9** native Finnish review: to be arranged, or its absence documented.
- **D10** retention of personal data: to be decided before release.

## Roadmap

| Checkpoint | Scope |
|---|---|
| CP0 | Architecture review and these decisions |
| **CP0.1** | Native PostgreSQL 16.16 upgrade, recovery and regression |
| CP1 | Two service roles, assets, work orders, requests, completion records, first interface, role regression |
| CP2 | Recurring plans, due dates, held locations, overlay switch, Harbour Workshop demo building |
| CP3 | PDF library: extraction, publication, versions, keyword search |
| CP4 | CPU embedding comparison, hybrid RAG, read-only service tools, routing and citations |
| CP4.1 | Sharing bundles (required). If feasible: photos, shortage projection, monitoring, trend forecasts |
| CP5 | Frozen RAG evaluation, security and regression, backup restore, Compose validation, release gate |

The owner reviews every checkpoint before the next one starts. Optional additions must not delay RAG.

## Scope rules to keep in later checkpoints

**Roles and access**
- Facility Manager and Service Technician are separate roles. One role per project membership. The owner controls access.
- Existing construction and logistics permissions do not become broader.
- A technician sees service information only for assigned work, plus their own completed records.

**Assets and work**
- Assets are registered explicitly, optionally in bulk. Work orders are separate from construction tasks and use the same
  stable BIM element identity.
- History is immutable and corrected by amendments. It is never moved automatically to another physical asset.
- A returning or ambiguous element needs confirmation. Maintenance stays due while its location is held.
- "Assigned" is derived from an open status and an assignee.
- Recurring plans are idempotent and database-backed, by calendar or by completion. Missed cycles are shown as missed,
  never as completed.
- Technicians' defect and clarification requests go to the Facility Manager's request board.

**Sharing bundles**
- Fixed, redacted, read-only snapshots. Basic fields may include installation task, dates, status and installed material.
- Worker identity, supplier and delivery reference need specific additional approval, a legitimate purpose, an allowlist
  and a preview. Prices and the whole ledger are never shared.
- An unclear link to an asset is not guessed. Revocation does not recall copies already downloaded.
- Field schemas and tests are settled before CP4.1.

**Documents and assistant**
- PDFs and photos get their own secure storage and cleanup. Provenance and project AI policy rules apply to them.
- Text PDFs first; pages that cannot be read are detected. PDF text is untrusted data.
- Stronger parser isolation is required before accepting untrusted public uploads.
- Parsers and CPU embedding models are compared before one is chosen. The RAG pipeline is custom; a LangChain comparison
  is optional and never a product dependency.
- Authorization comes before retrieval and is checked again before the final answer and before a cited download.
- Citations are verified. Without evidence the assistant abstains and names an authorized contact. Instructions for
  another model are never presented as applicable.
- Service tools are read-only. v0.6.0 has no assistant proposals for service changes.
- Local AI only: no hosted API and no paid inference.

**Interface and demonstration**
- Property tabs IFC, Tasks, Materials and Service, shown according to permission. Overlay switch: construction, service,
  none. The original IFC is never edited.
- Harbour Workshop is a new deterministic IFC4 model with synthetic manuals. Riverside Clinic and all v0.5.0 evidence stay
  unchanged.

**Analytics**
- The shortage projection is arithmetic, not machine learning. Reservations and issues are counted once. Lead times are
  not invented.
- Monitoring and forecasts are advisory: typed measurements, thresholds with a source, stated uncertainty, clear labels on
  simulated data. They never create work orders or stock movements.

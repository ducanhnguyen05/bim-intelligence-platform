# v0.6.0: approved CP3.0 decisions (operational documents)

Approved by the project owner on 2026-12-22, after the [CP3.0 review](cp30-document-architecture-review.md), in the
CP3.1 implementation brief ("BIM v0.6.0 CP3.1 Operational Document Management Implementation"). **Where the two
differ, this document applies.** The review is kept unchanged as the research behind the decisions.

To avoid confusion with the CP0 decisions (D1–D10 in [cp0-approved-decisions.md](cp0-approved-decisions.md)), these are
numbered **CP3-D1** to **CP3-D12**.

## Decisions

| # | Approved | Compared with the review |
|---|---|---|
| CP3-D1 | Build CP3.1 slices S1–S7. S8 (technician report submission) only after S1–S7 and all checks pass, and only if it does not delay CP4 | As recommended |
| CP3-D2 | Parser: `pypdf` only, an exact verified 7.4.x release with hashes; advisories and Python compatibility checked before install. No pdfplumber or other parser | As recommended |
| CP3-D3 | Owner and FM may publish their own imports after confirming applicability. A technician's report needs acceptance by a different owner or FM. Existing service-work review rules are unchanged | As recommended |
| CP3-D4 | Flow A only (owner/FM import). Construction submission (flow B) is deferred to CP4.1 or later. No construction or logistics document library | As recommended |
| CP3-D5 | Configurable 5 GB logical quota per project and 100 MB per PDF, with disk guards, smaller demo limits, total extraction limits and a capacity check before rollout | **Tightened:** one consistent database-disk reserve of at least 3 GiB for API and worker (the review's 2 GB upload guard is replaced) |
| CP3-D6 | Keep full, consistent database and storage backups, with document checks added. Incremental document backups are planned, not built. Off-site backup stays open | As recommended |
| CP3-D7 | Browser-native PDF preview, download and page navigation. No PDF.js | As recommended |
| CP3-D8 | One primary structured warranty per asset: `warranty_until` stays canonical; start date, issuer, contact and an evidence revision are added. Other warranties are linked documents. No claims or notifications | As recommended, plus evidence lifecycle (below) |
| CP3-D9 | One building per project. Building-level documents link to the project | As recommended |
| CP3-D10 | Keep every revision's history and bytes while referenced, including rejected and discarded ones. No hard delete or retention purge in CP3.1. Only unreferenced staging and orphan files may be cleaned, by dry run first and an explicit flag | **Changed:** the review let CP3.1 delete discarded drafts' bytes. That is withdrawn |
| CP3-D11 | Fix the CP2 held-location "Show in 3D" defect first, in its own tested local commit | As recommended |
| CP3-D12 | Synthetic, self-made PDFs for repository, demo and tests. Real manufacturer documents only where their use is authorised, kept private and outside Git | As recommended |

## Added safeguards (mandatory in CP3.1)

- **Recorded provenance and applicability.** Each revision keeps an immutable record of the metadata, links and audience
  it was accepted with. Later edits do not rewrite what an older revision was accepted for, and draft edits never
  change the published revision's access.
- **Warranty evidence lifecycle.** The warranty source points to the exact revision chosen. Supersession, withdrawal or
  unlinking does not move or delete it; the warranty is then shown as needing review until an owner or FM confirms or
  changes it.
- **Deduplication without disclosure.** Physical reuse of identical bytes must never show in responses, errors, ids or
  quota. Quota counts every retained revision's bytes in its own project, whether or not the bytes are shared.
- **Encrypted PDFs.** Refused, including ones with only an owner password.
- **Clean-up.** Only reference-checked orphan and staging files, under the same locks as uploads; dry run by default.
- **Reauthorisation** on every document surface: list, search, page, history, download, preview and warranty source.

## Not authorised

CP4 (retrieval, embeddings, assistant tools), CP4.1 (sharing bundles, flow B), CP5, v0.7.0, OCR, PDF.js, new database
extensions, new services or infrastructure, push, merge, tag or release.

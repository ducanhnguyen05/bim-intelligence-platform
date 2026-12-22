# v0.6.0 CP3.1: operational documents, PDF text, publication, warranty sources and keyword search, report

Date: 2026-12-22. Branch `feature/v0.6.0-service-management`, local only (nothing pushed, merged or tagged).
Brief: CP3.1, with the CP2 held-location fix first. CP4 is not started.

## 1. Verdict and scope

**Verdict: GO for owner review.** The CP2 fix and slices S1–S7 are implemented, tested, rolled out to the local
development system and recovered from a fresh backup on an isolated copy. S8 is deferred, as the brief allows. **Update
after the owner's push:** CI's Compose job passed on PostgreSQL 17; the backend job failed because CI's test lock file
lacked pypdf (fixed locally, section 11); the viewer job's browser tests failed on two timing problems and the job time
limit; with the owner's approval both were fixed locally in `cf939f7`, one of them an application defect (section
11). CP4 is not started.

| Slice | Result | Where | Tests |
|---|---|---|---|
| CP2 fix | Done, own commit `12ede2f` | `service/orderPages.ts`, `planPages.ts` | `service-plans.spec.ts` (section 2) |
| S1 Data, storage, invariants, check and clean-up | Done | `documents/models.py`, `storage.py`, `checks.py`, migrations `0001`–`0002`, `service/migrations/0005`, `documents_check` | `test_documents_storage.py`, `test_documents_upload.py`, direct SQL in several modules |
| S2 Streamed upload, authorisation, quota, disk guards, file delivery | Done | `documents/api.py`, `services.py`, `policy.py`, `projects/access.py`, `projects/locks.py`, `config/middleware.py`, nginx | `test_documents_upload.py`, `test_documents_permissions.py`, `test_permissions.py` |
| S3 pypdf extraction in a limited child process, in the worker | Done | `documents/extraction.py`, `pdf_child.py`, `bim/worker.py` | `test_documents_extraction.py`, `test_documents_concurrency.py` |
| S4 Equipment types, links, review and publication, warranty evidence | Done | `documents/services.py`, `read.py`, `service/read.py` | `test_documents_review.py`, `test_documents_warranty.py`, `test_documents_permissions.py`, `test_documents_concurrency.py` |
| S5 Metadata and page search, Finnish and English, page references | Done | `documents/search.py` | `test_documents_search.py` |
| S6 Viewer: library, upload, review, history, types, asset, order and 3D panels, warranty, EN/FI | Done | `apps/viewer/src/service/documentPages.ts`, `api/documents.ts`, `i18n/documents.{en,fi}.ts`, `pages.ts`, `assetPages.ts`, `orderPages.ts`, `elementSection.ts` | `service-documents.spec.ts` (5), `tests/unit/documents.test.ts` |
| S7 Synthetic Harbour documents, tests, restore and Compose checks, screenshots, ADR-007, docs | Done | `documents/synthetic.py`, `seed_harbour_documents`, `deploy/`, `docs/` | `test_documents_demo.py`, `deploy/tests/smoke.py documents`, screenshots |
| S8 Technician report submission | **Deferred** (section 9) | – | – |

Rules and reasons: [ADR-007](../adr/007-service-documents.md) (proposed). API:
[backend/README.md](../../backend/README.md#service-documents-v060-cp31). Guide: [user-guide.md](user-guide.md).
Limitations: [limitations.md](../limitations.md#service-documents-cp31). Approved decisions:
[cp30-approved-decisions.md](cp30-approved-decisions.md).

Not in CP3.1, as the brief says: embeddings, RAG, assistant tools for documents or service data, OCR, PDF.js, pgvector or
any other extension, construction submissions, automatic links from IFC classes, names or geometry. No file under
`backend/assistant/` changed in CP3.1, so the assistant has no document tool.

## 2. The CP2 held-location fix (`12ede2f`)

| | Before | After |
|---|---|---|
| Element removed from the current version | *Show in 3D* disabled | unchanged |
| Identity under review, or element came back after missing | *Show in 3D* enabled; clicking it focused the element as if its location were confirmed (CP2 screenshots 05, 15, 16) | disabled, with the reason shown and given as the button's accessible description |
| Location unknown | not handled separately | disabled with a reason |
| Page loaded, then the asset became held or its element changed | the old element was focused | the click reads the asset again and refuses with a message |
| Owner or FM confirms the location | – | the action is enabled again |

The fix covers the due list, asset, plan and order pages for managers and technicians. Raw IFC viewing, the warnings and
the due status are unchanged: a held asset stays due. Tests: new steps in `service-plans.spec.ts` (removed, identity review,
came back, a stale page, the due list, asset, plan and order pages, confirmation restoring focus), run in the full browser suite (section 7). The CP2
screenshots were not retaken (the brief keeps them as they are); CP3.1 screenshot 13 shows the Service tab of a 3D
element.

## 3. What was built

### Schema

New app `documents`: `equipment_type`, `document_blob`, `document`, `document_revision`, `document_page`, `document_link`,
`document_event`. `service_asset` gains `equipment_type`, `warranty_from`, `warranty_issuer`, `warranty_contact` and
`warranty_source` (nullable, or text that defaults to empty; existing rows unchanged). `warranty_until` stays the canonical end date
(CP3-D8). Migration `documents/0002` adds the database guards listed in ADR-007 (no deletes, immutable bytes and accepted
scope, one published current revision, same-project links and asset references, append-only events). No extension.

### Lifecycle and roles

Owner and facility manager upload, link, review, publish, withdraw and archive; technicians read only the current
published revision of documents for technicians that are linked to their unfinished work (asset, its type, the order, or
the building); every other role gets `403`, and anything outside a technician's scope is `404`. Publication needs an
explicit confirmation that the document applies to everything it is linked to (CP3-D3), and for a later revision that it
is the same product. Imports may be self-published after that confirmation; a technician's own report would need a
different reviewer (rule in place, report flow deferred). The accepted metadata, links and extraction result are frozen
in `accepted_scope` at publication. Nothing is deleted (CP3-D10).

### Warranty

One primary warranty per asset. The source must be a published warranty certificate revision of the same project. When it
is superseded or withdrawn, the document archived, unlinked from the asset or recategorised, the asset shows **needs
review** with the reasons; the dates and the pointer stay. A person revalidates by choosing a source again. Replacing an
asset never moves its warranty.

### Search

PostgreSQL full text: per page Finnish and English stems, the text as written, and equipment codes in a punctuation-free
form with weight A. Every query word must match. Only current published pages the caller may see are searched. Snippets
use private-use markers, never HTML. Results name the exact revision and the physical page; *Open at page N* opens the
browser's PDF viewer at that page (`#page=N`).

### Decisions made without explicit guidance

- **Per-project deduplication only.** The same bytes in two projects are stored twice. Global deduplication could reveal
  through timing or errors that another project holds a file; per-project storage is simpler to prove safe.
- **One unpublished revision per document at a time.** A second upload while one is pending is refused (`409`).
- **A file that failed or is not supported cannot be submitted for review or published** (`409 extraction_failed`,
  `extraction_unsupported`). It stays in history.
- **A published document keeps at least one link** (`409 last_link`): removing the last link would leave a published
  document that nobody's work refers to.
- **A project with documents cannot be deleted** (`409 has_documents`); this changes one CP1 permission-matrix
  expectation (owner deleting a project with documents), updated in `test_permissions.py`.
- **Equipment-type assignment with a mismatch** (asset manufacturer or model differs from the type) needs a second,
  explicit confirmation, recorded in the event.
- **Combined O&M packages** (`om_package`) are for managers only, whatever their audience field says.
- **Upload into a synthetic demo project makes it private**, as an IFC upload does (ADR-005).

## 4. Parser, limits and resources

**pypdf 7.4.2**, pure Python, BSD-3-Clause, pinned with both published hashes in `requirements.txt`
(`sha256:50c057d2…bd3f7`, `sha256:f1051628…e9f59`), no further dependencies. Installed with `--require-hashes`; licence
added to `backend/THIRD_PARTY_NOTICES.md`. Used only inside the child process, in strict mode.

**Child process** (`pdf_child.py`): `python -I -B`, minimal environment, working directory `/`, address space 1024 MB,
CPU time and wall-clock deadline 120 s, no file writes, 32 file descriptors, no core dumps, killed with its parent; a
heartbeat keeps the claim alive. Output is JSON lines, validated and capped by the parent. **Not available:** network
isolation (`unshare` is refused in this container); the child has no credentials but could open a socket
([limitations](../limitations.md#service-documents-cp31)).

**Limits (configurable, defaults):** 100 MB per PDF, 5 GB logical quota per project (every retained revision counts,
also when the bytes are shared), 10 pending revisions per user and 50 per project, 2000 pages, 100 000 characters per
page, 10 million per file. Disk guards: uploads are refused and extraction waits (`deferred`) when storage would drop
below 5 GiB free or the database disk below 3 GiB plus 256 MB per extraction. The browser test profile uses smaller
limits (25 MB per PDF, 1 GB per project); the live development system keeps the defaults, guarded by the disk reserves.

**Measured now (synthetic files, this machine, child process only, not a benchmark):**

| File | Pages | Time | Result |
|---|---|---|---|
| O&M manual (EN/FI, table, image) | 4 | 0.09 s | text on every page |
| Warranty certificate | 1 | 0.10 s | text |
| Scan-like (image only) | 2 | 0.10 s | no text, publishable, found by title |
| Mixed text and image pages | 3 | 0.10 s | partial |
| Long synthetic document | 500 | 0.22 s | text |
| Long synthetic document | 2000 (the limit) | 0.62 s | text |
| Encrypted, owner password only | – | 0.10 s | refused (`unsupported`, encrypted) |

Peak child memory stayed under 92 MB. These are small, self-made PDFs; real manufacturer manuals (large scans, odd
fonts, forms) were **not tested** (CP3-D12 allows them only privately, and none was provided). The CP3.0 numbers in
[cp30-document-architecture-review.md](cp30-document-architecture-review.md) are from that earlier research environment
and are not repeated here.

## 5. Capacity

| Point | Database disk (container `/`) free | Live database | Storage (persistent share) |
|---|---|---|---|
| Start of CP3.1 | about 6.9 GB | 12 MB | 1 MB used, 3.7 TB free |
| Before the live migration (scratch test cluster still present) | 6717 MB | 13 MB | unchanged |
| After the migration and the Harbour seed | 6716 MB | 14 MB | 7 PDFs added (about 20 kB) |
| After clean-up | 6999 MB | 14 MB | 11 files |

The gate was a hard 3 GiB reserve on the database disk; it never came close. The largest scratch use was the test
cluster (223 MB) and two restored copies (52 MB each), all removed. The live migration took 2.4 s and wrote 935 kB of
WAL. No bulk corpus was loaded. Tests that need a full disk mock the free-space reading; none fills a real disk.

**Safe halt:** below a reserve, uploads are refused before the body is read (`507 storage_full` or
`database_full`, nothing kept), and extraction moves to `deferred` without using an attempt and resumes when space
returns (`test_documents_upload.py`, `test_documents_extraction.py`). `documents_check` was run in dry-run mode only on live;
nothing was deleted.

## 6. Permissions, concurrency, integrity and protection of existing data

- **Roles:** `test_documents_permissions.py` and `test_permissions.py` cover all seven roles plus non-member, anonymous,
  removed member and role change, on every list, detail, search, page, history, file, link and review route, with guessed
  identifiers from another project. Out-of-scope answers do not reveal titles, counts, file names or links. A
  technician's access ends on the next request after completion, cancellation, reassignment, retirement (which needs the
  orders closed first), a change of the asset's type, unlink, a change of audience to managers, supersession or
  withdrawal, and after losing the role or membership; each has a test. A role change in an open browser tab is caught
  by the server.
- **Deduplication:** identical bytes uploaded at the same time in one project are stored once and charged for each
  revision; in another project they are stored again and nothing in either answer differs. A tampered stored file is
  set aside, not trusted, when the same PDF is uploaded again.
- **Concurrency** (`test_documents_concurrency.py`, real PostgreSQL, two connections): two uploads of the same bytes,
  two uploads racing for the last quota, a link waiting for a withdrawal, a publication against a discard of the same
  draft, a worker against a discard (before and after it finished), two workers claiming. Elsewhere: every operation
  re-checks the role under the lock, stale `row_version` is refused with the current row, a stale claim is requeued and
  a result that lost its claim is dropped.
- **Failure handling:** a damaged PDF ends `failed` after its attempts, an over-limit one `unsupported`; nothing is
  marked ready with missing pages. A missing or damaged stored file is reported by `documents_check` and refused on
  download (`503 file_unavailable`, no bytes); a file that failed or is not supported is never served (`409`), not
  even to managers. A symbolic link in place of a stored file is never followed.
- **Independence from IFC storage:** `storage_check` and `gc_files` ignore `documents/`; `documents_check` ignores IFC
  files (tests in `test_documents_storage.py`).
- **Existing data:** see section 8 (rehearsal and live): every existing column of every table unchanged by the
  migrations, the 8441 earlier role reads identical, inventory consistent, IFC files unchanged.
- **Frozen evidence:** `bench/ai/cp4/results/SHA256SUMS` verifies (94 files); no file under `bench/`, `docs/ai/`,
the older screenshots, the CP2 screenshots, the Harbour generator or `backend/demo/` changed since v0.5.0 or CP2
(`git diff`); the two private IFC files match the hashes in the recovery report and are not in Git or any screenshot.

## 7. Tests

All runs on PostgreSQL 16.16, code at `1535744` (the last code commit), on scratch databases (pytest's own on a scratch
cluster; `bim_platform_e2e` for the browser), never the live database. The browser tests use the scripted assistant
provider. No real model was run.

| Check | Result | CP2 |
|---|---|---|
| Backend `pytest -q -p no:cacheprovider` (scratch cluster, own database) | **2592 passed, 12 deselected** (12 min 36 s); the 12 are deselected by configuration, as before | 2157 / 12 |
| Three tests added after it (asset replacement; cancellation and retirement; audience change), with all document, permission and service-due modules | **1407 passed** (9 min 31 s) | – |
| of which document tests | 145 in nine `test_documents_*` modules, plus document routes in `test_permissions.py` | – |
| `ruff check`, `ruff format --check` | clean | clean |
| `manage.py check`, `makemigrations --check --dry-run` | no issues, no changes | same |
| `check --deploy --fail-level WARNING` (production settings, copy without `.env`) | no issues | same |
| Viewer typecheck, build | clean (build warnings are inside the third-party 3D library, as before) | clean |
| Viewer unit tests (vitest) | **80 passed** | 75 |
| Playwright, full normal suite (scripted provider) | **61 passed, 4 skipped** (11.0 min). Skipped: the four opt-in screenshot generators | 55 / 3 |
| Playwright `service-documents.spec.ts` after the e2e profile got smaller limits | 5 passed (1.8 min) | – |
| Synthetic extraction timings | section 4 | – |

Earlier runs during development, fixed before the final runs:
- Backend: 1 failure, `project-detail-delete-owner` expected `204`; deleting a project with documents is now refused
  (`409 has_documents`, a CP3-D10 decision). The matrix expectation was updated.
- Browser: 1 failure, a race on the document page (the link was read before the page finished loading); the test now
  waits for the page header. Before that, the seed could time out when the e2e worker had already claimed a revision;
  the seed now waits for it (test added).
- Screenshots: plural "1 pages", an oversized status line, *Submit* shown on an encrypted file, document sections at
  the bottom of the asset page, and shot 13 on the wrong tab. All fixed in the code and retaken.

### Browser walkthrough (`apps/viewer/tests/e2e/service-documents.spec.ts`, 5 tests)

| Brief | Test |
|---|---|
| Owner and FM: upload, extraction, link to a type and an asset, review, publish, new revision, superseded history | test 2 (FM uploads, links P-01 and the building, submits; owner reviews and publishes; new revision supersedes) |
| Library, search with highlights, page text, a secured file, an unsupported copy | test 1 |
| Technician scope: assigned order sees the manual in the list, order and search; another technician gets nothing, also by address and search; construction roles have no library | test 2 and test 3 |
| Warranty source, needs review after supersession, revalidation | test 4 |
| Finnish, 1280 × 560 with the keyboard, phone width | test 5 |
| Held-location fix | `service-plans.spec.ts` (section 2) |

### Not run here

- **Compose and CI (PostgreSQL 17):** Docker is not available on this machine, and CI runs only after a push. The new
  CI and Compose steps (documents smoke stage, `documents_check --verify` after the restore) are written; the YAML is
  valid; the smoke script's PDF generator was checked against pypdf in strict mode. The CP2 CI result does not cover
  CP3.1.
- No frozen evaluation was rerun; no model was run.

## 8. Live rollout and recovery

Scripts and logs are outside Git; the private handover says where. Times are UTC on 2026-12-22.

1. **Isolation.** api, worker and viewer were stopped at 17:49, before any CP3.1 code was written (they reload from the
   working tree). The database stayed up; development used a scratch cluster and `bim_platform_e2e`.
2. **Backup and rehearsal.** With writers stopped, live was fingerprinted, a backup taken (checksums verified) and live
   fingerprinted again: unchanged. The backup was restored into a new cluster on another port, with storage unpacked
   from the same backup (4 files, identical).
   - The copy equals live once the known cast notation of 20 CHECK constraints is normalized.
   - The CP3.1 worker on the old schema stopped with a database error. Its CP2 scheduler step runs first and updated
     only the scheduler's run record; no order and no other row changed.
   - The three migrations applied. Every existing column of the 34 non-bookkeeping tables kept its exact content
     (836 rows); Django's bookkeeping tables only gained rows (28 permissions, 7 content types, 3 migrations). The 8441
     earlier role reads were identical; `verify_inventory`, `documents_check` and `storage_check` clean.
   - The Harbour document seed ran on the copy; a second run changed nothing. Earlier reads unchanged; no earlier
     stored file changed (7 new).
   - The rehearsal needed four attempts. The first three stopped on my script's comparisons, not on the data: a raw
     instead of normalized fingerprint comparison, the scheduler run record, and Django's bookkeeping rows. Each
     attempt took its own backup of the same unchanged live state; all are kept.
3. **Live migration** (19:25): live unchanged since the backup; its column digests equal the rehearsed copy (the
   scheduler run record aside, which the rehearsal's worker attempt had changed; the first live attempt stopped on this
   before touching anything). `DOCUMENT_DB_DISK_PATH` was set in `backend/.env`. Migration 2.4 s, 935 kB WAL. Live then
   equalled the migrated copy, every existing column was unchanged and the 8441 reads were identical.
4. **Start and seed.** api, worker and web started; only the scheduler row changed. `seed_harbour_documents` added
   2 types and 6 documents (7 revisions, 13 pages); a second run changed nothing. Rows of every other project in the 20
   project tables were unchanged (163 rows); in Harbour, asset types and the AHU-01 warranty were set with 4 new service
   events. Harbour stays a synthetic demo (provenance unchanged). 1472 document reads by 23 users: no unexpected
   status (the only `409`s are managers asking for the encrypted file).
5. **Browser smoke on live (read-only).** Original demo accounts: 37 checks passed. CP2 service roles: 51 passed.
   New CP3.1 document script (every Harbour role and three service-demo roles: routes per role, library, search with
   marks, opening a published PDF, warranty panel, no documents tab for other roles): 47 passed on the fourth run. The
   first three failed on my script (empty table rows, an expectation meant for Harbour only) and then on the login
   throttle (20 sign-ins a minute) after back-to-back runs.
6. **Final backup and restore check** (19:32): writers stopped, backup taken, live unchanged during it. Restored into
   a new cluster with its storage unpacked separately: database identical (1438 fingerprint lines; 33 CHECK texts
   differ only in cast notation), storage identical (11 files), 8441 earlier reads and 1472 document reads identical,
   the four published PDFs served with matching digests, the page search finds the Finnish maintenance table on the
   same page, no duplicate blobs, pages, titles or plan orders. A worker run and a second seed on the copy changed
   nothing. Services restarted.
7. **Clean-up:** the scratch clusters, unpacked storage copies and the temporary copy of the CP2 code were deleted after
   the checks. The PostgreSQL 14 installation and cluster and every backup are kept.

Downtime of api, worker and viewer: 17:49 to 19:25 (development and migration) and about one minute for the final
backup. The database was never stopped. Backups are all on one disk: **no off-site copy**.

**Rollback (documented, not executed):** going back to the CP2 code is not a code-only switch. The new asset columns
`warranty_issuer` and `warranty_contact` are `NOT NULL` without a database default, so the CP2 code could not register
assets on the CP3.1 schema. The safe path: stop writers; take and verify a backup of the current state; restore the
pre-CP3.1 backup into a new cluster and switch to it; run the CP2 code (`12ede2f`). Documents and anything written after
the migration would be lost unless reconciled from the newer backup, so it needs the owner's decision. Reversing the
migrations would drop the document tables and is not recommended. **Tested:** restoring the pre-CP3.1 backup into an
isolated cluster and running against it (step 2). **Not tested:** the switch itself.

**Process state at hand-off:** PostgreSQL 16 (it stayed up), api, worker and viewer running the committed CP3.1 code.
The local model server is stopped and was not used.

**Resume on a new machine:** follow the private handover: restore the newest verified backup with `db-init.sh`, compare
storage with its `storage.tar`, set `DOCUMENT_DB_DISK_PATH` to the new data directory, start with `start.sh`, then
`migrate --check`, `verify_inventory`, `storage_check`, `documents_check --verify` and `service_tick --dry-run`.

## 9. Deviations, S8, defects and what was not verified

**S8 deferred.** The brief makes it optional and asks to defer it first. Building it well needs its own review flow for
a technician's report (assignment checks at submit and review, what happens when the order completes before review) and
its tests; doing it now would have delayed the owner review. No partial endpoint exists; the `own_report` rule that a
different owner or FM must review is in place for when it is built.

**Deviations:** none in behaviour from the approved decisions. Details chosen without explicit guidance are in
section 3. The demo limits (CP3-D5) are smaller only in the throwaway browser-test profile; the live development system
uses the defaults with the disk reserves. The example corpus in the brief is covered partly by the live seed (manual
with two revisions, the first superseded, and printed page labels; warranty certificate with dates and issuer; a type
shared by two exit
lights, a datasheet pending review, a scanned inspection record, an encrypted copy) and partly by isolated test
fixtures only (malformed PDF, combined O&M package for managers, a withdrawn document, another project's private
document), so the live demo shows no malformed or withdrawn files.

**Known defects and limits**
- The asset page lists *Warranty until* twice when a warranty source is set (facts table and warranty panel).
- Parts of the shared page header are still English in the Finnish UI (as in CP2). Finnish not reviewed by a native
  speaker.
- Finnish compound words are found only by their start or stem; a word inside a compound is not found.
- A code typed without punctuation (`AHU01`) is found, but only the other query words are marked in the snippet.
- Network isolation of the extraction process is not available here.
- Backups: one disk, no off-site copy.
- During development I ran `npx eslint` once, and during the CI correction `npx prettier --check` once. Neither tool
  is a project dependency, so npx downloaded eslint 10.17.0 and prettier 3.10.3 into the npm cache on the persistent
  share. No project file changed and neither result was used.

**Not verified:** real manufacturer PDFs; CI's backend and viewer jobs on the corrected branch (Compose passed in CI on
`67c8367`, PostgreSQL 17); browsers other than Chromium (how the PDF viewer
handles `#page=N` depends on the browser); extraction under memory pressure on a loaded host; the database disk guard in
Compose (the backend cannot see the database volume there).

## 10. Git

Branch `feature/v0.6.0-service-management`. Commits after `30038e0` (CP2, pushed by the owner), in order:

| Commit | Content |
|---|---|
| `661fe5a` | CP3.0 review and approved decisions |
| `12ede2f` | CP2 fix: no focus on held BIM locations |
| `861c6df` | S1–S2: data model, storage, permissions and limits (pypdf pin) |
| `9dde233` | S3–S4: upload, review, publication, links and warranty evidence |
| `cf62a1d` | Extraction in a limited child process |
| `4567e74` | Search |
| `f38bc8f` | `documents_check`, synthetic PDFs, Harbour documents seed |
| `f040771` | Backend tests |
| `a614afd` | Viewer: documents, equipment types and warranty pages |
| `67411b7` | Deploy: nginx uploads, document checks in restore and CI |
| `ede7737` | ADR-007, API reference, user guide, limitations |
| `1535744` | Screenshots |
| `e08afb3` | Asset replacement test; smaller e2e limits |
| `e1ecab1` | Tests: technician access ends on cancellation, retirement and audience change |
| `67c8367` | This report and the handover |
| `97b471b` | CI: pypdf in `requirements-dev.txt` (section 11) |
| `2ea5b46` | This report and the handover: pypdf correction |
| `cf939f7` | Viewer: "Show normally" waits for a see-through still being drawn; CI timeouts (section 11) |
| next | This report and the handover: viewer correction |

About 100 files changed and 10 600 lines added. One dependency was added, as approved: pypdf 7.4.2 with hashes. All
commits are under the owner's configured identity, without AI co-author lines. Before each commit, the staged changes
were scanned for keys, assigned secrets, tokens, private paths, private model names and e-mail addresses. Findings were
only pypdf's upstream copyright lines in the third-party notices and the package hashes. No PDF other than the
synthetic ones is in Git, and the synthetic ones are generated by code, not stored.

Suggested, only if the owner wants it: `git push origin feature/v0.6.0-service-management` (starts CI for CP3.1).

## 11. CI correction after the owner's push (2026-12-22)

The owner pushed `67c8367`; GitHub Actions run 51186689829 failed.

**Backend job: `ModuleNotFoundError: No module named 'pypdf'` during collection.** Cause: CI's test job installs
`backend/requirements-dev.txt`, a separate hash-locked file compiled from `requirements-dev.in` (which includes
`requirements.in`). When pypdf was added in `861c6df`, only `requirements.txt` was regenerated. Locally the tests passed
because the development environment had been installed from `requirements.txt` as well. Docker builds from
`requirements.txt`, so the Compose job had pypdf and passed, including the documents smoke stage and
`documents_check --verify`.

**Fix:** `requirements-dev.txt` regenerated with the command at its top (`uv pip compile requirements-dev.in
--python-version 3.12 --generate-hashes`). The only change is the `pypdf==7.4.2` entry with the same two hashes as
`requirements.txt`; no other version moved, no new package. All 19 runtime pins are now identical, with their hashes, in
both files; regenerating `requirements.txt` changes nothing. A comment in `requirements.in` now says to regenerate both
files. Hash checking (`--require-hashes`), the pins and the tests are unchanged.

**Verified in a clean environment:** a new Python 3.12.16 virtual environment, `pip install --no-cache-dir
--require-hashes -r requirements-dev.txt` (as in CI) succeeded, `pip check` found nothing, `import pypdf` gives
7.4.2. With that environment, on a copy of `backend/` without `.env`: `ruff check`, `ruff format --check`,
`makemigrations --check --dry-run` and `check --deploy --fail-level WARNING` (CI's production settings) passed. The full
`pytest -q` on a fresh scratch PostgreSQL 16.16 cluster: **2595 passed, 12 deselected** (12 min 15 s; the 2592 of section 7 plus the three tests added after it). CI itself uses PostgreSQL 17; that runs only
after the next push.

**Viewer job: not caused by pypdf.** Its end-to-end step was cancelled at the job's 25-minute limit, after two
problems. The owner approved a separate correction (`cf939f7`):

1. **`service-documents.spec.ts:169` exceeded Playwright's default 60 s test timeout** (first run and retry; the
   failed retry also left a truncated trace file). CI ran these tests 2–2.5 times slower than this machine (CP2 plan
   tests: 13 → 23 s, 15.7 → 28.6 s, 18.5 → 40.8 s). This test takes 35–45 s here (three users, an upload, text extraction
   allowed 60 s by itself, a publication), so about 90–110 s on CI. It now has `test.setTimeout(240_000)`, and the
   warranty test (about 37 s here) `180_000`, both about twice the expected CI time and in line with the other
   multi-user tests (180–420 s). The other three document tests stay at the default (at most about 25 s on CI). No
   assertion, retry or skip was changed.
2. **`service-plans.spec.ts:173` read `window.__bim1.xray()` as `[]` right after the see-through note appeared**
   (passed on retry). Root cause: "Show in 3D" inserts its note *before* drawing the see-through (so that the service
   layer leaves it alone), and the engine reports the new see-through only at the end of several asynchronous steps
   (opacity reset, repaint, id lookups, setting opacity). On a slow renderer the test read it in between: **a test
   race**. While tracing it I found **an application defect** in the same window: `clearXray()` ("Show normally")
   looked at the engine's current see-through, found nothing yet, skipped the reset, and the pending see-through then
   finished with no note and no button to end it. A diagnostic browser run (not committed) reproduced it
   deterministically on the old code by pressing "Show normally" the moment the note appeared: the see-through came on
   about 1 s later and stayed, without its note, for the 10 s observed. With the fix it stayed off.
   - **Fix (`main.ts`):** the see-through being drawn is kept as a promise, set before anything can press "Show
     normally"; clearing and a following focus wait for it first. A new test hook, `xrayBusy()`, is true while a
     see-through is being drawn or cleared.
   - **Tests:** the CP2 step now waits until `xrayBusy()` is false and then makes the same assertion (a readiness
     condition, no delay). New browser test in `revisions.spec.ts`: "Show normally" pressed the instant the note
     appears (asserted: nothing drawn yet and work in progress at that moment); once settled, nothing is see-through,
     the note is gone and the element stays selected.
   - Not changed: the engine's other appearance calls (selection, colours, isolate) are still not serialised against
     the see-through. No problem was observed there; it is noted for the v0.7.0 viewer work.
3. **Job limit:** the viewer job's `timeout-minutes` is now 35 (the CP2 end-to-end step took 18.5 min; CP3.1 adds
   about 4 min; one retry of a long test can add 2–4).

**Tests of the viewer correction** (scratch PostgreSQL 16.16 cluster for the e2e backend; live api and viewer stopped
during the runs because the tests need port 8000, database and worker left running; stopped from 23:42 to 23:58
UTC):
- `npm run typecheck`: clean. vitest: 80 passed.
- Full Playwright suite (`npm run test:e2e`, CI unset, so no retries): **62 passed, 4 skipped by design, 0 failed, 11.8
  min**; 61 before plus the new race test. Document tests: `:169` 44.5 s, `:222` 37.8 s, within their new limits.
  `service-plans.spec.ts:173` 34.8 s; new race test 10.5 s.
- Repeat run, `revisions.spec.ts:156` and `service-plans.spec.ts:173` with `--repeat-each=3`: **6 passed** (9.3–9.6 s
  and 23.2–29.2 s).
- Not checked here: the CI run itself, which needs a push. The 35-minute limit and the document timeouts are estimates
  from the CI slowdown measured on CP2, not measured on CI.

## 12. Next checkpoint and open decisions

Recommended next: **CP4, document retrieval for the assistant**, read-only and permission-checked, starting from
`policy.authorised_pages`. It needs owner decisions first:
- an embedding experiment: which model and runtime, local only, and approval to download it;
- a bilingual (Finnish and English) retrieval benchmark with synthetic questions, and its pass criteria;
- whether the assistant may cite pages to technicians, and how abstention is shown.

Other open decisions: S8 (technician reports) as CP4.1 or later; sharing documents at handover; off-site backup;
retention and personal data in document events; native Finnish review; the duplicate *Warranty until* polish.

**Stop for owner review.** CP4 is not started.

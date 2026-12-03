# Changelog

## v0.2.1 (2026-12-03): reliability fixes

v0.2.1 adds no features. It fixes the issues found in an independent review of v0.2.0. Every fix starts with a
regression test that failed on v0.2.0 and passes now. The tests are in
[`backend/tests/test_review_findings.py`](backend/tests/test_review_findings.py) and in the "signing out clears
the viewer" group in [`apps/viewer/tests/e2e/platform.spec.ts`](apps/viewer/tests/e2e/platform.spec.ts).
Findings, failures and fixes are listed in [docs/review-v0.2.1.md](docs/review-v0.2.1.md).

### Breaking changes

- **Upload API.** `POST /api/models/{id}/versions/` now takes the IFC file as the raw request body:
  - `Content-Type: application/octet-stream`
  - the file name in `X-File-Name` (URL-encoded)
  - the CSRF token in `X-CSRFToken`, as before

  Multipart and form-encoded requests get `415` with a message that explains this. The viewer has been updated
  to match.
- **Production settings.**
  - `BIM_ENV=prod` refuses to start unless `DJANGO_CSRF_TRUSTED_ORIGINS` is set.
  - Run `manage.py createcachetable` once. Rate-limit counters now live in PostgreSQL.
  - Behind a reverse proxy, set `TRUSTED_PROXY_COUNT=1`. Without it, Django ignores `X-Forwarded-For` and
    `X-Forwarded-Proto`.
- **Default limits.**
  - `MAX_UPLOAD_MB`: 500 → 250
  - new: `INGEST_MEMORY_LIMIT_MB=3072`, `INGEST_MAX_CONCURRENT=1`, `MAX_PENDING_UPLOADS_PER_USER=10`

  See [backend/README.md](backend/README.md#sizing) for how these values were chosen.

### Fixed

**Data integrity and element identity**
- **A stale worker attempt could overwrite a newer one.** When a job was requeued while its old process was still
  running, both attempts could commit. Every write is now tied to the attempt's claim token, and a superseded
  attempt changes nothing. A worker's child process also exits when its parent dies.
- **Upload vs. garbage collection.** `gc_files` running during an upload could delete the file of a version that
  was just being created. Installing a file, creating its version and deleting unreferenced files now take the
  same per-file lock and run in one transaction. The new `manage.py storage_check` reports, and optionally
  removes, files and rows that do not match.
- **`first_version` was wrong when versions finished out of order.** It is now the lowest-numbered version the
  element appears in.
- **Ambiguous element identities are flagged.**
  - A stable reference whose GlobalId was duplicated in a file, or whose IFC class changed, is marked
    `needs_review` with its reasons. It is never silently re-pointed.
  - The API and the viewer's "Stored in project" section show the flag.
  - [ADR-002](docs/adr/002-data-model-and-identity.md) sets the rules v0.3.0 task links must follow for such
    elements.
- **Cross-model references are enforced by PostgreSQL.** Composite foreign keys and a trigger now reject a current
  version, first or last version, or element snapshot that belongs to another model.

**Security and resource limits**
- **Upload bytes were read before authorization.** Django's CSRF check parsed multipart bodies, spooling the
  whole file to disk, before authorization and the size limit ran; this also happened for anonymous requests
  to login and register. Now:
  - The request-body policy refuses form bodies from their headers.
  - The upload view checks ownership, `Content-Length`, the size limit and the pending-upload quota before it
    reads any byte.
  - Rejected requests read 0 bytes, measured by a test.
- **Extraction had no memory or concurrency limit.**
  - A job that goes above the memory limit is stopped and marked failed (`memory_limit`).
  - A process killed by the kernel is reported as `killed`. Neither case is retried automatically.
  - A database-wide cap limits how many jobs run at once, and a per-user cap limits how many uploads can wait.
- **Login rate limits could be bypassed** by sending a forged `X-Forwarded-For` header, and the counters were per
  process. Both are fixed by the production settings above. This keeps the limits consistent across processes,
  but it is not protection against denial of service: throttled requests still reach Django and PostgreSQL.
  Bound request rates and bodies at the reverse proxy ([backend/README.md](backend/README.md#reverse-proxy)).

**Viewer**
- **Signing out left the model open.** Signing out now closes the open model, including a saved model still
  downloading or loading, and clears its data from the page. This also happens when the logout request fails,
  and when a different account signs in.

**API errors**
- **Malformed or concurrent requests no longer cause `500` errors.** These now get `400`:
  - non-object JSON bodies
  - non-text values in text fields
  - NUL characters in text fields and filters
  - an encoded NUL character in a GlobalId in the URL (now `404`)
  - a model name taken by a concurrent request

  Two simultaneous retries of the same version get `200` and `409`.

### Tests

- CI: the benchmark comparator step ran `node --test bench/`, which only Node 26 resolves to the test files inside
  the directory. On CI's Node 24 it failed, so every CI run since v0.1.0 stopped there and the end-to-end step
  never ran on GitHub (it ran locally). The step now names the test file.

- Backend: 155 → 233 tests, including CSRF refusal on every state-changing route and project-list isolation.
- End-to-end: 18 → 22 tests.

## v0.2.0 (2026-12-03): projects and IFC ingestion

Accounts, projects, stored IFC versions, IfcOpenShell extraction into PostgreSQL, stable element references,
element data API, and saved models in the viewer.

## v0.1.0: IFC viewer

Browser IFC viewer (That Open Components). A guest's file never leaves the browser.

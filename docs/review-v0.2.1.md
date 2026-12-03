# v0.2.1: review findings, reproductions and fixes

An independent code review of v0.2.0 (`9142265..47f806e`) reported ten findings. Each one was checked against
the code and the Django and DRF sources, then reproduced with a test that failed on v0.2.0. It was then fixed in
its own commit, and the same test passes now. One more issue, the `X-Forwarded-For` throttle bypass, came up
while fixing B3 and was handled the same way.

The reproductions were committed first as strict expected failures:
- `b752851`: 12 backend tests
- `3825a40`: the throttle bypass
- `7f637bd`: 3 viewer end-to-end tests
- `8a6e7f7`: 10 backend tests

Each fix commit removes its markers. The v0.2.0 failures below were recorded by running those tests against
v0.2.0 code with the markers ignored (`pytest --runxfail`; for the viewer, with `test.fail` removed).

Unless noted, tests are in `backend/tests/test_review_findings.py` (prefix `test_<finding>_`).

## A. Data integrity and identity

### A1. A stale worker attempt could commit over the attempt that owns the job (high)

| | |
|---|---|
| Cause | `ingest()`, `fail()` and the heartbeat wrote by primary key only. After a requeue, the old process could still commit `ready` and move `current_version`. The new attempt then failed on the unique snapshot key and marked the version `failed`, although it was current and had snapshots. |
| v0.2.0 | Stored anchors belonged to the stale attempt's transaction (`UUID('2005d2…') != UUID('02d7b1…')`). With two real worker processes, the version ended `failed` with `store_failed` while it was current. |
| Fix (`f0f0bdc`) | `ModelVersion.claim_token`, a new UUID per claim. Every write (heartbeat, give-up, fail, final store) is conditional on `(id, status=processing, claim_token)`. The final store locks the row first and raises `StaleAttempt` otherwise, rolling everything back. The child process gets `PR_SET_PDEATHSIG`, so it dies with its worker. |
| Tests | 5 tests: stale attempt cannot overwrite; after the owner committed, a stale attempt changes nothing; a stale heartbeat does not keep the new attempt alive; two overlapping worker processes; a retried version gets a new token. |

### A2. Upload vs. garbage collection (high)

| | |
|---|---|
| Cause | The `StoredFile` row was committed in its own transaction, and the version in a later one. `gc_files` could delete the row and the file in between. |
| v0.2.0 | `accepted version without its IFC bytes` |
| Fix (`fb50a53`) | The upload is staged to `tmp/`, hashed and fsynced, with no database access. One transaction then takes the per-file advisory lock, installs the file (restoring it if missing) and creates the version. `gc_files` takes the same lock, re-checks references, then deletes. The new `manage.py storage_check` reports missing, orphaned and stale files, and deletes orphans only under the lock. |
| Tests | 5 tests: GC waits for an in-flight upload; an upload waiting for GC restores the file; a crash between install and commit leaves a reported orphan; a GC crash after unlinking is reported and repaired by the next upload; orphans are deleted only on request. Disabling the lock fails both threaded tests. |

### A3. `first_version` wrong when versions finish out of order (medium)

| | |
|---|---|
| Cause | `first_version` was set only when the anchor was created. |
| v0.2.0 | v2 finished first, then v1: `first_version` stayed v2. |
| Fix (`db38d89`) | Reconciliation moves `first_version` back to an older version. `last_seen_version` only moves forward. |
| Test | `test_a3_first_version_is_the_earliest_even_when_versions_finish_out_of_order` |

### A4. Ambiguous identity: duplicated or reassigned GlobalIds (medium)

| | |
|---|---|
| Cause | For a GlobalId duplicated in a file, the lowest STEP id was kept. Across revisions, a different element could therefore take over the anchor's UUID. A class change was only a version-level warning. |
| v0.2.0 | A reassigned GlobalId moved the anchor to another element with no flag (`BimObject` had no review state). |
| Fix (`db38d89`) | `BimObject.needs_review` plus `review_reasons` (`duplicate_global_id`, `class_changed`; with version and details). Snapshots also get `duplicate_count`. The flag is shown in the API and in the viewer's "Stored in project" section. It is never cleared automatically. [ADR-002](adr/002-data-model-and-identity.md) sets binding rules for v0.3.0: no new tasks on flagged anchors, no silent transfer, no misleading highlights, and existing links kept for human review. |
| Tests | 4 tests: a reassigned GlobalId is flagged; a clean revision flags nothing; a duplicate in the first upload is flagged; the flag persists and the API shows it. Plus one viewer unit test for the panel text. |

### A5. Cross-model references not enforced by PostgreSQL (medium)

| | |
|---|---|
| Cause | `current_version`, `first_version`, `last_seen_version` and snapshot→anchor links were plain foreign keys. A row from another model was accepted. |
| v0.2.0 | `DID NOT RAISE IntegrityError` |
| Fix (`fb8013f`) | `UNIQUE (id, model_id)` on versions, and composite deferrable foreign keys for the model's current version and the anchor's first and last version. A `BEFORE INSERT` trigger on `element_snapshot` checks that a snapshot's version and anchor belong to the same model and carry the same GlobalId. The migrations refuse to run on inconsistent data. |
| Tests | 4 tests, including that deleting a project still removes everything. Store time for the 73 MB file: 2.09 s in v0.2.0, 2.05 s in v0.2.1 (no measurable trigger cost). |

## B. Security and resources

### B1. Upload bytes read before authentication, authorization and the size limit (high)

| | |
|---|---|
| Cause | Django's CSRF check reads `request.POST` on every POST. For multipart this parses the whole body, spooling files to disk. DRF triggers it for signed-in users before the view's checks run; `csrf_protect` on login and register triggers it for anonymous users. |
| v0.2.0 | `200133 of 200133 bytes read for a request that was rejected` (a stranger's upload). The same happened for an anonymous multipart POST to login. |
| Fix (`e4d2f7a`) | Uploads take the raw request body (`application/octet-stream`, file name in `X-File-Name`), still with CSRF. The `RequestBodyPolicy` middleware runs first and refuses multipart everywhere and form bodies under `/api/` (`415`), plus oversized JSON bodies (`413`), all from the headers. The upload view checks ownership, `Content-Length`, the size limit and the pending quota, then streams the body once into storage. |
| Tests | 14 rejection cases, all asserting 0 bytes read through the real WSGI handler with CSRF enforced: anonymous, stranger and viewer-member uploads; missing or wrong CSRF token; multipart to upload (owner and stranger), login and register; a form body and an oversized JSON body under `/api/`; another content type; missing and oversized `Content-Length`. Over-quota uploads are covered in B2. An accepted upload is read exactly once; a body longer than its `Content-Length` is not read past it. |
| Limit | This is application level. A reverse proxy still receives the bytes, and must bound and stream them ([backend/README.md](../backend/README.md#reverse-proxy)). |

### B2. No limit on extraction memory or concurrency (high)

| | |
|---|---|
| Cause | Nothing bounded memory per job, jobs at once, or uploads waiting per user. |
| v0.2.0 | A job allocating past the limit was requeued (`('queued', None, 1)`). `claim()` started a second job while one was processing. With the pending cap set to 1, a second pending upload got `201`. |
| Fix (`4c2b481`) | Resident-memory watchdog (`INGEST_MEMORY_LIMIT_MB`, default 3072). `RLIMIT_AS` backstop at twice that. Single-threaded math libraries in the child. `memory_limit` and `killed` failures are not retried. `INGEST_MAX_CONCURRENT` (default 1) is enforced under an advisory lock in `claim()`. `MAX_PENDING_UPLOADS_PER_USER` (default 10) is enforced under a per-user lock, before the body is read. `MAX_UPLOAD_MB` default 500 → 250. Defaults and measurements: [backend/README.md](../backend/README.md#sizing). |
| Tests | 9 tests: watchdog; address-space backstop; a `SIGKILL`ed job is not retried and the worker continues; the cap, sequentially and with 8 workers claiming at once; the pending cap with 0 bytes read, sequentially and with 6 concurrent uploads; identical re-uploads not counted. The full corpus, including the 73 MB file, passes under the defaults. |

### B3. Production rate limiting and proxies (medium)

| | |
|---|---|
| Cause | The throttle counters used each process's memory cache. DRF's `NUM_PROXIES` was unset, so clients were identified by the whole `X-Forwarded-For` header **they** sent. |
| v0.2.0 | Production used `LocMemCache`. After two failed logins (limit 2/min), a third with a forged `X-Forwarded-For` got `400` instead of `429`. |
| Fix (`fed66f8`) | Production keeps the counters in PostgreSQL (`DatabaseCache`, `createcachetable`). `TRUSTED_PROXY_COUNT` (default 0) sets `NUM_PROXIES`, and `X-Forwarded-Proto` is trusted only with a declared proxy. Production requires explicit `DJANGO_CSRF_TRUSTED_ORIGINS`. |
| Tests | 7 tests: shared cache in production; a forged header cannot escape the throttle; counters are stored in the cache table; with 0 proxies forwarded headers are ignored; behind one proxy, clients are told apart and a prepended forged address changes nothing; missing CSRF origins refuse to start; the HTTPS header is trusted only behind a proxy. |
| Limit | This makes limits consistent. It is **not** denial-of-service protection: throttled requests still reach Django and PostgreSQL. |

## C. Robustness

### C1. Signing out left the loaded model visible (medium)

| | |
|---|---|
| v0.2.0 | 5 s after Sign out, the viewer was still `ready` with the model in all three cases: a saved model, a local file, and a saved model whose download finished after sign-out. |
| Fix (`97a9fd6`) | `ViewerEngine.unload()`. `closeModel()` clears the engine, tree, panel, status, source, the file offered for saving and the test hooks. It also invalidates downloads, loads and selections still in flight; engine loads and unloads are serialized. It runs before the logout request, so the model closes even if the request fails, and again whenever the signed-in account changes. |
| Tests | 4 end-to-end tests in `apps/viewer/tests/e2e/platform.spec.ts`: the 3 above, plus a failed logout request. |

### C2. Validation and conflicts answered with `500` (low)

| | |
|---|---|
| v0.2.0 | `500` for JSON arrays, numbers or NUL characters on every write route except logout and retry. Also `500` for NUL characters in element filters, a model name taken between check and insert (`IntegrityError`), and the second of two simultaneous retries (`ValueError`). |
| Fix (`069dee0`) | Write views accept only a JSON object. Text fields are checked for type, length and NUL characters. Model names rely on the unique constraint inside a savepoint. `retry_version` raises `Conflict` (`409`) under the row lock. |
| Tests | Generated over every write route × 7 malformed bodies (never 5xx; 4xx answers are JSON), NUL filters, a concurrent name, concurrent retries (`[200, 409]`). |
| Follow-up | The final verification of v0.2.1 found one more case: an encoded NUL in the GlobalId of `GET /api/versions/{id}/elements/{globalId}/` and `GET /api/models/{id}/objects/{globalId}/` was `500` (members only; the same in v0.2.0). It is now `404`, tested for both routes (`test_c2_an_encoded_nul_in_a_global_id_url_is_a_404`). |
| Note | A duplicate model name, whether found by the check or by the constraint, is `400`, as in v0.2.0, the same as a taken username. The plan suggested `409` for the race case; one status for one condition is clearer. |

### C3. Test gaps

| | |
|---|---|
| Added (`13f4632`) | `backend/tests/test_permissions.py`: every state-changing route, plus login, register and logout, answers `403` without the CSRF header and changes nothing. The token is accepted when sent. The project list shows each user only their own projects. Disabling DRF's CSRF enforcement fails 8 of the route cases. |

## Not changed

- **Memory still grows with file size**: about 11 × the file + 150 MB, because IfcOpenShell holds the file in
  memory and rows are built before the transaction. The limits stop oversized jobs; they do not make them fit.
  Streaming inserts are future work.
- **Each user's pending quota is enforced, but not fairness between users**: one user can still keep the single
  processing slot busy with large files.
- **The watchdog samples every 0.25 s.** An allocation faster than that is caught by the address-space backstop
  or the operating-system limit (`MemoryMax`), and then fails as `memory_limit` or `killed`.
- **Monitoring can pause during the store stage.** The worker's heartbeat update waits for the version row lock
  that the job holds while saving its results, so memory and timeout checks pause for that stage (about 2 s for
  the 73 MB file). The address-space and operating-system limits still apply.
- **No packaged deployment.** The proxy and systemd settings are documented examples, not tested configuration.

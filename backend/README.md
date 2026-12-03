# Backend (v0.2.1)

Django + Django REST Framework, PostgreSQL and IfcOpenShell. It stores uploaded IFC files, extracts every element
into PostgreSQL in a background worker, and serves projects, versions and element data to the viewer under `/api/`.

The guest viewer does not need the backend. Run this only for accounts and saved projects.

## Requirements

- Python 3.12. If your system Python is older, [uv](https://docs.astral.sh/uv/) can install it: `uv python install 3.12`.
- PostgreSQL 14 or newer.
- RAM for extraction: about 11 × the IFC file size + 150 MB per job (73 MB IFC: 0.8 GB peak). See [Sizing](#sizing).

## Set up

```bash
cd backend
python3.12 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements.txt        # add requirements-dev.txt for tests/lint

# Database: a dedicated role and database (run as a PostgreSQL superuser, e.g. `sudo -u postgres psql`)
#   CREATE ROLE bim_platform LOGIN CREATEDB PASSWORD '<choose one>';
#   CREATE DATABASE bim_platform OWNER bim_platform;
# CREATEDB is only needed to run the tests (pytest creates test_bim_platform).

cp .env.example .env && chmod 600 .env
# Edit .env: DJANGO_SECRET_KEY, POSTGRES_PASSWORD, STORAGE_ROOT (a directory outside the repository)
.venv/bin/python manage.py migrate
.venv/bin/python manage.py createcachetable        # rate-limit counters (used in BIM_ENV=prod)
.venv/bin/python manage.py createsuperuser        # optional: for /admin/ (read-only views of the stored data)
```

Generate a secret key with `python -c "import secrets; print(secrets.token_urlsafe(50))"`.

## Run (development)

Three processes, in three terminals:

```bash
.venv/bin/python manage.py runserver 127.0.0.1:8000     # API
.venv/bin/python manage.py ingest_worker                 # processes uploaded files
cd ../apps/viewer && npm run dev                         # http://127.0.0.1:5174, proxies /api to :8000
```

Open the viewer and click **Sign in** → **Create one**. Self-registration is allowed when `ALLOW_SIGNUP=true`
(the default in `BIM_ENV=dev` only).

## Configuration (`backend/.env` or environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `BIM_ENV` | `dev` | `dev`, `test` or `prod`. `prod` requires `DJANGO_SECRET_KEY` and `DJANGO_CSRF_TRUSTED_ORIGINS`, enables secure cookies, HSTS and the HTTPS redirect, and keeps rate-limit counters in PostgreSQL. |
| `DJANGO_SECRET_KEY` | dev-only key | Required in `prod`. |
| `DJANGO_ALLOWED_HOSTS` | `127.0.0.1,localhost` | |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | `http://127.0.0.1:5174,http://localhost:5174` | Origins of the viewer pages that may post to the API (the dev server's by default). Required in `prod`, e.g. `https://bim.example.org`. |
| `TRUSTED_PROXY_COUNT` | `0` | Reverse proxies in front of Django that append to `X-Forwarded-For` and set `X-Forwarded-Proto`. `0`: both headers are ignored and clients are identified by their socket address. Behind one nginx: `1`. |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT` | `bim_platform`, …, `127.0.0.1`, `5432` | |
| `STORAGE_ROOT` | `<repo>/.local-storage/` (gitignored) | Where uploaded IFC files are kept, by SHA-256. Keep it outside the repository and back it up. |
| `MAX_UPLOAD_MB` | `250` | Larger uploads get `413`, before any byte is read. |
| `MAX_PENDING_UPLOADS_PER_USER` | `10` | Versions per user that may be queued or processing; more uploads get `429` until some finish. |
| `INGEST_MEMORY_LIMIT_MB` | `3072` | Resident memory one extraction job may use. Above it the job is stopped and fails with `memory_limit`. `0` disables. |
| `INGEST_ADDRESS_SPACE_LIMIT_MB` | 2 × the above | Virtual address space limit (`RLIMIT_AS`) of the job's process, a backstop for very fast allocations. Not physical memory. `0` disables. |
| `INGEST_MAX_CONCURRENT` | `1` | Jobs processing at the same time across **all** workers (checked in the database when a job is claimed). |
| `ALLOW_SIGNUP` | `true` in dev, else `false` | Self-registration through `POST /api/auth/register`. |
| `THROTTLE_AUTH`, `THROTTLE_UPLOAD` | `20/min`, `60/hour` | Rate limits for login/register and uploads. |
| `SECURE_HSTS_PRELOAD` | `false` | Only in `prod`. |

## Worker

`manage.py ingest_worker` polls the `model_version` table for queued uploads
(`SELECT … FOR UPDATE SKIP LOCKED`, so several workers can run side by side). Each file is processed in a separate
child process, which releases memory after every file and survives crashes in IfcOpenShell's C++ code.

- Options: `--once` (exit when the queue is empty), `--poll SECONDS` (default 2), `--timeout SECONDS` (default 1800).
- A job whose heartbeat is older than 2 minutes (worker killed) is requeued; after 3 attempts it is marked `failed`.
  Each attempt has its own claim token: an attempt that was requeued and replaced cannot write anything any more,
  and a job's child process exits when its worker dies.
- Resource failures are not retried automatically: `memory_limit` (above `INGEST_MEMORY_LIMIT_MB`) and `killed`
  (the process got `SIGKILL`, usually the kernel or a cgroup running out of memory). Crashes and timeouts are
  retried as above.
- While a job saves its results to the database (the last stage, about 2 s for the 73 MB file), the worker's
  memory and timeout checks can pause: its heartbeat update waits for the row lock the job holds until it
  commits. During that window only the address-space limit (`INGEST_ADDRESS_SPACE_LIMIT_MB`) and the
  operating-system limit (`MemoryMax`) still apply.
- `SIGTERM` to the worker process lets the current file finish first. (`Ctrl-C` in a terminal also interrupts the
  child process; that job is then requeued as described above.)
- Failed versions can be retried from the project page or with `POST /api/versions/{id}/retry/`.

`manage.py gc_files [--dry-run]` deletes stored files that no version references any more (after deleting a
project). It is safe to run while uploads are in progress: installing a file, creating its version and deleting
an unreferenced file take the same per-file lock.

`manage.py storage_check [--delete-orphans] [--tmp-age-hours 24]` compares the file store with the database:
rows whose file is missing (with the versions that need it; uploading the same file again restores it), files
without a row, and stale upload staging files. It exits with status 1 while problems remain, so it can run from
cron or monitoring.

## API

Session authentication with CSRF protection, JSON only. Resources outside your projects return `404`.

| Method & path | Purpose |
|---|---|
| `GET /api/health` | liveness |
| `GET /api/auth/csrf`, `GET /api/auth/me`, `POST /api/auth/login`, `POST /api/auth/logout`, `POST /api/auth/register` | session |
| `GET/POST /api/projects/`, `GET/PATCH/DELETE /api/projects/{id}/` | projects you are a member of |
| `GET/POST /api/projects/{id}/models/`, `GET/PATCH /api/models/{id}/` | models (e.g. Architecture, Structure) |
| `GET/POST /api/models/{id}/versions/` | list versions; upload (raw body, see below): `201` queued, `200` identical file already present |
| `GET /api/versions/{id}/`, `POST /api/versions/{id}/retry/` | status, stats, warnings, error; retry a failed version |
| `GET /api/versions/{id}/file` | the original IFC file |
| `GET /api/versions/{id}/elements/?ifc_class=&storey=&q=&page=&page_size=` | element summaries, 200 per page (max 1000) |
| `GET /api/versions/{id}/elements/{globalId}/` | all stored data of one element, plus its stable reference |
| `GET /api/models/{id}/objects/{globalId}/` | stable reference of an element and the versions it appears in |

Write requests take a JSON object; anything else is `400`. Malformed bodies, non-text values, NUL characters in
text fields, filters and GlobalIds in URLs, and the known concurrent conflicts (duplicate model names,
simultaneous retries) get controlled `4xx` answers; the tests cover these cases, not every possible input.

### Uploading a file

```
POST /api/models/{id}/versions/
Content-Type: application/octet-stream
Content-Length: <size>
X-File-Name: <URL-encoded file name>      (display only; defaults to model.ifc)
X-CSRFToken: <token from GET /api/auth/csrf>
<the IFC file's bytes>
```

The checks run in this order, and each rejection happens before any byte of the body is read:

1. not found (`404`)
2. not an owner (`403`)
3. CSRF (`403`)
4. other content types (`415`; multipart is refused everywhere)
5. no `Content-Length` (`411`)
6. larger than `MAX_UPLOAD_MB` (`413`)
7. too many pending uploads (`429`)

The body is then streamed to disk once, hashed and validated. A body longer than its `Content-Length` is not
read past it.

Data model and identity rules: [ADR-002](../docs/adr/002-data-model-and-identity.md). Elements whose identity is
ambiguous (duplicated GlobalId, changed IFC class) carry `needs_review: true` and `review_reasons`.

## Tests and checks

```bash
.venv/bin/pip install --require-hashes -r requirements-dev.txt
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/python manage.py makemigrations --check --dry-run
BIM_ENV=prod DJANGO_SECRET_KEY=<any 50+ chars> DJANGO_CSRF_TRUSTED_ORIGINS=https://bim.example.test \
  .venv/bin/python manage.py check --deploy --fail-level WARNING
.venv/bin/pytest -q                  # needs PostgreSQL; uses a temporary test database and storage directory
.venv/bin/pytest -m corpus           # local only: ingests corpus/files and compares with tools/reference/out
```

The viewer's end-to-end tests start this backend with [`scripts/e2e-server.sh`](scripts/e2e-server.sh) on a
separate, emptied `bim_platform_e2e` database (create it like the main one, owned by the same role).

## Backups

PostgreSQL holds projects, versions and extracted data; `STORAGE_ROOT` holds the original files. Back up both:
`pg_dump -Fc bim_platform > bim_platform.dump` plus a copy of `STORAGE_ROOT`. Extracted data can always be
re-derived from the stored files, but project, model and version records cannot.

## Production notes

v0.2.1 has no packaged deployment yet (Docker Compose is planned). For a self-hosted install:

- Run `BIM_ENV=prod` behind an HTTPS reverse proxy that serves the viewer's `dist/` and forwards `/api/` and
  `/admin/` to a WSGI server bound to `127.0.0.1` (e.g. gunicorn with threads).
- Run the `ingest_worker` under a process supervisor.
- Run `manage.py collectstatic` (admin static files) and `manage.py createcachetable` (rate-limit counters).

### Reverse proxy

The application refuses oversized, unauthorized or over-quota uploads from their headers, before reading the
body (Django reads 0 bytes, which the tests measure). That does not stop a client from *sending* bytes: by
default nginx buffers the whole request body before passing it on. It also does not limit request rates or slow
clients. Those belong to the proxy.

Example for nginx, with `TRUSTED_PROXY_COUNT=1` in the backend's environment:

```nginx
limit_req_zone  $binary_remote_addr zone=api:10m  rate=10r/s;
limit_conn_zone $binary_remote_addr zone=perip:10m;

server {
    # listen 443 ssl; server_name, certificates, root for the viewer's dist/ ...
    client_max_body_size 1m;                 # API requests are small JSON
    client_body_timeout  30s;
    limit_conn perip 20;

    location /api/ {
        limit_req zone=api burst=20 nodelay;
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host              $host;
        proxy_set_header X-Forwarded-For   $remote_addr;   # overwrite, never append a client-supplied value
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    # Uploads: allow MAX_UPLOAD_MB plus some slack, and stream to Django so its header checks run before the
    # body is transferred.
    location ~ ^/api/models/[^/]+/versions/$ {
        client_max_body_size 251m;
        proxy_request_buffering off;
        proxy_read_timeout 300s;
        limit_req zone=api burst=5;
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host              $host;
        proxy_set_header X-Forwarded-For   $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

The backend's own rate limits (`THROTTLE_AUTH`, `THROTTLE_UPLOAD`) count per client in PostgreSQL. This makes
them consistent across server processes, but it is not denial-of-service protection: every throttled request
still reaches Django and the database. Use the proxy, or a network service in front of it, for that.

### Worker isolation

Run the worker as its own service with an operating-system memory ceiling, so a file that slips past the
application limits cannot take memory from the API or PostgreSQL. For example, with systemd:

```ini
[Service]
ExecStart=/srv/bim/backend/.venv/bin/python manage.py ingest_worker
MemoryMax=4G           # >= INGEST_MAX_CONCURRENT x INGEST_MEMORY_LIMIT_MB + worker overhead
CPUQuota=200%
TasksMax=256
```

A job killed by this ceiling fails with `killed` and is not retried automatically.

### Sizing

Measured on the development VM (container limit 45 GiB and 10 CPUs, PostgreSQL 14) with the corpus files:

- **Peak resident memory is about 11 × the IFC file size + 150 MB.** For example, 801 MB for the 73 MB file and
  587 MB for the 49 MB file. IfcOpenShell holds the whole file in memory, and the extracted rows are built
  before the database transaction.
- **Virtual size is not memory use.** With NumPy's default OpenBLAS thread pool (one thread per visible CPU,
  64 here), the same 73 MB job reserved 3.4 GB of address space but used only 0.8 GB of physical memory. The
  child process now runs single-threaded math libraries, which brought its virtual peak to 0.9 GB at the same
  speed. The memory limit therefore watches resident memory (`VmRSS`, every 0.25 s). The address-space limit is
  only a coarse backstop, set at twice the memory limit.
- **The defaults keep each limit within the next one:**
  - `MAX_UPLOAD_MB=250` → about 2.9 GB peak, within `INGEST_MEMORY_LIMIT_MB=3072`.
  - `INGEST_MAX_CONCURRENT=1` → one job's 3 GB within a 4 GB worker service.
  - Raise them together: `INGEST_MEMORY_LIMIT_MB` ≥ 11 × `MAX_UPLOAD_MB` + 150, and the service's memory ≥
    `INGEST_MAX_CONCURRENT` × `INGEST_MEMORY_LIMIT_MB` + about 300 MB.
- **Storage:** each distinct file (by SHA-256) is stored once; extracted element rows grow with every version,
  since snapshots are never overwritten.

### Upgrading from v0.2.0

1. Stop the `ingest_worker` processes. Jobs that are processing during the upgrade are requeued by the stale-job
   check.
2. Install the new code, then run `manage.py migrate`. The migrations check that existing rows already
   satisfy the new same-model constraints, and stop with a readable message if not.
3. Run `manage.py createcachetable`.
4. Set `DJANGO_CSRF_TRUSTED_ORIGINS`, and set `TRUSTED_PROXY_COUNT` if you run behind a proxy.
5. Start the workers again.
6. Clients that upload with multipart must switch to the raw-body upload above. The bundled viewer already has.

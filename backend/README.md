# Backend (v0.2.0)

Django + Django REST Framework, PostgreSQL and IfcOpenShell. It stores uploaded IFC files, extracts every element
into PostgreSQL in a background worker, and serves projects, versions and element data to the viewer under `/api/`.

The guest viewer does not need the backend. Run this only for accounts and saved projects.

## Requirements

- Python 3.12. If your system Python is older, [uv](https://docs.astral.sh/uv/) can install it: `uv python install 3.12`.
- PostgreSQL 14 or newer.
- About 1 GB of free RAM per worker for the largest files we tested (73 MB IFC: 0.8 GB peak).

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
| `BIM_ENV` | `dev` | `dev`, `test` or `prod`. `prod` requires `DJANGO_SECRET_KEY` and enables secure cookies, HSTS and the HTTPS redirect. |
| `DJANGO_SECRET_KEY` | dev-only key | Required in `prod`. |
| `DJANGO_ALLOWED_HOSTS` | `127.0.0.1,localhost` | |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | `http://127.0.0.1:5174,http://localhost:5174` | Origins of the viewer pages that may post to the API (the dev server's by default). |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT` | `bim_platform`, …, `127.0.0.1`, `5432` | |
| `STORAGE_ROOT` | `<repo>/.local-storage/` (gitignored) | Where uploaded IFC files are kept, by SHA-256. Keep it outside the repository and back it up. |
| `MAX_UPLOAD_MB` | `500` | Larger uploads get `413`. |
| `ALLOW_SIGNUP` | `true` in dev, else `false` | Self-registration through `POST /api/auth/register`. |
| `THROTTLE_AUTH`, `THROTTLE_UPLOAD` | `20/min`, `60/hour` | Rate limits for login/register and uploads. |
| `SECURE_HSTS_PRELOAD` | `false` | Only in `prod`. |

## Worker

`manage.py ingest_worker` polls the `model_version` table for queued uploads
(`SELECT … FOR UPDATE SKIP LOCKED`, so several workers can run side by side). Each file is processed in a separate
child process, which releases memory after every file and survives crashes in IfcOpenShell's C++ code.

- Options: `--once` (exit when the queue is empty), `--poll SECONDS` (default 2), `--timeout SECONDS` (default 1800).
- A job whose heartbeat is older than 2 minutes (worker killed) is requeued; after 3 attempts it is marked `failed`.
- `SIGTERM` to the worker process lets the current file finish first. (`Ctrl-C` in a terminal also interrupts the
  child process; that job is then requeued as described above.)
- Failed versions can be retried from the project page or with `POST /api/versions/{id}/retry/`.

`manage.py gc_files [--dry-run]` deletes stored files that no version references any more (after deleting a
project).

## API

Session authentication with CSRF protection, JSON only. Resources outside your projects return `404`.

| Method & path | Purpose |
|---|---|
| `GET /api/health` | liveness |
| `GET /api/auth/csrf`, `GET /api/auth/me`, `POST /api/auth/login`, `POST /api/auth/logout`, `POST /api/auth/register` | session |
| `GET/POST /api/projects/`, `GET/PATCH/DELETE /api/projects/{id}/` | projects you are a member of |
| `GET/POST /api/projects/{id}/models/`, `GET/PATCH /api/models/{id}/` | models (e.g. Architecture, Structure) |
| `GET/POST /api/models/{id}/versions/` | list versions; upload (multipart `file`): `201` queued, `200` identical file already present, `413`, `415` |
| `GET /api/versions/{id}/`, `POST /api/versions/{id}/retry/` | status, stats, warnings, error; retry a failed version |
| `GET /api/versions/{id}/file` | the original IFC file |
| `GET /api/versions/{id}/elements/?ifc_class=&storey=&q=&page=&page_size=` | element summaries, 200 per page (max 1000) |
| `GET /api/versions/{id}/elements/{globalId}/` | all stored data of one element, plus its stable reference |
| `GET /api/models/{id}/objects/{globalId}/` | stable reference of an element and the versions it appears in |

Data model and identity rules: [ADR-002](../docs/adr/002-data-model-and-identity.md).

## Tests and checks

```bash
.venv/bin/pip install --require-hashes -r requirements-dev.txt
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/python manage.py makemigrations --check --dry-run
BIM_ENV=prod DJANGO_SECRET_KEY=<any 50+ chars> .venv/bin/python manage.py check --deploy --fail-level WARNING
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

v0.2.0 has no packaged deployment yet (Docker Compose is planned for v0.3.0). For a self-hosted install, run
`BIM_ENV=prod` behind an HTTPS reverse proxy that serves the viewer's `dist/` and forwards `/api/` and `/admin/`
to a WSGI server (e.g. gunicorn) bound to `127.0.0.1`, plus one `ingest_worker` under a process supervisor. Run
`manage.py collectstatic` for the admin's static files.

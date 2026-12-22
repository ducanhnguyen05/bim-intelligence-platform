#!/usr/bin/env bash
# Backend for the full-stack Playwright tests: Django on 127.0.0.1:8000 plus the ingestion worker,
# using a separate, freshly emptied database (*_e2e) and a throwaway storage directory.
# Started by apps/viewer/playwright.config.ts; stops the worker when the server exits.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-.venv/bin/python}"
[ -x "$PY" ] || PY=python

export BIM_ENV=test
export ALLOW_SIGNUP=true
export POSTGRES_DB="${E2E_POSTGRES_DB:-bim_platform_e2e}"
export STORAGE_ROOT="${E2E_STORAGE_ROOT:-${TMPDIR:-/tmp}/bim-platform-e2e-storage}"
export THROTTLE_AUTH=1000/min THROTTLE_UPLOAD=1000/hour THROTTLE_ASSISTANT=1000/hour
# Smaller document limits for this throwaway profile (CP3-D5); the defaults are 100 MB per PDF and 5 GB per project.
export DOCUMENT_MAX_UPLOAD_MB="${DOCUMENT_MAX_UPLOAD_MB:-25}" DOCUMENT_PROJECT_QUOTA_MB="${DOCUMENT_PROJECT_QUOTA_MB:-1024}"
# The assistant with the scripted test provider (labelled "not AI"): no model server, no network, reproducible.
# Projects still need ai_mode=local (manage.py ai_policy), so every other project keeps the assistant off.
export AI_ENABLED=true AI_PROVIDER=fake
export DJANGO_SERVER_LOG_LEVEL=WARNING
export DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost
export DJANGO_CSRF_TRUSTED_ORIGINS=http://127.0.0.1:4173,http://localhost:4173

case "$STORAGE_ROOT" in
  *e2e*) ;;
  *) echo "Refusing to wipe STORAGE_ROOT=$STORAGE_ROOT (the path must contain 'e2e')" >&2; exit 1 ;;
esac
rm -rf "$STORAGE_ROOT" && mkdir -p "$STORAGE_ROOT"
"$PY" manage.py e2e_reset_db

"$PY" manage.py ingest_worker --poll 0.5 &
WORKER=$!
trap 'kill "$WORKER" 2>/dev/null || true' EXIT INT TERM
"$PY" manage.py runserver 127.0.0.1:8000 --noreload

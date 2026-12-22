#!/usr/bin/env bash
# Restores a backup made by backup.sh, REPLACING the current database and file storage (IFC files, document PDFs).
#   ./restore.sh backups/20261215T120000Z          # asks for confirmation
#   ./restore.sh --yes backups/20261215T120000Z    # no question (scripts, CI)
# The services may be running or stopped; afterwards everything is started and checked.
set -euo pipefail
cd "$(dirname "$0")"

yes=false
if [ "${1:-}" = "--yes" ]; then yes=true; shift; fi
src=${1:?usage: restore.sh [--yes] <backup directory>}
[ -d "$src" ] || { echo "no such backup directory: $src" >&2; exit 1; }

(cd "$src" && sha256sum --check --quiet SHA256SUMS) || { echo "checksum mismatch: the backup is damaged" >&2; exit 1; }

if ! $yes; then
  read -r -p "Replace ALL current data with the backup in $src? Type 'restore': " answer
  [ "$answer" = "restore" ] || { echo "cancelled"; exit 1; }
fi

echo "stopping the application (the database stays up)"
docker compose stop web api worker >/dev/null
docker compose up -d --wait db

echo "database ← $src/db.dump"
docker compose exec -T db dropdb -U bim_platform --if-exists --force bim_platform
docker compose exec -T db createdb -U bim_platform -O bim_platform bim_platform
docker compose exec -T db pg_restore -U bim_platform -d bim_platform --no-owner --role=bim_platform --exit-on-error < "$src/db.dump"

echo "file storage ← $src/storage.tar.gz"
docker compose run --rm --no-deps -T --entrypoint sh api -c \
  'find /data/storage -mindepth 1 -delete && tar -xzf - -C /data/storage' < "$src/storage.tar.gz"

echo "starting and checking"
docker compose up -d --wait
# Every stored file the database refers to must be present: IFC files, and document PDFs re-hashed byte by byte.
docker compose run --rm --no-deps -T api python manage.py storage_check
docker compose run --rm --no-deps -T api python manage.py documents_check --verify
echo "restore complete"

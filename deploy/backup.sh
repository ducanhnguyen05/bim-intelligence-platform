#!/usr/bin/env bash
# Online backup of the database and the file storage (IFC files and service document PDFs) into
# backups/<UTC time>/ (or the directory given).
#
# Order matters: the database first, then the files. Stored files are content-addressed and only deleted by
# `manage.py gc_files` (IFC) or `manage.py documents_check --delete` (unreferenced PDFs older than a day), so every
# file the dump refers to is still there when the storage is copied (files uploaded in between are extra, and
# harmless). Do not run either of them during a backup.
set -euo pipefail
cd "$(dirname "$0")"

dest=${1:-backups/$(date -u +%Y%m%dT%H%M%SZ)}
umask 077
mkdir -p "$dest"

echo "database → $dest/db.dump"
docker compose exec -T db pg_dump -U bim_platform -d bim_platform --format=custom --compress=6 > "$dest/db.dump"

echo "file storage (IFC, documents) → $dest/storage.tar.gz"
docker compose run --rm --no-deps -T --entrypoint tar api -C /data/storage -czf - . > "$dest/storage.tar.gz"

{
  echo "created_utc=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "image_tag=${IMAGE_TAG:-0.5.0}"
  echo "postgres=$(docker compose exec -T db postgres --version)"
} > "$dest/manifest.txt"
(cd "$dest" && sha256sum db.dump storage.tar.gz manifest.txt > SHA256SUMS)
echo "backup complete: $dest ($(du -sh "$dest" | cut -f1))"

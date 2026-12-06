#!/usr/bin/env bash
# A fresh demonstration database for the CP3.1 real-model browser verification (brief §29), separate from the
# evaluation database (bim_platform_ai), because the demo confirms proposals and so changes data. One database per
# model run (DEMO_DB), so both models start from the same data. Created (or emptied) with the e2e reset command,
# which only touches databases whose name ends in _e2e; then the synthetic demo is seeded and the assistant enabled
# for it. Demo passwords go to a mode-600 file outside the repository; they are never printed.
#
#   DEMO_DB=bim_platform_cp31qwen_e2e bash bench/ai/cp31/demo-db.sh
set -euo pipefail
DEMO_DB=${DEMO_DB:?DEMO_DB}
case "$DEMO_DB" in bim_platform_*_e2e) ;; *) echo "DEMO_DB must be a bim_platform_*_e2e database" >&2; exit 1 ;; esac
CREDS=${DEMO_CREDENTIALS:-/home/user/persistent/llm/cp31/demo-credentials-$DEMO_DB.txt}
cd /home/user/persistent/bim-ai-v2/backend
set -a; . ./.env; set +a
unset STORAGE_ROOT HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy
export POSTGRES_DB=$DEMO_DB STORAGE_ROOT=/home/user/persistent/llm/cp31/storage-$DEMO_DB ALLOW_DEMO_DATA=true
mkdir -p "$STORAGE_ROOT" "$(dirname "$CREDS")"
.venv/bin/python manage.py e2e_reset_db
rm -f "$CREDS"  # the passwords of the database just emptied; seed_demo writes new ones
( umask 077; .venv/bin/python manage.py seed_demo --credentials-file "$CREDS" > /dev/null )
chmod 600 "$CREDS"
.venv/bin/python manage.py ai_policy --project "Riverside Clinic (demo)" --mode local
echo "Demo database $DEMO_DB ready; credentials in $CREDS (mode 600)."

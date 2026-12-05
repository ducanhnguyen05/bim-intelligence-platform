#!/usr/bin/env bash
# A fresh demonstration database for the CP3 real-model browser demo, separate from the evaluation database
# (bim_platform_ai), because the demo confirms proposals and so changes data. Created (or emptied) with the
# e2e reset command, which only touches databases whose name ends in _e2e; then the synthetic demo is seeded and the
# assistant enabled for it. Demo passwords go to a mode-600 file outside the repository; they are never printed.
set -euo pipefail
DEMO_DB=${DEMO_DB:-bim_platform_cp3demo_e2e}
case "$DEMO_DB" in bim_platform_*_e2e) ;; *) echo "DEMO_DB must be a bim_platform_*_e2e database" >&2; exit 1 ;; esac
CREDS=${DEMO_CREDENTIALS:-/home/user/persistent/llm/cp3/demo-credentials.txt}
cd /home/user/persistent/bim-ai-v2/backend
set -a; . ./.env; set +a
unset STORAGE_ROOT HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy
export POSTGRES_DB=$DEMO_DB STORAGE_ROOT=/home/user/persistent/llm/cp3/storage-demo ALLOW_DEMO_DATA=true
mkdir -p "$STORAGE_ROOT" "$(dirname "$CREDS")"
.venv/bin/python manage.py e2e_reset_db
rm -f "$CREDS"  # the passwords of the database just emptied; seed_demo writes new ones
( umask 077; .venv/bin/python manage.py seed_demo --credentials-file "$CREDS" > /dev/null )
chmod 600 "$CREDS"
.venv/bin/python manage.py ai_policy --project "Riverside Clinic (demo)" --mode local
echo "Demo database $DEMO_DB ready; credentials in $CREDS (mode 600)."

#!/usr/bin/env bash
# CP4 evaluation databases (synthetic Riverside Clinic only). One template, seeded once on the evaluation day, and
# one byte-identical copy per run, so that every run starts from the same fixture: the same rows, ids, deadlines and
# stock. The seed's deadlines are relative to the day it runs, so the template is seeded on the day of the runs, as
# the CI reachability check seeds and runs on one day.
#
#   bash bench/ai/cp4/eval-db.sh template          create (or empty) and seed bim_platform_cp4tpl_e2e
#   bash bench/ai/cp4/eval-db.sh copy <name>       create bim_platform_cp4_<name>_e2e from the template
#
# Names end in _e2e, the repository's marker for databases that tools may empty (e2e_reset_db refuses any other).
# The normal development database and the CP3.1 evaluation database are never touched. Demo passwords go to a
# mode-600 file outside the repository and are never printed. The template's fixture: seed_demo, the assistant
# enabled for the demo project (ai_policy --mode local) and the evaluation fixture (harness.prepare: a viewer
# account and the injected task instruction).
set -euo pipefail
REPO=/home/user/persistent/bim-ai-v2
LLM=/home/user/persistent/llm/cp4
TEMPLATE=bim_platform_cp4tpl_e2e
cd "$REPO/backend"
set -a; . ./.env; set +a
unset STORAGE_ROOT HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy
export STORAGE_ROOT=$LLM/storage ALLOW_DEMO_DATA=true
mkdir -p "$STORAGE_ROOT"
case "${1:-}" in
  template)
    export POSTGRES_DB=$TEMPLATE
    CREDS=$LLM/demo-credentials-$TEMPLATE.txt
    .venv/bin/python manage.py e2e_reset_db
    rm -f "$CREDS"
    ( umask 077; .venv/bin/python manage.py seed_demo --credentials-file "$CREDS" > /dev/null )
    chmod 600 "$CREDS"
    .venv/bin/python manage.py ai_policy --project "Riverside Clinic (demo)" --mode local
    .venv/bin/python "$REPO/bench/ai/cp4/fixture.py" prepare
    .venv/bin/python manage.py verify_inventory
    SNAP=$LLM/results/template.snapshot.json
    mkdir -p "$LLM/results"
    [ -e "$SNAP" ] && { echo "$SNAP exists: runs may already use this template; move it away deliberately" >&2; exit 1; }
    .venv/bin/python "$REPO/bench/ai/cp4/fixture.py" snapshot "$SNAP"
    echo "Template $TEMPLATE seeded on $(date -u +%F) (UTC); snapshot $SNAP."
    ;;
  copy)
    NAME=${2:?copy name}
    case "$NAME" in *[!a-z0-9]*) echo "copy name: lower-case letters and digits only" >&2; exit 1 ;; esac
    TARGET=bim_platform_cp4_${NAME}_e2e
    .venv/bin/python - "$TEMPLATE" "$TARGET" <<'PY'
import os, sys
import psycopg
from psycopg import sql
template, target = sys.argv[1:]
conn = psycopg.connect(dbname="postgres", user=os.environ["POSTGRES_USER"], password=os.environ["POSTGRES_PASSWORD"],
                       host=os.environ.get("POSTGRES_HOST", "127.0.0.1"), port=os.environ.get("POSTGRES_PORT", "5432"),
                       autocommit=True)
with conn:
    if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [target]).fetchone():
        sys.exit(f"{target} exists: every run gets a new copy")
    conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(target), sql.Identifier(template)))
print(f"{target} created from {template}")
PY
    ;;
  *) echo "usage: eval-db.sh template | copy <name>" >&2; exit 2 ;;
esac

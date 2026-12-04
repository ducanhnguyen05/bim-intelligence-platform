#!/usr/bin/env bash
# Backend for the CP3 real-model browser demo: Django on 127.0.0.1:8000 against its own demonstration database
# (DEMO_DB, default bim_platform_cp3demo_e2e, made by demo-db.sh), separate from the evaluation database
# (bim_platform_ai), because the demo confirms proposals and so changes data. The local Qwen3.5-9B server
# (deploy/ai/serve-qwen.sh) is the assistant's provider. Normal application limits (throttles, daily allowance)
# apply, unless DEMO_EVALUATION=1: then the per-user daily token allowance is switched off with the
# evaluation-only switch approved in CP1 (AI_EVALUATION_ENVIRONMENT), on this demonstration database only. The
# request throttles stay. AI_EVAL_TRACE adds each run's tool calls to the API response so the demo traces can be
# saved; synthetic data only, never for a real deployment.
set -euo pipefail
cd /home/user/persistent/bim-ai-v2/backend
set -a; . ./.env; set +a
unset STORAGE_ROOT HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy
DEMO_DB=${DEMO_DB:-bim_platform_cp3demo_e2e}
case "$DEMO_DB" in bim_platform_*_e2e) ;; *) echo "DEMO_DB must be a bim_platform_*_e2e database" >&2; exit 1 ;; esac
export POSTGRES_DB=$DEMO_DB STORAGE_ROOT=/home/user/persistent/llm/cp3/storage-demo
export AI_ENABLED=true AI_PROVIDER=local AI_LOCAL_API_KEY_FILE=$HOME/.config/bim-platform/local_llm_api_key
export AI_LOCAL_TEMPERATURE=${AI_LOCAL_TEMPERATURE:-0.7} AI_EVAL_TRACE=true
export DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost DJANGO_CSRF_TRUSTED_ORIGINS=http://127.0.0.1:4173,http://localhost:4173
export DJANGO_SERVER_LOG_LEVEL=WARNING
if [ "${DEMO_EVALUATION:-0}" = 1 ]; then export AI_EVALUATION_ENVIRONMENT=true AI_USER_DAILY_TOKENS=0; fi
exec .venv/bin/python manage.py runserver 127.0.0.1:8000 --noreload

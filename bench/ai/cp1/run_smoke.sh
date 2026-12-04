#!/usr/bin/env bash
# CP1 real local smoke: the 10 smoke questions on the synthetic Riverside Clinic (database bim_platform_ai),
# through manage.py ai_eval, against the local Qwen3.5-9B server on 127.0.0.1:8100. GPU sampled every second.
set -euo pipefail
OUT=/home/user/persistent/llm/cp1/results
RUN=${1:-run1}
cd /home/user/persistent/bim-ai-v2/backend
set -a; . ./.env; set +a
unset STORAGE_ROOT HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy
export POSTGRES_DB=bim_platform_ai STORAGE_ROOT=/home/user/persistent/llm/cp1/storage
export AI_ENABLED=true AI_PROVIDER=local AI_LOCAL_API_KEY_FILE=$HOME/.config/bim-platform/local_llm_api_key
export AI_EVALUATION_ENVIRONMENT=true AI_USER_DAILY_TOKENS=0  # evaluation DB only: repeated runs would exhaust the per-user daily allowance (seen in run7)
nvidia-smi --query-gpu=timestamp,memory.used,utilization.gpu --format=csv,noheader -l 1 > "$OUT/gpu_$RUN.csv" &
GPU=$!
trap 'kill $GPU 2>/dev/null || true' EXIT
.venv/bin/python manage.py ai_eval --set smoke --prepare --out "$OUT/smoke_$RUN.json" 2> "$OUT/smoke_$RUN.log"

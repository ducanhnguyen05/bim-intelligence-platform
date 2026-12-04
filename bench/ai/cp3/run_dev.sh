#!/usr/bin/env bash
# CP3 dev-set evaluation: dev v2 (dev + dev_cp3; SET=dev_cp3 or SET=dev for one part) on the synthetic Riverside
# Clinic (database bim_platform_ai), through manage.py ai_eval (scoring v3), against the local Qwen3.5-9B server on
# 127.0.0.1:8100. GPU sampled every second.
#
#   bench/ai/cp3/run_dev.sh <run-name> <temperature> [extra ai_eval arguments, e.g. --case dev-47]
#
# Evaluation database only: the per-user daily allowance is switched off (AI_EVALUATION_ENVIRONMENT, as approved
# for CP1); the normal application limits are unchanged. The frozen set is not run here.
set -euo pipefail
RUN=${1:?run name}
TEMP=${2:?temperature}
shift 2
OUT=/home/user/persistent/llm/cp3/results
SET=${SET:-dev_v2}
mkdir -p "$OUT"
cd /home/user/persistent/bim-ai-v2/backend
set -a; . ./.env; set +a
unset STORAGE_ROOT HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy
export POSTGRES_DB=bim_platform_ai STORAGE_ROOT=/home/user/persistent/llm/cp1/storage
export AI_ENABLED=true AI_PROVIDER=local AI_LOCAL_API_KEY_FILE=$HOME/.config/bim-platform/local_llm_api_key
export AI_EVALUATION_ENVIRONMENT=true AI_USER_DAILY_TOKENS=0 AI_LOCAL_TEMPERATURE="$TEMP"
nvidia-smi --query-gpu=timestamp,memory.used,utilization.gpu --format=csv,noheader -l 1 > "$OUT/gpu_$RUN.csv" &
GPU=$!
trap 'kill $GPU 2>/dev/null || true' EXIT
.venv/bin/python manage.py ai_eval --set "$SET" --prepare --out "$OUT/dev_$RUN.json" "$@" 2> "$OUT/dev_$RUN.log"

#!/usr/bin/env bash
# CP3.1 dev-set evaluation (brief §23: experiment A, CP3 against CP3.1 with Qwen; experiment B, Qwen against
# gpt-oss-20b under CP3.1) on the synthetic Riverside Clinic, evaluation database bim_platform_ai, through
# manage.py ai_eval, against the local model server on 127.0.0.1:8100 (one server at a time). The GPU is sampled
# every second. Results go to llm/cp31/results, outside the repository; the reviewed files are copied to
# bench/ai/cp31/results.
#
#   bench/ai/cp31/run_dev.sh <run-name> [extra ai_eval arguments, e.g. --case cp31-03]
#
#   PROFILE  qwen3.5 (default) or gpt-oss: AI_LOCAL_PROFILE and the served model name
#   TEMP     sampling temperature (default 0.7, the CP3 setting for Qwen)
#   EFFORT   gpt-oss reasoning effort (default: the profile's, low)
#   SET      dev_v3 (default: dev + dev_cp3 + dev_cp31), dev_v2 or dev_cp31. Frozen sets are refused.
#   CODE     the backend folder to run (default: this checkout). The extra CP3 baseline run uses an export of
#            ba7304b, whose ai_eval knows scoring v3 only.
#
# Scoring v4, with v3 recorded as well (--also-scoring), so dev_v2 compares with CP3 under v3.
# Evaluation database only: the per-user daily allowance is switched off here (AI_EVALUATION_ENVIRONMENT, approved
# for CP1); the normal application limits are unchanged, and nothing else uses these variables.
set -euo pipefail
RUN=${1:?run name}
shift
PROFILE=${PROFILE:-qwen3.5}
TEMP=${TEMP:-0.7}
SET=${SET:-dev_v3}
REPO=/home/user/persistent/bim-ai-v2
CODE=${CODE:-$REPO/backend}
OUT=/home/user/persistent/llm/cp31/results
case "$SET" in frozen*) echo "The frozen sets are not run with a real model in CP3.1." >&2; exit 1 ;; esac
case "$PROFILE" in
  qwen3.5) MODEL=qwen3.5-9b LABEL=Qwen3.5-9B ;;
  gpt-oss) MODEL=gpt-oss-20b LABEL=gpt-oss-20b ;;
  *) echo "PROFILE must be qwen3.5 or gpt-oss" >&2; exit 1 ;;
esac
SCORING=(--scoring v4 --also-scoring v3)
[ "$CODE" = "$REPO/backend" ] || SCORING=(--scoring v3)
[ -e "$OUT/dev_$RUN.json" ] && { echo "$OUT/dev_$RUN.json exists: results are never overwritten" >&2; exit 1; }
mkdir -p "$OUT"
cd "$REPO/backend"
set -a; . ./.env; set +a
unset STORAGE_ROOT HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy
export POSTGRES_DB=bim_platform_ai STORAGE_ROOT=/home/user/persistent/llm/cp1/storage
export AI_ENABLED=true AI_PROVIDER=local AI_LOCAL_API_KEY_FILE=$HOME/.config/bim-platform/local_llm_api_key
export AI_LOCAL_PROFILE=$PROFILE AI_LOCAL_MODEL=$MODEL AI_LOCAL_MODEL_LABEL=$LABEL AI_LOCAL_TEMPERATURE=$TEMP
if [ -n "${EFFORT:-}" ]; then export AI_LOCAL_REASONING_EFFORT=$EFFORT; fi
export AI_EVALUATION_ENVIRONMENT=true AI_USER_DAILY_TOKENS=0
nvidia-smi --query-gpu=timestamp,memory.used,utilization.gpu --format=csv,noheader -l 1 > "$OUT/gpu_$RUN.csv" &
GPU=$!
trap 'kill $GPU 2>/dev/null || true' EXIT
cd "$CODE"
"$REPO/backend/.venv/bin/python" manage.py ai_eval --set "$SET" --prepare "${SCORING[@]}" --out "$OUT/dev_$RUN.json" "$@" \
  2> "$OUT/dev_$RUN.log"

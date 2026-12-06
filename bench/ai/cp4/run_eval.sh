#!/usr/bin/env bash
# One CP4 evaluation run against the local model server on 127.0.0.1:8100 (one server at a time), on a fresh copy of
# the CP4 template database (bench/ai/cp4/eval-db.sh). Results go to llm/cp4/results, outside the repository; the
# reviewed files are copied to bench/ai/cp4/results.
#
#   PROFILE=qwen3.5|gpt-oss SET=frozen_v3|dev_v3 bash bench/ai/cp4/run_eval.sh <run>     (<run>: a-z and 0-9 only)
#
# frozen_v3: the four held-out runs (brief §6). dev_v3: the pre-freeze development regression (brief §3.5).
# Each run: refuses uncommitted application code; copies the template; checks the copy is identical to the template;
# records the state (fixture.py snapshot), the inventory (verify_inventory), GPU memory every second, the model
# server's resident memory and the cgroup's anonymous memory (every process in the VM's cgroup, page cache excluded)
# every 2 s, and the cgroup's memory before and after; runs manage.py ai_eval (scoring v4,
# v3 recorded too; no --prepare: the template holds the fixture); then checks that no business table changed and
# that the inventory is still consistent. A result is never overwritten, and a run is never repeated under its name.
#
# The model's settings are the profile's defaults (the operator's documented configuration): Qwen3.5 at
# temperature 0.7, thinking off, 35 s per call; gpt-oss at temperature 1.0, reasoning effort medium, 25 s per call.
# Evaluation only: the per-user daily allowance is switched off (AI_EVALUATION_ENVIRONMENT, approved in CP1); the
# normal application limits are unchanged and nothing else reads these variables.
set -euo pipefail
RUN=${1:?run name}
PROFILE=${PROFILE:?PROFILE}
SET=${SET:?SET}
case "$RUN" in *[!a-z0-9]*) echo "run name: lower-case letters and digits only" >&2; exit 1 ;; esac
case "$SET" in frozen_v3|dev_v3) ;; *) echo "SET must be frozen_v3 or dev_v3" >&2; exit 1 ;; esac
case "$PROFILE" in
  qwen3.5) MODEL=qwen3.5-9b LABEL=Qwen3.5-9B TEMP=0.7 ;;
  gpt-oss) MODEL=gpt-oss-20b LABEL=gpt-oss-20b TEMP=1.0 ;;
  *) echo "PROFILE must be qwen3.5 or gpt-oss" >&2; exit 1 ;;
esac
REPO=/home/user/persistent/bim-ai-v2
LLM=/home/user/persistent/llm
OUT=$LLM/cp4/results
DB=bim_platform_cp4_${RUN}_e2e
mkdir -p "$OUT"
[ -e "$OUT/$RUN.json" ] && { echo "$OUT/$RUN.json exists: results are never overwritten" >&2; exit 1; }
cd "$REPO"
[ -z "$(git status --porcelain -- backend apps deploy)" ] || { echo "uncommitted application changes" >&2; exit 1; }
HEAD=$(git rev-parse HEAD)
note() { echo "$(date -u +%FT%TZ) $RUN $*" | tee -a "$OUT/runs.txt"; }

bash bench/ai/cp4/eval-db.sh copy "$RUN"
cd "$REPO/backend"
set -a; . ./.env; set +a
unset STORAGE_ROOT HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy
export POSTGRES_DB=$DB STORAGE_ROOT=$LLM/cp4/storage
export AI_ENABLED=true AI_PROVIDER=local AI_LOCAL_API_KEY_FILE=$HOME/.config/bim-platform/local_llm_api_key
export AI_LOCAL_PROFILE=$PROFILE AI_LOCAL_MODEL=$MODEL AI_LOCAL_MODEL_LABEL=$LABEL AI_LOCAL_TEMPERATURE=$TEMP
unset AI_LOCAL_REASONING_EFFORT AI_PROVIDER_TIMEOUT_SECONDS
export AI_EVALUATION_ENVIRONMENT=true AI_USER_DAILY_TOKENS=0
PY=.venv/bin/python
FIX=$REPO/bench/ai/cp4/fixture.py

note "start set=$SET profile=$PROFILE head=$HEAD db=$DB"
$PY "$FIX" snapshot "$OUT/$RUN.before.json"
$PY "$FIX" identical "$OUT/template.snapshot.json" "$OUT/$RUN.before.json" | tee "$OUT/$RUN.fixture.txt"
$PY manage.py verify_inventory | tee "$OUT/$RUN.inventory-before.txt"
cat /sys/fs/cgroup/memory.current > "$OUT/$RUN.cgroup-memory-before.txt"

nvidia-smi --query-gpu=timestamp,memory.used,utilization.gpu --format=csv,noheader -l 1 > "$OUT/gpu_$RUN.csv" &
GPU=$!
( while true; do
    main=$(cat "$LLM/serve.pid" 2>/dev/null || echo 0)
    pids=$( { pgrep -f "vllm serve" || true; pgrep -f "VLLM::EngineCore" || true; pgrep -P "$main" || true; } | sort -u)
    total=0
    for p in $pids; do r=$(ps -o rss= -p "$p" 2>/dev/null || echo 0); total=$((total + ${r:-0})); done
    anon=$(awk '$1 == "anon" {print int($2 / 1048576)}' /sys/fs/cgroup/memory.stat)
    echo "$(date -u +%T),$((total / 1024)),$anon"
    sleep 2
  done ) > "$OUT/rss_$RUN.csv" &
RSS=$!
trap 'kill $GPU $RSS 2>/dev/null || true' EXIT

set +e
$PY manage.py ai_eval --set "$SET" --scoring v4 --also-scoring v3 --out "$OUT/$RUN.json" 2> "$OUT/$RUN.log"
STATUS=$?
set -e
kill $GPU $RSS 2>/dev/null || true
cat /sys/fs/cgroup/memory.current /sys/fs/cgroup/memory.peak > "$OUT/$RUN.cgroup-memory-after.txt"
note "ai_eval exit $STATUS"

set +e
$PY "$FIX" snapshot "$OUT/$RUN.after.json"
$PY "$FIX" compare "$OUT/$RUN.before.json" "$OUT/$RUN.after.json" | tee "$OUT/$RUN.state.txt"
STATE=${PIPESTATUS[0]}
$PY manage.py verify_inventory 2>&1 | tee "$OUT/$RUN.inventory-after.txt"
INVENTORY=${PIPESTATUS[0]}
note "end state=$STATE inventory=$INVENTORY"
[ "$STATUS" = 0 ] && [ "$STATE" = 0 ] && [ "$INVENTORY" = 0 ]

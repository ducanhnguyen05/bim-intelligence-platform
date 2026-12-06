#!/usr/bin/env bash
# Stop the running model server (if any), check that the GPU is idle, start the requested one with its deploy
# script, time the start and check every socket of its process tree (bench/ai/cp4/netcheck.py). One model server at a
# time; only the server in llm/serve.pid is ever stopped. Steps go to llm/cp4/serving/steps.txt.
#
#   bash bench/ai/cp4/switch-server.sh qwen|gpt-oss|stop <label>
set -euo pipefail
WHAT=${1:?qwen, gpt-oss or stop}
LABEL=${2:?label, e.g. frozen}
REPO=/home/user/persistent/bim-ai-v2
LLM=/home/user/persistent/llm
E=$LLM/cp4/serving
mkdir -p "$E"
log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$E/steps.txt"; }
if [ -s "$LLM/serve.pid" ] && kill -0 "$(cat "$LLM/serve.pid")" 2>/dev/null; then
  log "stop server pid $(cat "$LLM/serve.pid")"
  kill "$(cat "$LLM/serve.pid")"
  for _ in $(seq 1 60); do kill -0 "$(cat "$LLM/serve.pid")" 2>/dev/null || break; sleep 2; done
  sleep 5
fi
nvidia-smi --query-gpu=memory.used,utilization.gpu --format=csv,noheader | sed 's/^/GPU: /' | tee -a "$E/steps.txt"
[ "$(nvidia-smi --query-compute-apps=pid --format=csv,noheader | wc -l)" = 0 ] || { log "GPU not idle: stop"; exit 1; }
[ "$WHAT" = stop ] && { log "stopped ($LABEL)"; exit 0; }
case "$WHAT" in
  qwen) SCRIPT=serve-qwen.sh LOG=$LLM/logs/serve-qwen.log ;;
  gpt-oss) SCRIPT=serve-gpt-oss.sh LOG=$LLM/logs/serve-gpt-oss.log ;;
  *) echo "qwen, gpt-oss or stop" >&2; exit 2 ;;
esac
[ -e "$LOG" ] && mv "$LOG" "$E/$(basename "$LOG" .log)-before-$LABEL.log"  # kept; no stale ready line
df -h /home/user/persistent | awk 'NR==2{print "disk free: "$4}' | tee -a "$E/steps.txt"
awk '{printf "cgroup memory: %.1f GiB\n", $1/1073741824}' /sys/fs/cgroup/memory.current | tee -a "$E/steps.txt"
log "GPU idle; start $WHAT ($LABEL)"
t0=$(date +%s)
bash "$REPO/deploy/ai/$SCRIPT"
until grep -qE "Application startup complete|EngineCore failed|out of memory" "$LOG"; do
  kill -0 "$(cat "$LLM/serve.pid")" 2>/dev/null || { log "server exited"; tail -30 "$LOG"; exit 1; }
  sleep 2
done
RESULT=$(grep -oE "Application startup complete|EngineCore failed|out of memory" "$LOG" | head -1)
log "$WHAT start ended in $(( $(date +%s) - t0 )) s: $RESULT"
grep -E "attention backend|AttentionBackendEnum|Mxfp4 MoE backend|Loading weights took|Model loading took|init engine" "$LOG" \
  | sed -E 's/^.*\] //' | sort -u | tee -a "$E/steps.txt"
nvidia-smi --query-gpu=memory.used --format=csv,noheader | sed 's/^/after load: /' | tee -a "$E/steps.txt"
"$LLM/venv/bin/python" -I "$REPO/bench/ai/cp4/netcheck.py" | tee "$E/netcheck-$WHAT-$LABEL.txt"
[ "$RESULT" = "Application startup complete" ]

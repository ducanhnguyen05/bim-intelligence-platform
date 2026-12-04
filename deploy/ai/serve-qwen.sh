#!/usr/bin/env bash
# Start the local assistant model (Qwen3.5-9B on vLLM 0.34.0) on loopback, as verified in CP0
# (docs/ai/cp0-local-inference.md). Not part of Docker Compose; the platform works without it.
#
#   LLM_ROOT     folder with venv/, hf-cache/, cache/, logs/   (default /home/user/persistent/llm)
#   LLM_KEY_FILE local endpoint key, mode 600                  (default ~/.config/bim-platform/local_llm_api_key)
#   MAX_LEN      context length                                (default 16384)
#
# Stop: kill "$(cat "$LLM_ROOT/serve.pid")"
set -euo pipefail
LLM_ROOT=${LLM_ROOT:-/home/user/persistent/llm}
LLM_KEY_FILE=${LLM_KEY_FILE:-$HOME/.config/bim-platform/local_llm_api_key}
MAX_LEN=${MAX_LEN:-16384}
REVISION=c202236235762e1c871ad0ccb60c8ee5ba337b9a

if [ -s "$LLM_ROOT/serve.pid" ] && kill -0 "$(cat "$LLM_ROOT/serve.pid")" 2>/dev/null; then
  echo "A model server is already running (pid $(cat "$LLM_ROOT/serve.pid"))." >&2; exit 1
fi
[ "$(stat -c %a "$LLM_KEY_FILE")" = 600 ] || { echo "$LLM_KEY_FILE must exist with mode 600" >&2; exit 1; }

# Caches on the persistent disk; no telemetry; Hugging Face Hub offline (weights already downloaded).
export HF_HOME=$LLM_ROOT/hf-cache HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
       XDG_CACHE_HOME=$LLM_ROOT/cache VLLM_CACHE_ROOT=$LLM_ROOT/cache/vllm TRITON_CACHE_DIR=$LLM_ROOT/cache/triton \
       CUDA_CACHE_PATH=$LLM_ROOT/cache/nv TMPDIR=$LLM_ROOT/tmp \
       VLLM_NO_USAGE_STATS=1 VLLM_DO_NOT_TRACK=1 DO_NOT_TRACK=1 \
       NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost
# Internal sockets on loopback too. CP1 found six listeners of the engine process (NCCL bootstrap/proxy) on the
# container's network address: NCCL and Gloo pick an interface on their own unless told.
export VLLM_HOST_IP=127.0.0.1 VLLM_LOOPBACK_IP=127.0.0.1 NCCL_SOCKET_IFNAME=lo GLOO_SOCKET_IFNAME=lo
mkdir -p "$LLM_ROOT/logs" "$LLM_ROOT/tmp" "$LLM_ROOT/cache"
# The key is passed in the environment, not on the command line (argv is visible to every local user).
VLLM_API_KEY="$(cat "$LLM_KEY_FILE")" nohup "$LLM_ROOT/venv/bin/vllm" serve Qwen/Qwen3.5-9B --revision "$REVISION" \
  --served-model-name qwen3.5-9b --host 127.0.0.1 --port 8100 \
  --max-model-len "$MAX_LEN" --max-num-seqs 4 --gpu-memory-utilization 0.85 \
  --language-model-only \
  --enable-auto-tool-choice --tool-call-parser qwen3_coder --reasoning-parser qwen3 \
  --disable-log-requests --disable-uvicorn-access-log \
  > "$LLM_ROOT/logs/serve-qwen.log" 2>&1 &
echo $! > "$LLM_ROOT/serve.pid"
echo "Started (pid $(cat "$LLM_ROOT/serve.pid")). Ready in about 6 minutes: grep 'Application startup complete' $LLM_ROOT/logs/serve-qwen.log"

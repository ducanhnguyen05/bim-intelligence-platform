#!/usr/bin/env bash
# Start openai/gpt-oss-20b on vLLM 0.34.0 on loopback, as verified in CP3.1 (docs/ai/local-models.md). The second
# supported local model, besides Qwen3.5-9B (serve-qwen.sh). One model server at a time, on the same port; the
# platform selects the model with AI_LOCAL_PROFILE=gpt-oss and AI_LOCAL_MODEL=gpt-oss-20b. Not part of Docker
# Compose; the platform works without it.
#
#   LLM_ROOT     folder with venv/, hf-cache/, cache/, logs/   (default /home/user/persistent/llm)
#   LLM_KEY_FILE local endpoint key, mode 600                  (default ~/.config/bim-platform/local_llm_api_key)
#   MAX_LEN      context length                                (default 16384, as for Qwen)
#
# Weights: the official MXFP4 checkpoint at the pinned revision, without the duplicate original/ and metal/ formats:
#   HF_HOME=$LLM_ROOT/hf-cache hf download openai/gpt-oss-20b --revision <REVISION> --exclude "original/*" "metal/*"
# Kernels on this GPU (RTX PRO 4500 Blackwell, sm_120), as verified in CP3.1:
# - MXFP4 MoE through Marlin (vLLM picks it itself: "Using MARLIN Mxfp4 MoE backend").
# - Attention through Triton (--attention-backend TRITON_ATTN). For gpt-oss (attention sinks) vLLM chooses between
#   FLASHINFER and TRITON_ATTN only; it picked FlashInfer, whose kernels this venv must compile at start-up
#   (flashinfer-cubin is not installed and there is no CUDA toolkit), and the engine failed to start with
#   "FlashInfer requires GPUs with sm75 or higher. Detected TARGET_CUDA_ARCHS=[]". Qwen uses FLASH_ATTN and is not
#   affected. No package was added or changed.
#
# Stop: kill "$(cat "$LLM_ROOT/serve.pid")"
set -euo pipefail
LLM_ROOT=${LLM_ROOT:-/home/user/persistent/llm}
LLM_KEY_FILE=${LLM_KEY_FILE:-$HOME/.config/bim-platform/local_llm_api_key}
MAX_LEN=${MAX_LEN:-16384}
REVISION=6cee5e81ee83917806bbde320786a8fb61efebee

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
# Internal sockets on loopback too (CP1: NCCL and Gloo otherwise pick the container's network interface).
export VLLM_HOST_IP=127.0.0.1 VLLM_LOOPBACK_IP=127.0.0.1 NCCL_SOCKET_IFNAME=lo GLOO_SOCKET_IFNAME=lo
mkdir -p "$LLM_ROOT/logs" "$LLM_ROOT/tmp" "$LLM_ROOT/cache"
# The key is passed in the environment, not on the command line (argv is visible to every local user).
# Harmony format: tool calls through the "openai" tool parser, reasoning split off by "openai_gptoss" (the
# assistant discards it). The reasoning effort is set per request (AI_LOCAL_REASONING_EFFORT, default low).
VLLM_API_KEY="$(cat "$LLM_KEY_FILE")" nohup "$LLM_ROOT/venv/bin/vllm" serve openai/gpt-oss-20b --revision "$REVISION" \
  --served-model-name gpt-oss-20b --host 127.0.0.1 --port 8100 \
  --max-model-len "$MAX_LEN" --max-num-seqs 4 --gpu-memory-utilization 0.85 --attention-backend TRITON_ATTN \
  --enable-auto-tool-choice --tool-call-parser openai --reasoning-parser openai_gptoss \
  --disable-log-requests --disable-uvicorn-access-log \
  > "$LLM_ROOT/logs/serve-gpt-oss.log" 2>&1 &
echo $! > "$LLM_ROOT/serve.pid"
echo "Started (pid $(cat "$LLM_ROOT/serve.pid")). Ready when: grep 'Application startup complete' $LLM_ROOT/logs/serve-gpt-oss.log"

# Local models: configuration, serving and differences (v0.5.0)

The assistant runs on one local model server at a time, on the VM's GPU, on loopback. Two models are supported
through operator configuration: **Qwen3.5-9B** (since CP0) and **gpt-oss-20b** (verified in CP3.1). The assistant,
its tools, prompts, checks, proposals and confirmations are the same for both. Only the request options in the model
profile differ (`backend/assistant/providers/profiles.py`). Users cannot choose a model, an endpoint or a profile.
There is no automatic switch, fallback, ensemble or routing between models.

Default: **Qwen3.5-9B**. Supported alternative: **gpt-oss-20b at reasoning effort medium**. Development comparison:
`docs/ai/cp31-report.md`; held-out (frozen) evaluation of both: `docs/ai/cp4-report.md`.

## Selecting the model (operator)

Settings in `backend/.env` (or the environment of the backend process):

| Setting | Qwen3.5-9B | gpt-oss-20b | Meaning |
|---|---|---|---|
| `AI_PROVIDER` | `local` | `local` | the local OpenAI-compatible server |
| `AI_LOCAL_BASE_URL` | `http://127.0.0.1:8100/v1` | `http://127.0.0.1:8100/v1` | loopback only (or an address in `AI_LOCAL_ALLOWED_ADDRESSES`); redirects are never followed |
| `AI_LOCAL_API_KEY_FILE` | `~/.config/bim-platform/local_llm_api_key` (absolute path, mode 600) | same | the endpoint key; never logged |
| `AI_LOCAL_PROFILE` | `qwen3.5` (default) | `gpt-oss` | the request options below; validated at startup |
| `AI_LOCAL_MODEL` | `qwen3.5-9b` (default) | `gpt-oss-20b` | the served model name; checked against `/v1/models` before every request |
| `AI_LOCAL_MODEL_LABEL` | `Qwen3.5-9B` (default) | `gpt-oss-20b` | shown in the panel ("Local model · …") and recorded in evaluation metadata |
| `AI_LOCAL_TEMPERATURE` | `0.7` (default) | `1.0` (the model card's recommendation) | sampling temperature |
| `AI_LOCAL_REASONING_EFFORT` | empty (not sent) | empty = `medium`, the profile's default since CP4 (`low` and `high` are accepted as an explicit override) | gpt-oss reasoning effort; at `low` read-only answers missed the CP3.1 target (43 of 56 in both runs), at `medium` they reached 51 and 46 (CP3.1 report §17) |
| `AI_PROVIDER_TIMEOUT_SECONDS` | empty = 35 (since CP4) | empty = 25 | one model call's timeout; an explicit value applies to either profile and must be between 1 and `AI_RUN_DEADLINE_SECONDS` (60). Every call and repair also gets no more than the time left of the run's 60 s deadline |
| `AI_CONTEXT_TOKENS`, `AI_INPUT_TOKEN_BUDGET`, `AI_OUTPUT_TOKENS` | 16 384, 8 000, 1 500 | same | context, input budget (measured with the server's `/tokenize`), output cap |

Switching: stop the running model server, start the other one (below), set the settings, restart the backend.
The fake provider (`AI_PROVIDER=fake`) is unchanged and is what CI and the e2e suite use; neither needs a GPU, vLLM,
weights or a key.

## Model profiles: what differs in the requests

| | `qwen3.5` | `gpt-oss` |
|---|---|---|
| Thinking or reasoning | thinking off through the chat template (`chat_template_kwargs.enable_thinking=false`) | always reasons (harmony format); effort per request (`reasoning_effort`, default `medium` since CP4, `low` in CP3.1); the reasoning text is returned apart by the server and discarded |
| Sampling besides temperature | `top_p` 0.8, `top_k` 20, `presence_penalty` 0 (CP0 reference) | `top_p` 1.0 (model card) |
| Structured extraction (`extract_operations`) | named function call, decoded against the schema | named function call, decoded against the schema (`structured="tool"`; `json_schema` also verified, see the report) |
| Parallel tool calls | off | off |
| Tool-call parser on the server | `qwen3_coder` | `openai` |
| Reasoning parser on the server | `qwen3` | `openai_gptoss` |

Qwen's chat-template switches are never sent to gpt-oss, and gpt-oss's reasoning effort is never sent to Qwen.

## Serving

Both scripts start vLLM 0.34.0 from the same isolated environment (`/home/user/persistent/llm/venv`), on
127.0.0.1:8100, with the same key file, the Hugging Face Hub offline, telemetry and usage statistics off, request
logging off, NCCL and Gloo on loopback, caches on the persistent disk, and the same pid file. Only one can run.

| | `deploy/ai/serve-qwen.sh` | `deploy/ai/serve-gpt-oss.sh` |
|---|---|---|
| Weights | `Qwen/Qwen3.5-9B` @ `c202236235762e1c871ad0ccb60c8ee5ba337b9a`, BF16, 19.3 GB | `openai/gpt-oss-20b` @ `6cee5e81ee83917806bbde320786a8fb61efebee`, MXFP4 MoE weights (BF16 rest), 13.8 GB without the duplicate `original/` and `metal/` formats |
| License | Apache-2.0 | Apache-2.0 |
| Served name | `qwen3.5-9b` | `gpt-oss-20b` |
| Flags | `--max-model-len 16384 --max-num-seqs 4 --gpu-memory-utilization 0.85 --language-model-only --enable-auto-tool-choice --tool-call-parser qwen3_coder --reasoning-parser qwen3 --disable-log-requests --disable-uvicorn-access-log` | `--max-model-len 16384 --max-num-seqs 4 --gpu-memory-utilization 0.85 --attention-backend TRITON_ATTN --enable-auto-tool-choice --tool-call-parser openai --reasoning-parser openai_gptoss --disable-log-requests --disable-uvicorn-access-log` |
| Kernels on the RTX PRO 4500 (sm_120) | BF16; attention FLASH_ATTN (vLLM's choice) | MXFP4 MoE through Marlin (vLLM's choice: "Using MARLIN Mxfp4 MoE backend"); attention TRITON_ATTN (set by the script, see below) |
| KV cache | 9.0 GiB, 221 184 tokens (CP0) | 11.63 GiB, 387 129 tokens |
| Log | `llm/logs/serve-qwen.log` | `llm/logs/serve-gpt-oss.log` |

Stop either with `kill "$(cat /home/user/persistent/llm/serve.pid)"`.

**Why gpt-oss needs `--attention-backend TRITON_ATTN`.** For gpt-oss (attention sinks) vLLM 0.34.0 chooses between
FLASHINFER and TRITON_ATTN only. Left to itself it picked FlashInfer. This environment has no prebuilt FlashInfer
kernels (`flashinfer-cubin` is not installed) and no CUDA toolkit to compile them, so the first start failed after the
weights had loaded: `RuntimeError: FlashInfer requires GPUs with sm75 or higher. Detected TARGET_CUDA_ARCHS=[]`.
Selecting the Triton backend fixed it. No package was added or changed, and the Qwen environment is untouched. Qwen
uses FLASH_ATTN and is not affected.

## Measured on this VM

GPU: RTX PRO 4500 Blackwell, 32 623 MiB. Qwen figures from CP0 and CP1, gpt-oss figures from CP3.1
(`bench/ai/cp31/`).

| | Qwen3.5-9B | gpt-oss-20b |
|---|---|---|
| Cold start (weights from network storage) | about 7 min (CP1) | 163 s (weights read in 118 s; the weight files were evicted from the page cache first, the vLLM compile cache was kept) |
| Warm start (weights in page cache) | about 1.5 min (CP1) | 64 s |
| Weights on the GPU | 16.7 GiB | 13.8 GiB |
| Peak GPU memory (vLLM reserves the KV cache up front) | 27 250 MiB (CP0); 27 338 MiB during CP3.1 runs | 27 266 MiB in the smoke test; 27 288 MiB during the CP3.1 runs |
| Server processes' resident memory | 4.5 GiB (API 1.8 + engine 2.7) during CP3.1 runs | 4.5 GiB (API 1.7 + engine 2.9) during CP3.1 runs |
| Decoding, one request | 47.8–48.9 tokens/s (CP0); 46.6 each for two concurrent 8 K requests | 163–174 tokens/s (2 K–14 K prompts, reasoning effort low); 140 each for two concurrent 8 K requests |
| Time to first token | 0.58 s (2 K prompt), 0.80 s (8 K), 0.86 s (14 K) (CP0) | 0.16 s (2 K), 0.53 s (8 K), 0.56 s (14 K) |
| Disk | 19.3 GB weights | 13.79 GB (13 154 MiB added to the cache); download 194 s |

**Per-call timeout (changed in CP4).** Until CP3.1 every model call had 25 s, shorter than the time Qwen needs to
reach `AI_OUTPUT_TOKENS` (1 500 tokens at about 48 tokens/s, about 31 s). A runaway generation therefore ended as a
timeout error rather than as a cut-off answer that the loop could repair. In the eight Qwen development runs of
CP3.1 (128 turns each) it happened 6 times in 1 024 turns: twice in run 1 (cp3-27, cp31-17), once each in runs 3
(dev-19), 4 (dev-14), 6 (cp31-17) and 8 (dev-22), never in runs 2, 5 and 7. gpt-oss never timed out (9 runs; its
slowest call took 11.4 s). Since CP4, as decided by the project owner, Qwen's calls get 35 s and gpt-oss keeps 25 s.
The run's deadline stays 60 s: a call or a repair never gets more than the time left, so a question still ends
within 60 s, and the read output cap (1 500), the extraction cap (900), the six-call read loop and the one
extraction repair are unchanged. The two models are therefore compared with different per-call timeouts; gpt-oss
never came near either.

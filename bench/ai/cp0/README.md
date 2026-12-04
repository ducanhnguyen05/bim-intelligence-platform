# CP0 local inference feasibility scripts

Synthetic-data checks against a local vLLM server on `127.0.0.1:8100`. See [docs/ai/cp0-local-inference.md](../../../docs/ai/cp0-local-inference.md).

| File | Purpose |
|---|---|
| `cp0_check.py` | Generation, structured JSON, single and multi-step tool calling, injection and empty-result cases, context and latency. Uses the standard library only, ignores proxies, refuses redirects and requires the host to resolve to loopback. Reads the endpoint key from `~/.config/bim-platform/local_llm_api_key` and never prints it. |
| `cp0_extra.py` | Zero-parameter tools in `required` mode, and long raw tool results run to completion. |
| `netcheck.py` | Lists a process's TCP/UDP sockets from `/proc`, flagging non-loopback peers and listeners. |
| `aggregate.py` | Summarises several result files. |
| `results-qwen3.5-9b.json` | The sanitized summary of the CP0 runs. The full per-case transcripts, which are synthetic only, stay with the experiment outside the repository. |

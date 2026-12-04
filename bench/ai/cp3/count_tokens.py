"""Count prompt tokens with Qwen3.5-9B's own tokenizer and chat template (offline, no GPU, no server).
    $LLM/venv/bin/python count_tokens.py prompts.json
"""

import json
import os
import sys

os.environ.setdefault("HF_HUB_OFFLINE", "1")
from transformers import AutoTokenizer  # noqa: E402

tok = AutoTokenizer.from_pretrained("Qwen/Qwen3.5-9B", revision="c202236235762e1c871ad0ccb60c8ee5ba337b9a")
data = json.load(open(sys.argv[1]))


def count(messages, tools=None) -> int:
    text = tok.apply_chat_template(messages, tools=tools, add_generation_prompt=True, tokenize=False,
                                   enable_thinking=False)
    return len(tok(text, add_special_tokens=False)["input_ids"])


for role, d in data.items():
    total, bare = count(d["messages"], d["tools"]), count(d["messages"])
    print(f"{role:10s} total={total:5d}  without_tools={bare:5d}  tools={total - bare:5d}  n_tools={len(d['tools'])}")

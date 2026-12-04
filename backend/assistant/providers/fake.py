"""Deterministic test providers. Neither is AI, and both say so in their label.

- ScriptedProvider: unit tests give it an explicit script (including malicious outputs: invented tools, forged
  arguments and handles, plain text, truncation) and inspect what it was sent.
- DemoProvider (AI_PROVIDER=fake): keyword rules for end-to-end tests, the Compose smoke test and CI. It still goes
  through the real tools, authorization and answer validation; it only replaces the model's choices.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from .base import Info, Provider, ProviderError, ToolCall, Turn, Usage

FAKE_LABEL = "Scripted test provider (not AI)"


def estimate_tokens(messages, tools) -> int:
    """A conservative stand-in for a tokenizer (about 3 bytes per token); used by the fake providers only."""
    size = len(json.dumps(messages, ensure_ascii=False).encode()) + len(json.dumps(tools).encode())
    return size // 3 + 1


def call(name: str, args: dict | str, call_id: str | None = None) -> ToolCall:
    text = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    return ToolCall(call_id or f"call_{name}_{abs(hash(text)) % 10**8}", name, text)


def turn(*calls: ToolCall, text: str = "", finish: str | None = None) -> Turn:
    return Turn(list(calls), text, finish or ("tool_calls" if calls else "stop"), Usage(100, 20))


class ScriptedProvider(Provider):
    """Plays a script; each step is a Turn, a ProviderError to raise, or a callable(messages, tools, tool_choice)."""

    def __init__(self, steps: list, model: str = "scripted"):
        self.info = Info("fake", model, FAKE_LABEL, False)
        self.steps = list(steps)
        self.requests: list[dict] = []

    def generate(self, messages, tools, tool_choice, max_tokens, timeout) -> Turn:
        self.requests.append({"messages": json.loads(json.dumps(messages)), "tools": tools, "tool_choice": tool_choice})
        if not self.steps:
            raise ProviderError("malformed", "script exhausted")
        step = self.steps.pop(0)
        if isinstance(step, ProviderError):
            raise step
        if isinstance(step, Callable):
            return step(messages, tools, tool_choice)
        return step

    def count_tokens(self, messages, tools) -> tuple[int, str]:
        return estimate_tokens(messages, tools), "estimate"

    def available(self) -> bool:
        return True


# --- the demo provider ---------------------------------------------------------------------------------------

RULES = [  # (pattern, tool, arguments); the first match decides. "$selected": the selected element's handle.
    (r"selected|this element|valit|tämä elementti", "get_element", {"element": "$selected"}),
    (r"deliver|toimitu|saapuv", "get_incoming_deliveries", {}),
    (r"shortage|missing material|puuttu|materiaalipuut", "get_material_risks", {"missing_only": True}),
    (r"overdue|late|myöhäs", "search_tasks", {"overdue": True}),
    (r"blocked|estet|jumissa", "search_tasks", {"status": ["blocked"]}),
    (r"\bwindows?\b|ikkun", "search_elements", {"ifc_class": "IFCWINDOW"}),
    (r"\bdoors?\b|\bov(i|et|ia|en)\b", "search_elements", {"ifc_class": "IFCDOOR"}),
    (r"\blights?\b|valais", "search_elements", {"ifc_class": "IFCLIGHTFIXTURE"}),
    (r"\bwalls?\b|seinä", "search_elements", {"ifc_class": "IFCWALL"}),
    (r"my tasks|tehtäväni|omat tehtävät", "search_tasks", {}),
]
SHOW = re.compile(r"highlight|show|korosta|näytä", re.IGNORECASE)
ACTIONS = [(re.compile(r"isolate|eristä", re.IGNORECASE), "isolate"), (re.compile(r"focus|kohdista", re.IGNORECASE),
           "focus"), (SHOW, "highlight")]  # fmt: skip


def _selected(messages) -> str | None:
    system = messages[0].get("content", "") if messages else ""
    m = re.search(r'"selected_element": \{"element": "(E\d+)"', system)
    return m.group(1) if m else None


def _last_user(messages) -> str:
    return next((m.get("content") or "" for m in reversed(messages) if m.get("role") == "user"), "")


def _results_since_question(messages) -> list[dict]:
    last_user = max(i for i, m in enumerate(messages) if m.get("role") == "user")
    out = []
    for m in messages[last_user + 1 :]:
        if m.get("role") == "tool":
            try:
                out.append(json.loads(m["content"]))
            except (ValueError, KeyError):
                continue
    return out


def _language(messages) -> str:
    system = messages[0].get("content", "") if messages else ""
    m = re.search(r'"answer_language":\s*"(en|fi)"', system)
    return m.group(1) if m else "en"


class DemoProvider(Provider):
    def __init__(self):
        self.info = Info("fake", "scripted-demo", FAKE_LABEL, False)

    def generate(self, messages, tools, tool_choice, max_tokens, timeout) -> Turn:
        names = {t["function"]["name"] for t in tools}
        question = _last_user(messages)
        results = _results_since_question(messages)
        lang = _language(messages)
        forced = isinstance(tool_choice, dict)
        if not results and not forced:
            for pattern, tool, args in RULES:
                if re.search(pattern, question, re.IGNORECASE):
                    if args.get("element") == "$selected":
                        selected = _selected(messages)
                        if selected is None:
                            continue
                        args = {"element": selected}
                    if tool in names:
                        return turn(call(tool, args))
                    return turn(call("final_answer", self._answer(lang, [], [], "not_permitted", None)))
            return turn(call("get_project_summary", {}))
        items = [i for r in results for i in (r.get("items") or [])]
        items += [r for r in results if r.get("element") and not r.get("items")]  # single records (get_element)
        refs = list(dict.fromkeys(i.get("task") or i.get("element") or i.get("delivery_line") for i in items
                                  if i.get("task") or i.get("element") or i.get("delivery_line")))  # fmt: skip
        status = "answered" if items or any(r.get("result") == "ok" for r in results) else "no_data"
        action = next((a for pattern, a in ACTIONS if pattern.search(question)), None)
        return turn(call("final_answer", self._answer(lang, refs[:20], items[:20], status, action)))

    @staticmethod
    def _answer(lang, refs, items, status, action) -> dict:
        prefix = "Testivastaus (ei tekoälyä)" if lang == "fi" else "Scripted test answer (not AI)"
        if status == "not_permitted":
            text = f"{prefix}: " + (
                "roolisi ei salli tätä tietoa." if lang == "fi" else "your role does not include this."
            )
        elif refs:
            text = f"{prefix}: " + ", ".join(f"[{r}]" for r in refs)
        else:
            text = f"{prefix}: " + ("ei tuloksia." if lang == "fi" else "no matching data.")
        targets = [r for r in refs if r[0] in "TE"]
        return {
            "language": lang,
            "status": status,
            "answer": text,
            "evidence": refs,
            "viewer_action": {"type": action, "targets": targets}
            if action and targets
            else {"type": "none", "targets": []},
            "uncertainty": "none",
            "unavailable": [],
        }

    def count_tokens(self, messages, tools) -> tuple[int, str]:
        return estimate_tokens(messages, tools), "estimate"

    def available(self) -> bool:
        return True

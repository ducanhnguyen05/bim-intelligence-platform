"""Deterministic test providers. Neither is AI, and both say so in their label.

- ScriptedProvider: unit tests give it an explicit script (including malicious outputs: invented tools, forged
  arguments and handles, plain text, truncation) and inspect what it was sent.
- DemoProvider (AI_PROVIDER=fake): keyword rules for end-to-end tests, the Compose smoke test and CI. It still goes
  through the real tools, authorization and answer validation; it only replaces the model's choices. For change
  requests it plays the structured extraction (CP3.1) from fixed patterns; the server checks it like any model's.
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


# Operations (CP3.1): the demo's structured extraction (extract_operations), from fixed patterns of the user's message.
# Titles, task titles and comments in double quotes. The server then verifies, resolves and prepares as for any model.
QUOTED = r'"([^"]{1,200})"'
CREATE = re.compile(r"\b(?:create|add|luo|lisää)\b.*?\b(?:task|tehtävä)\w*\s+" + QUOTED, re.IGNORECASE)
CREATE_BARE = re.compile(r"\b(?:create|add|luo|lisää)\b.*?\b(?:task|tehtävä)", re.IGNORECASE)
ANOTHER = re.compile(r"\b(another|additional|anyway|toinen|lisätehtävä)\b", re.IGNORECASE)
PRIORITY = re.compile(r'\bpriority of\s+((?:"[^"]+"(?:\s*(?:,|and)\s*)?){1,6})\s+to\s+(high|normal|low)\b',
                      re.IGNORECASE)  # fmt: skip
STATUS = re.compile(r'\bmark\s+' + QUOTED + r'\s+as\s+(in progress|completed|done|blocked|not started)'
                    r'(?:\W+because\s+(.+))?', re.IGNORECASE)  # fmt: skip
RESERVE = re.compile(r'\b(?:reserve|varaa)\s+([0-9]+(?:[.,][0-9]+)?)\s+(?:of\s+|kpl\s+)?([A-Za-z0-9][A-Za-z0-9.\-]*)\s+'
                     r'(?:for|tehtävälle)\s+' + QUOTED, re.IGNORECASE)  # fmt: skip
YES = re.compile(r"^\s*(yes|kyllä|joo)\b", re.IGNORECASE)
STATUS_WORDS = {"in progress": "in_progress", "completed": "completed", "done": "completed", "blocked": "blocked",
                "not started": "not_started"}  # fmt: skip
DEMO_TITLE = {"en": "Inspect the element", "fi": "Tarkasta elementti"}


def _op(kind: str, target: str, fields: list[dict], suggestions: list[dict] | None = None, draft=None) -> dict:
    return {"kind": kind, "draft": draft, "target": target, "fields": fields, "suggestions": suggestions or [],
            "not_supported": ""}  # fmt: skip


def _field(name: str, words: str, value: str | None = None) -> dict:
    return {"field": name, "words": words, "value": value}


def demo_extraction(question: str, server: dict) -> dict:
    """What the demo provider extracts from a message (see the patterns above); anything else is a question."""
    drafts = server.get("open_drafts") or []
    lang = "fi" if re.search(r"[äö]|\b(luo|lisää|varaa|merkitse)\b", question, re.IGNORECASE) else "en"
    ops = []
    if m := CREATE.search(question):
        fields = [_field("title", m.group(1))]
        if a := ANOTHER.search(question):
            fields.append(_field("additional_task", a.group(0), "yes"))
        ops.append(_op("create_task", "selected", fields))
    elif CREATE_BARE.search(question):
        ops.append(_op("create_task", "selected", [], [{"field": "title", "text": DEMO_TITLE[lang]}]))
    elif m := PRIORITY.search(question):
        for title in re.findall(QUOTED, m.group(1)):
            ops.append(_op("update_task", title, [_field("priority", m.group(2), m.group(2).lower())]))
    elif m := STATUS.search(question):
        fields = [_field("status", m.group(2), STATUS_WORDS[m.group(2).lower()])]
        if m.group(3):
            fields.append(_field("comment", m.group(3).strip().rstrip(".")))
        ops.append(_op("update_task", m.group(1), fields))
    elif m := RESERVE.search(question):
        ops.append(_op("reserve_material", m.group(3), [_field("material", m.group(2)),
                                                        _field("quantity", m.group(1), m.group(1))]))  # fmt: skip
    elif drafts and (m := re.search(QUOTED, question)):  # an answer to an open draft's question
        d = next((d for d in drafts if {"title", "comment"} & set(d.get("missing") or [])), None)
        if d is not None:
            name = "title" if "title" in d["missing"] else "comment"
            ops.append(_op(d["kind"], "", [_field(name, m.group(1))], draft=d["draft"]))
    elif drafts and (m := YES.search(question)):
        d = next((d for d in drafts if "additional_task" in (d.get("missing") or [])), None)
        if d is not None:
            ops.append(_op(d["kind"], "", [_field("additional_task", m.group(1), "yes")], draft=d["draft"]))
    return {"request": "change", "operations": ops} if ops else {"request": "question", "operations": []}


def server_context(messages) -> dict:
    system = messages[0].get("content", "") if messages else ""
    marker = "Server context (trusted):\n"
    i = system.rfind(marker)
    try:
        data = json.loads(system[i + len(marker) :]) if i >= 0 else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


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

    def structured(self, messages, tool, max_tokens, timeout) -> Turn:
        return turn(call(tool["function"]["name"], demo_extraction(_last_user(messages), server_context(messages))))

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

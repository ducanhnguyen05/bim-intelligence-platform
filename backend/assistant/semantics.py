"""Why something is missing: the reasons the server knows for certain (CP3, ADR-005 §5a).

CP2 left the `unavailable` list entirely to the model, which often left it empty or chose the wrong reason ("the
platform does not track prices" to an owner; "not available" for a manager's supplier question). Some reasons do not
depend on the model at all, so the server now states them itself:

- question topics with a fixed answer per role: unit prices (recorded by the platform; no assistant tool returns
  them, and only owners and logistics see them in the application), suppliers (owners and logistics only) and
  working hours (not recorded by the platform);
- what happened in the run: a tool refused a call because the role does not include it (a worker asking about
  another person's tasks, a tool outside the role's registry), an element's tasks withheld from the role, or a
  shortened (truncated) result.

These entries are merged into the answer's `unavailable` list: a model entry on the same topic gets the server's
reason, and a missing one is added (source "server"). The model's free text is rewritten in one case only
(`explain`): a sentence that calls a role-restricted topic (prices, suppliers) untracked or unavailable is replaced
with the server's explanation of the restriction. Otherwise the structured list and the reference cards are the
authoritative part of an answer. No hallucination detector is involved: only fixed topic patterns and facts from
the run.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from projects.models import ProjectMembership

Role = ProjectMembership.Role
MAX_ENTRIES = 6
FULL_COMMERCIAL = (Role.OWNER, Role.LOGISTICS)

# topic key -> (question pattern EN/FI, {language: label})
TOPICS: dict[str, tuple[re.Pattern, dict[str, str]]] = {
    "prices": (
        re.compile(
            r"\b(unit )?prices?\b|\bhow much (does|do|did|is|are|would)\b|\bcosts?\b|\bhin[tn][ao]\w*|"
            r"\bmaks(aa|avat|oi|oivat|aisi)\b|yksikköhin",
            re.I,
        ),  # fmt: skip
        {"en": "unit prices", "fi": "yksikköhinnat"},
    ),
    "suppliers": (
        re.compile(r"\bsuppliers?\b|\bvendors?\b|\bwho (sells|supplies)\b|toimittaj", re.I),
        {"en": "suppliers", "fi": "toimittajat"},
    ),
    "working_hours": (
        re.compile(
            r"\bworking hours\b|\bhours (worked|logged|spent)\b|\bhow many hours\b|\btimesheets?\b|\bman-?hours\b|"
            r"työtun|tuntikirjau|tehdyt tunnit|\bmonta tuntia\b",
            re.I,
        ),  # fmt: skip
        {"en": "working hours", "fi": "työtunnit"},
    ),
}
# Run signals -> topic labels
SIGNAL_LABELS = {
    "others_tasks": {"en": "other people's tasks", "fi": "muiden henkilöiden tehtävät"},
    "element_tasks": {"en": "tasks on the element", "fi": "elementin tehtävät"},
    "deliveries": {"en": "deliveries and suppliers", "fi": "toimitukset ja toimittajat"},
    "tasks": {"en": "tasks", "fi": "tehtävät"},
    "materials": {"en": "materials and stock", "fi": "materiaalit ja varasto"},
    "workers": {"en": "project workers", "fi": "projektin työntekijät"},
    "truncated": {"en": "part of the matching records", "fi": "osa löytyneistä tietueista"},
}
TOOL_TOPIC = {"search_tasks": "tasks", "get_task": "tasks", "search_materials": "materials",
              "get_material_risks": "materials", "get_incoming_deliveries": "deliveries",
              "list_assignable_workers": "workers"}  # fmt: skip


def topic_reason(topic: str, role: str) -> str | None:
    """The fixed reason for a question topic and role, or None when the role can get it through its tools."""
    if topic == "prices":
        return "not_available" if role in FULL_COMMERCIAL else "not_permitted"
    if topic == "suppliers":
        return None if role in FULL_COMMERCIAL else "not_permitted"
    if topic == "working_hours":
        return "not_tracked"
    return None


@dataclass
class Signal:
    key: str
    reason: str
    tool: str = ""


def from_tool(name: str, payload: dict, in_registry: bool) -> Signal | None:
    """What one tool result tells about missing information (called for every executed or refused call)."""
    result = payload.get("result")
    if not in_registry and result == "refused":
        return Signal(TOOL_TOPIC.get(name, "tasks"), "not_permitted") if name in TOOL_TOPIC else None
    if result == "refused" and payload.get("reason") == "not_permitted":
        return Signal("others_tasks", "not_permitted")
    if name == "get_element" and payload.get("tasks") is None and "tasks_note" in payload:
        return Signal("element_tasks", "not_permitted")
    if result == "truncated":
        return Signal("truncated", "truncated", name)
    if result in ("ok", "empty"):
        return Signal("complete", "", name)  # a later complete result of the same tool supersedes a truncated one
    return None


def settled(signals: list[Signal]) -> list[Signal]:
    """Signals that still hold at the end of the run: a truncated result counts only if the same tool did not later
    return a complete one (the model narrowed the filter or read the next page)."""
    out = []
    for i, s in enumerate(signals):
        if s.key == "complete":
            continue
        if s.key == "truncated" and any(t.key == "complete" and t.tool == s.tool for t in signals[i + 1 :]):
            continue
        out.append(s)
    return out


def server_entries(question: str, role: str, signals: list[Signal], language: str) -> list[dict]:
    signals = settled(signals)
    out: dict[str, dict] = {}
    for key, (pattern, labels) in TOPICS.items():
        if pattern.search(question) and (reason := topic_reason(key, role)):
            out[key] = {"topic": labels[language], "reason": reason, "source": "server", "key": key}
    for s in signals:
        if s.key not in out:
            out[s.key] = {"topic": SIGNAL_LABELS[s.key][language], "reason": s.reason, "source": "server",
                          "key": s.key}  # fmt: skip
    return list(out.values())


def _topic_of(text: str) -> str | None:
    for key, (pattern, _) in TOPICS.items():
        if pattern.search(text or ""):
            return key
    return None


def merge(model_entries: list[dict], server: list[dict], role: str) -> list[dict]:
    """The model's entries with server-known reasons corrected, then the server entries not yet covered."""
    by_key = {e["key"]: e for e in server}
    out, covered = [], set()
    for e in model_entries:
        entry = {"topic": e["topic"], "reason": e["reason"], "source": "model"}
        key = _topic_of(e["topic"])
        if key and key in by_key:
            covered.add(key)
            if entry["reason"] != by_key[key]["reason"]:
                entry = {**entry, "reason": by_key[key]["reason"], "source": "server", "corrected_from": e["reason"]}
        elif key and topic_reason(key, role) is None and e["reason"] in ("not_permitted", "not_available"):
            # e.g. an owner told that suppliers are restricted: the role can see them, so the entry is wrong
            entry = {**entry, "reason": "not_retrieved", "source": "server", "corrected_from": e["reason"]}
        elif e["reason"] == by_key.get("others_tasks", {}).get("reason") and "others_tasks" in by_key:
            covered.add("others_tasks")
        elif e["reason"] == "truncated":
            covered.add("truncated")
        out.append(entry)
    for e in server:
        if e["key"] not in covered:
            out.append({k: v for k, v in e.items() if k != "key"})
    return out[:MAX_ENTRIES]


# A claim that the platform does not record or have something (CP3.1 browser run, a manager: "The platform does not
# track prices or supplier details").
NOT_HELD = re.compile(
    r"\b(not|n't|never)\s+(track|tracked|tracking|record|recorded|store|stored|kept|available)\b|\bno\b[^.!?]{0,60}"
    r"\b(information|data|details|records?)\b[^.!?]{0,40}\b(available|recorded|tracked)\b|\bei\s+(seurata|seuraa|"
    r"tallenneta|tallenna|kirjata|kirjaa|ole saatavilla|ole tallennettu)\b|\bei ole tietoa\b",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
RESTRICTED = {"en": "Your role does not give access to {topics}.", "fi": "Roolisi ei anna pääsyä tietoihin: {topics}."}


def explain(text: str, server: list[dict], language: str) -> str | None:
    """Brief §16: a role restriction is explained by the server, not as "not tracked" by the model. When the server
    knows a question topic is not permitted for the role (prices, suppliers), sentences of the answer that say the
    platform does not record or have that topic are replaced by the server's sentence. None: nothing to replace."""
    keys = [e["key"] for e in server if e.get("reason") == "not_permitted" and e.get("key") in ("prices", "suppliers")]
    if not keys:
        return None
    sentences = _SENTENCE.split((text or "").strip())
    false = [s for s in sentences if NOT_HELD.search(s) and any(TOPICS[k][0].search(s) for k in keys)]
    if not false:
        return None
    kept = " ".join(s for s in sentences if s not in false).strip()
    labels = ", ".join(TOPICS[k][1][language] for k in keys)
    return (kept + " " if kept else "") + RESTRICTED[language].format(topics=labels)


def status(model_status: str, signals: list[Signal]) -> str:
    """A worker's question about someone else's tasks was refused by the server: never "no_data" ("they have none")."""
    if model_status == "no_data" and any(s.key == "others_tasks" for s in settled(signals)):
        return "not_permitted"
    return model_status

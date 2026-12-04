"""Conversation handles: the only references the model sees (ADR-005).

T = task, E = element (a BimObject), B = model, M = material (catalog entry), D = delivery line.
The server maps each handle to a database id; the model never sees
a database id and cannot name an object it was not shown. A handle the map does not contain is rejected. Handles
are stable within a conversation (the map travels in the signed conversation token).
"""

from __future__ import annotations

import re

KINDS = {"T": "task", "E": "element", "B": "model", "M": "material", "D": "delivery_line"}
PATTERN = r"^[TEBMD][1-9][0-9]{0,3}$"
KIND_CLASS = "[TEBMD]"  # replaced by one letter to build a pattern for one kind
_RE = re.compile(PATTERN)
TEXT_REF = re.compile(r"\[([TEBMD][1-9][0-9]{0,3})\]")
MAX_HANDLES = 400


def pattern_for(kinds: str) -> str:
    """The handle pattern for some kinds only, e.g. pattern_for("TE")."""
    return PATTERN.replace(KIND_CLASS, f"[{kinds}]")


class HandleLimit(Exception):
    pass


class Handles:
    def __init__(self, table: dict | None = None, counters: dict | None = None):
        self.table: dict[str, str] = dict(table or {})  # handle -> database id
        self.counters: dict[str, int] = dict.fromkeys(KINDS, 0) | dict(counters or {})
        self._by_id = {(h[0], v): h for h, v in self.table.items()}
        self.produced: set[str] = set()  # handles that tool results produced in the current run

    def handle(self, prefix: str, db_id) -> str:
        """The handle for this object, allocated on first use. Marks it as produced in this run."""
        key = (prefix, str(db_id))
        h = self._by_id.get(key)
        if h is None:
            if len(self.table) >= MAX_HANDLES:
                raise HandleLimit
            self.counters[prefix] += 1
            h = f"{prefix}{self.counters[prefix]}"
            self.table[h] = str(db_id)
            self._by_id[key] = h
        self.produced.add(h)
        return h

    def resolve(self, handle, prefix: str) -> str | None:
        """The database id behind a handle of the given kind, or None (unknown, malformed or another kind)."""
        if not isinstance(handle, str) or not _RE.match(handle) or handle[0] != prefix:
            return None
        return self.table.get(handle)

    def known(self, handle: str) -> bool:
        return handle in self.table

    def keep_only(self, keep: set[str]) -> None:
        """Forget every handle not in keep (used before the map is stored in the conversation token)."""
        self.table = {h: v for h, v in self.table.items() if h in keep}
        self._by_id = {(h[0], v): h for h, v in self.table.items()}

    def by_kind(self, prefix: str) -> dict[str, str]:
        return {h: v for h, v in self.table.items() if h[0] == prefix}

"""Incomplete operational drafts (v0.5.0 CP3.1, ADR-005 §10).

A draft is what the server knows of a requested change that is not yet complete: its kind, the resolved target, the
values verified so far with their sources (provenance.py), what is missing, AI suggestions waiting for the user's
decision, and a bounded list of candidates to choose from.

A draft is NOT a proposal. It is never stored in the database, never confirmable, and changes nothing: no task,
reservation, ledger row or audit event. It lives in the signed conversation token that the browser tab keeps in
memory (conversation.py), so it is bound like that token to the user, the session, the project and the role: a
token from another user, session, project or role is refused, and logging out ends the session. A page reload drops
it (pending proposals, which are stored, are recovered instead). It expires after DRAFT_MINUTES. Its target and
values are checked again on every follow-up, and the proposal service checks everything once more when the draft
becomes complete.

Bounds: MAX_DRAFTS per conversation, MAX_TEXT characters per text value, MAX_CANDIDATES candidates.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .handles import PATTERN as HANDLE
from .provenance import CONFIRMABLE, SUGGESTED

MAX_DRAFTS = 3
DRAFT_MINUTES = 15
MAX_TEXT = 2000
MAX_CANDIDATES = 5
KINDS = ("create_task", "update_task", "reserve_material")
FIELDS = ("title", "instructions", "status", "comment", "priority", "deadline", "assignee", "quantity", "material",
          "additional_task")  # fmt: skip
CHOICES = ("target", "material", "assignee")
SOURCES = CONFIRMABLE | {SUGGESTED}


@dataclass
class Draft:
    id: int
    kind: str
    target: str | None = None  # a T or E handle, once resolved
    target_source: str = ""  # selection, user, record
    target_words: str = ""  # the user's words for the target, until it is resolved
    values: dict[str, dict] = field(default_factory=dict)  # field -> {"v": value, "p": source}
    missing: list[str] = field(default_factory=list)
    suggestions: dict[str, str] = field(default_factory=dict)  # field -> AI-generated text, not yet accepted
    candidates: list[str] = field(default_factory=list)  # handles (target, material) or usernames (assignee)
    choice: str = ""  # what the candidates are for: target, material or assignee
    expires: int = 0

    def payload(self) -> dict:
        return {"i": self.id, "k": self.kind, "t": self.target, "ts": self.target_source, "tw": self.target_words,
                "v": self.values, "m": self.missing, "s": self.suggestions, "c": self.candidates, "ck": self.choice,
                "x": self.expires}  # fmt: skip

    def handles(self) -> set[str]:
        out = {self.target} if self.target else set()
        if self.choice in ("target", "material"):
            out |= set(self.candidates)
        if (m := self.values.get("material")) and isinstance(m.get("v"), str):
            out.add(m["v"])
        return out


def new(drafts: list[Draft], kind: str, last_id: int = 0) -> Draft:
    """A new draft. Its id is never reused in the conversation (last_id: the highest issued so far), so a button of
    an earlier answer can never act on a later draft: it gets draft_expired instead."""
    next_id = max([last_id, *(d.id for d in drafts)]) + 1
    return Draft(next_id, kind, expires=int(time.time()) + DRAFT_MINUTES * 60)


def keep(drafts: list[Draft]) -> list[Draft]:
    """The newest MAX_DRAFTS unexpired drafts."""
    now = int(time.time())
    return [d for d in drafts if d.expires > now][-MAX_DRAFTS:]


def _text(v, limit=MAX_TEXT) -> bool:
    return isinstance(v, str) and len(v) <= limit


def parse(raw) -> list[Draft]:
    """Drafts from a verified token payload. The token is signed, so this only guards against shapes this code would
    never write (an older version, a bug); anything unexpected drops the drafts rather than failing the request."""
    import re

    if not isinstance(raw, list):
        return []
    out = []
    try:
        for d in raw[:MAX_DRAFTS]:
            values = {k: v for k, v in (d.get("v") or {}).items()
                      if k in FIELDS and isinstance(v, dict) and v.get("p") in SOURCES}  # fmt: skip
            if (
                not isinstance(d.get("i"), int) or d.get("k") not in KINDS
                or (d.get("t") is not None and not (isinstance(d["t"], str) and re.match(HANDLE, d["t"])))
                or not all(_text(v.get("v"), MAX_TEXT) or isinstance(v.get("v"), (bool, int, float)) or v.get("v")
                           is None for v in values.values())
                or not all(isinstance(x, str) and len(x) <= 150 for x in d.get("c") or [])
            ):  # fmt: skip
                continue
            out.append(Draft(
                id=d["i"], kind=d["k"], target=d.get("t"), target_source=str(d.get("ts") or "")[:20],
                target_words=str(d.get("tw") or "")[:300], values=values,
                missing=[m for m in d.get("m") or [] if m in FIELDS or m in ("target", "change")][:10],
                suggestions={k: str(v)[:200] for k, v in (d.get("s") or {}).items() if k in FIELDS},
                candidates=list(d.get("c") or [])[:MAX_CANDIDATES], choice=d.get("ck") if d.get("ck") in CHOICES
                else "", expires=int(d.get("x") or 0),
            ))  # fmt: skip
    except (AttributeError, TypeError, ValueError):
        return []
    return keep(out)

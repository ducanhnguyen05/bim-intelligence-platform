"""Where each value of an operational draft comes from, and the server's check of it (v0.5.0 CP3.1, ADR-005 §10).

The extraction step (extraction.py) returns, for every value, the exact words of the user's message that state it.
The model's word is never taken: every value is derived here from words that really are in the user's message,
or from a structured interaction, the server's own records or a documented default. Sources, as stored on a draft
and on the proposal preview:

  user        the current message: the words are in it (compared word by word after case and punctuation are
              folded) and the value follows from them (text fields: the user's own text; status and priority: the
              EN/FI word tables; dates, quantities: the parsers in lexicon.py)
  draft       a value verified in an earlier message of the same draft, kept in the signed conversation token
  edited      typed by the user into the draft's field (a structured interaction, not chat text)
  accepted    an AI suggestion the user accepted with its button
  selection   the element selected in the 3D view (resolved by the server, current version, this project)
  record      looked up by the server in what the user may see (the target task or element, the only matching
              material requirement, the task's current deadline for a shift)
  default     a documented default (priority normal, unassigned, no deadline): never shown as the user's choice
  suggested   an AI suggestion not yet accepted: never placed in a proposal
  missing     not given, or given in words the server could not verify: the user is asked

What is verified deterministically: that every word sequence occurs in the user's message, and that enum, date,
number and username values follow from those words. What stays probabilistic: which part of the message the model
assigned to which operation and field (for example a title span that is really part of the target's description).
The proposal card shows each value and its source, and the user confirms each card separately.
"""

from __future__ import annotations

import re

from .lexicon import norm

USER, DRAFT, EDITED, ACCEPTED = "user", "draft", "edited", "accepted"
SELECTION, RECORD, DEFAULT, SUGGESTED, MISSING = "selection", "record", "default", "suggested", "missing"
CONFIRMABLE = {USER, DRAFT, EDITED, ACCEPTED, SELECTION, RECORD, DEFAULT}  # never SUGGESTED or MISSING
TEXT_FIELDS = ("title", "instructions", "comment")
MAX_TEXT = {"title": 200, "instructions": 2000, "comment": 2000}

_STRIP = " \t\r\n\"'“”„«»‘’`.,;:!?()[]"


def _tokens_with_spans(text: str) -> list[tuple[str, int, int]]:
    """(normalised token, start, end) for each whitespace-separated token of the original text."""
    out = []
    for m in re.finditer(r"\S+", text or ""):
        for part in norm(m.group(0)).split():
            out.append((part, m.start(), m.end()))
    return out


def _at(have: list[tuple[str, int, int]], want: list[str], start: int, stop: int) -> int | None:
    """The first index i in [start, stop] where the tokens `want` begin in `have`, or None."""
    for i in range(start, min(stop, len(have) - len(want)) + 1):
        if [t for t, _, _ in have[i : i + len(want)]] == want:
            return i
    return None


# An elided quote ("lower the priority... to normal"): its parts must occur in this order, each within MAX_GAP tokens
# of the previous one, so an elision never reaches into another operation of a long message.
_ELLIPSIS = re.compile(r"\s*(?:\.{3}|…)\s*")
MAX_PARTS, MAX_GAP = 3, 8


def _find(message: str, words: str) -> tuple[int, int] | None:
    """The original-text span of the message whose tokens are exactly the tokens of `words`, or None. With an
    ellipsis, the span from the first part to the last."""
    parts = [norm(p).split() for p in _ELLIPSIS.split(words or "")]
    parts = [p for p in parts if p]
    if not parts or len(parts) > MAX_PARTS:
        return None
    have = _tokens_with_spans(message)
    i = _at(have, parts[0], 0, len(have))
    if i is None:
        return None
    first, end = i, i + len(parts[0])
    for part in parts[1:]:
        j = _at(have, part, end, end + MAX_GAP)
        if j is None:
            return None
        end = j + len(part)
    return have[first][1], have[end - 1][2]


def contains(message: str, words: str | None) -> bool:
    """The words occur in the message, whole tokens in order (case, quotes and punctuation folded)."""
    return bool(words) and _find(message, words) is not None


# Words that do not name anything on their own ("the task", "my", "tehtävän"): ignored when checking a target.
_FILLER = {"the", "a", "an", "my", "our", "of", "for", "to", "on", "in", "at", "task", "tasks", "job", "tehtävä",
           "tehtävän", "tehtävälle", "tehtävää", "tehtävässä", "minun", "oma", "oman", "omaa"}  # fmt: skip


def mentions(message: str, words: str | None) -> bool:
    """Every word of `words` that names something is in the message (any order; case and punctuation folded).
    Used for targets: the extraction may shorten "the task for the washbasin" to "washbasin task", but it cannot
    bring in a task, element or material the user did not name."""
    want = [w for w in norm(words or "").split() if w not in _FILLER]
    if not want:
        return False
    have = {t for t, _, _ in _tokens_with_spans(message)}
    return all(w in have for w in want)


def user_text(message: str, words: str | None, field: str) -> str | None:
    """The user's own text for a title, instructions or comment: the message's span that the words name, with
    surrounding quotes and end punctuation removed. None if the words are not in the message or the text is empty
    or too long."""
    if not words:
        return None
    found = _find(message, words)
    if found is None:
        return None
    text = message[found[0] : found[1]].strip(_STRIP).strip()
    if not text or len(text) > MAX_TEXT.get(field, 200):
        return None
    return text


_REQUEST_WORDS = re.compile(
    r"\b(create|add|make|new|luo|lisää|tee|uusi)\b.*\b(task|tasks|tehtävä\w*)\b|\bselected\b|\bvalit\w+\b|"
    r"\b(this|that) (door|window|element|wall)\b",
    re.IGNORECASE,
)


def plausible_title(title: str, target_words: str | None) -> bool:
    """A title span that is really the request or the target ("create a task for the selected door", "Door G-02") is
    not a title: the user is asked instead."""
    t = norm(title)
    if len(t) < 2 or _REQUEST_WORDS.search(title):
        return False
    return not (target_words and t == norm(target_words))


def visible(values: dict) -> dict:
    """The source of each value, for the proposal preview and the draft display."""
    return {k: v["p"] for k, v in values.items()}

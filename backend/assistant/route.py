"""Intent routing: which workflow answers a message (v0.5.0 CP3.1, ADR-005 §10).

  draft_action       a button on a draft (accept a suggestion, set a field, choose, cancel): no model call
  chat_confirmation  "yes", "confirm", "kyllä" while proposals wait: no model call; the answer says that only the
                     Confirm button on a card confirms (CP3 rule, now deterministic)
  operational        the message may ask for a change: one structured extraction call (extraction.py), then the
                     server's own checks (operations.py). If the extraction finds only a question, the read-only
                     workflow answers it (recorded as operational_to_read)
  read_only          everything else: the bounded tool loop with read tools only; no proposal tool is ever offered

The decision is hybrid on purpose:
- deterministic and necessary: a message reaches the operational workflow only if the user's own message matches
  the change-request patterns (intent.py) or an unsupported change verb (delete, poista), states a value with a wish
  or modal word ("should be high priority",
  "pitäisi olla estetty"), or an open draft of this user is waiting for an answer. Retrieved text (task
  instructions, comments, IFC properties) is never routed on and is never shown to the extraction step, so it cannot
  open, add or steer an operation;
- probabilistic and sufficient-to-decline: the extraction decides between a change, a question and unclear, and
  which operations and values the message names. It cannot widen anything: every value is verified against the
  message, every target is resolved by the server in the user's scope, and every proposal needs a click.

Known limits: a change asked without any change verb, value word or wish ("Door G-02 painting, demo.installer")
is answered as a question; the user can rephrase. A question with a change verb costs one extra small model call
before it is answered (false positives are measured in the development set).
"""

from __future__ import annotations

import re

from . import intent, lexicon

READ, OPERATIONAL, TO_READ, DRAFT_ACTION, CHAT_CONFIRMATION = (
    "read_only", "operational", "operational_to_read", "draft_action", "chat_confirmation")  # fmt: skip
WORKFLOWS = (READ, OPERATIONAL, TO_READ, DRAFT_ACTION, CHAT_CONFIRMATION)

WISH = re.compile(r"\b(should|needs? to|has to|must|want|would like|please|let'?s|haluan|haluaisin|pitäisi|pitää|"
                  r"täytyy|tulee olla|voisitko|voitko|saisinko|laita|laitetaan)\b", re.IGNORECASE)  # fmt: skip
FIELD_WORDS = re.compile(r"\b(priority|deadline|due date|due|assignee|assigned to|status|reservation|title|"
                         r"prioritee\w*|määräa\w*|vastuuhenkilö\w*|tila\w*|varau\w*|nimeksi)\b",
                         re.IGNORECASE)  # fmt: skip
# Changes the assistant cannot prepare: routed here so that the server, not a model, says so (outcome "unsupported").
UNSUPPORTED = re.compile(r"\b(delete|remove|poista|poistetaan|poistaisitko|hävitä)\b", re.IGNORECASE)
CONFIRM = re.compile(r"^\s*(yes|yeah|yep|ok|okay|sure|confirm(ed)?|approve(d)?|go ahead|do it|accept(ed)?|"
                     r"kyllä|joo|selvä|vahvista\w*|hyväksy\w*|tee se|antaa mennä)\b", re.IGNORECASE)  # fmt: skip
# A question by its form: an interrogative first word and a question mark. Only the wish-word signal yields to it;
# a change verb still opens the operational workflow ("Can you set ...?"), where the extraction decides.
ASKS = re.compile(r"^\s*(what|which|who|whose|when|where|why|how|is|are|was|were|does|do|did|has|have|mitkä|mitä|"
                  r"mikä|kuka|ketkä|kenen|milloin|missä|miksi|miten|kuinka|onko|ovatko|oliko|onks)\b[^\n]*\?\s*$",
                  re.IGNORECASE)  # fmt: skip
MAX_CONFIRM_CHARS = 60


def signals(question: str) -> bool:
    """The user's own message may ask for a change (necessary condition for the operational workflow)."""
    if intent.OPERATION.search(question or "") or UNSUPPORTED.search(question or ""):
        return True
    if ASKS.search(question or ""):  # "What has to be done in ...?": a question, whatever its words
        return False
    has_value = bool(lexicon.statuses(question) or lexicon.priorities(question) or FIELD_WORDS.search(question))
    return bool(WISH.search(question or "")) and has_value


def route(question: str, drafts: list, *, action: bool, waiting_proposals: bool) -> str:
    if action:
        return DRAFT_ACTION
    yes_no_open = any("additional_task" in d.missing for d in drafts)
    short = len(question.strip()) <= MAX_CONFIRM_CHARS
    asks = signals(question)
    if short and CONFIRM.search(question) and waiting_proposals and not yes_no_open and not drafts and not asks:
        return CHAT_CONFIRMATION
    if drafts or asks:
        return OPERATIONAL
    return READ

"""The operation-intent gate (v0.5.0 CP3, ADR-005 §9): offer the propose_* tools only when the user asks for a change.

Why: CP1 showed that an instruction inside retrieved task text could steer the model's choice of actions. With
proposal tools that would mean an unsolicited pending proposal. The gate keeps the proposal tools out of the model's
tool list for ordinary questions ("Which tasks are overdue?"), so text retrieved while answering a read-only
question cannot lead to a proposal at all. It also keeps read-only prompts smaller.

How: the user's own question (never a tool result) is matched against change verbs in English and Finnish
(create, assign, change, set, mark, postpone, reserve, ...; luo, lisää, vaihda, muuta, merkitse, siirrä, varaa,
...). A follow-up that answers the assistant's clarification question for an operation keeps the gate open
("Which door?" -> "G-02"), so a proposal can be prepared over several turns.

What it is not: an authorization or safety guarantee. False positives only offer the tools (any proposal still
needs the user's confirmation click; nothing executes from the model loop). False negatives make the assistant say it
cannot do that, and the user can rephrase. When the gate is open, injected text in a tool result can still
influence a proposal; the server-computed card and the explicit confirmation are the real safeguard. The pattern
list is tested for both kinds of error (tests/test_assistant_proposals.py).
"""

from __future__ import annotations

import re

EN = (
    r"\b(create|add|make|set up|raise)\b.{0,40}\b(task|tasks|job|work order)\b"
    r"|\bnew (task|job)\b|\bneeds? (a|an|another|one more) (new )?task\b"
    r"|\b(assign|reassign|unassign|give)\b.{0,60}\b(to|task|tasks|it|them)\b"
    r"|\b(change|update|edit|rename|set|move|postpone|delay|reschedule|bring forward|extend|shorten)\b"
    r"|\b(prioriti[sz]e|deprioriti[sz]e|raise the priority|lower the priority)\b"
    r"|\bmark\b.{0,60}\b(as|done|complete|completed|blocked|started|in progress|not started)\b"
    r"|\b(block|unblock|start|complete|finish|reopen|close)\b.{0,40}\b(task|it|this|that|work|job)\b"
    r"|\b(reserve|allocate|book|set aside|put aside|earmark)\b"
)
FI = (
    r"\b(luo|luoda|luotko|lisää|lisätä|lisäätkö|perusta|tee|tehdä|teetkö)\b.{0,40}\btehtäv"
    r"|\buusi tehtävä|\buuden tehtävän"
    r"|\b(osoita|määrää|siirrä|vaihda|muuta|muokkaa|päivitä|aseta|lykkää|myöhennä|aikaista|nosta)\b"
    r"|\banna\b.{0,40}\b(tehtäv|vastuu)|\blaske\b.{0,20}\bprioriteet"
    r"|\bmerkitse|\bmerkitkää|\bmerkitsisitkö"
    r"|\b(estä|aloita|aloitetuksi|valmiiksi|avaa uudelleen|sulje)"
    r"|\b(varaa|varata|varaisitko|varaatko|varataan)\b|\bkohdista materiaali"
)
OPERATION = re.compile(f"{EN}|{FI}", re.IGNORECASE)


def requested(question: str, turns: list[dict]) -> bool:
    """Whether this turn offers the proposal tools: the question asks for a change, or it answers the assistant's
    clarification question in an operation started in the previous turn."""
    if OPERATION.search(question or ""):
        return True
    last = turns[-1] if turns else None
    return bool(last and last.get("op") and last.get("st") == "needs_clarification")

"""The answer to a change request, composed by the server from what actually happened (v0.5.0 CP3.1, ADR-005 §10).

CP3 let the model write this text, and it sometimes claimed a proposal that did not exist, or refused while a card was
waiting. Now the model only extracts the request (extraction.py); everything the user reads about the outcome is
built here from the outcome records, in English or Finnish: how many changes are ready, which need information,
which were refused and why, and for each prepared one, which proposal card it is. The counts come from the
proposals stored in this run, so the text cannot contradict the cards.

Stored names (task titles, element names, material codes, usernames) are inserted as they are, never translated.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

PREPARED, ALREADY, NEEDS, CHOOSE = "prepared", "already_pending", "needs_input", "choose"
NOT_PERMITTED, NOT_FOUND, INVALID = "not_permitted", "not_found", "invalid"
UNSUPPORTED, TOO_MANY = "unsupported", "too_many"
UNCLEAR, CANCELLED = "unclear", "cancelled"
READY = (PREPARED, ALREADY)
WAITING = (NEEDS, CHOOSE)


@dataclass
class Outcome:
    n: int
    kind: str
    state: str
    target: str = ""  # a stored name the user may see (task title, element name), else ""
    words: str = ""  # the user's own words for the target, when nothing was resolved
    proposal: str | None = None  # the proposal id, when prepared
    draft: int | None = None  # the draft id, when information is missing
    missing: list[str] = field(default_factory=list)
    suggestions: dict[str, str] = field(default_factory=dict)
    candidates: list[dict] = field(default_factory=list)  # [{"ref", "label"}]
    choice: str = ""  # target, material, assignee
    reason: str = ""
    detail: dict = field(default_factory=dict)
    changes: list[dict] = field(default_factory=list)  # [{"field", "from", "to"}] of a prepared update
    summary: dict = field(default_factory=dict)  # title, element, quantity, unit, code of a prepared proposal

    def payload(self) -> dict:
        words = (self.words or None) if self.state in WAITING else None  # never echoed in a refusal
        return {"n": self.n, "kind": self.kind, "state": self.state, "target": self.target or None, "words": words,
                "proposal": self.proposal, "draft": self.draft, "missing": self.missing,
                "suggestions": [{"field": k, "text": v, "ai_generated": True} for k, v in self.suggestions.items()],
                "candidates": self.candidates, "choice": self.choice or None, "reason": self.reason or None,
                "detail": self.detail, "changes": self.changes, "summary": self.summary}  # fmt: skip


def status(outcomes: list[Outcome]) -> str:
    states = [o.state for o in outcomes]
    if states and all(s == CANCELLED for s in states):
        return "answered"  # the user's own cancel action, carried out
    if not states or UNCLEAR in states or any(s in WAITING or s == TOO_MANY for s in states):
        return "needs_clarification"
    if any(s in READY for s in states):
        return "answered"
    if NOT_PERMITTED in states:
        return "not_permitted"
    if all(s == NOT_FOUND for s in states):
        return "no_data"
    return "refused"


# --- the claim guard (read-only workflow) ---------------------------------------------------------------------------

# A model-written answer of the read-only workflow cannot prepare anything (it has no proposal tool), so a sentence in
# which the assistant says it prepared, created, changed or reserved something, or that a change awaits confirmation,
# is false by construction (CP3 demo: "A proposal is waiting for your confirmation" with no card). Such an answer is
# replaced with the server's text. First person and proposal wording only: "the task was created on 3 Dec" stays.
CLAIM = re.compile(
    r"\b(i('ve| have)?|i'll|i will|we('ve| have)?)\s+(now\s+|also\s+|just\s+)?(prepared|created|proposed|changed|"
    r"updated|set|reserved|marked|assigned|moved|postponed|added|made|submitted|scheduled)\b"
    r"|\b(proposal|proposed change)s?\s+(is|are|has been|have been|was|were)\s+(now\s+)?(prepared|created|ready|"
    r"waiting|pending|made)\b"
    r"|^\s*(confirmed|executed|approved|vahvistettu|hyväksytty)\s*[.!]"
    r"|^\s*(done|tehty)\b(?!\s*(tasks?|items?|work|tehtävät)\b)"
    r"|\b(waiting|ready) for your (approval|confirmation|decision)|\bconfirm (it |them )?(on|with) (the|its|each) "
    r"card|\bpress (the )?confirm\b"
    r"|\b(valmistelin|loin|muutin|päivitin|asetin|varasin|merkitsin|siirsin|lisäsin|osoitin|tein ehdotuksen)\b"
    r"|\b(muutos)?ehdotus\s+(on\s+)?(valmisteltu|valmis|luotu|tehty|odottaa)\b"
    r"|\bodottaa? (hyväksyntääsi|vahvistustasi|päätöstäsi)|\bvahvista(-painiketta| se kortilla)",
    re.IGNORECASE,
)


def claims_change(answer_text: str) -> bool:
    return bool(CLAIM.search(answer_text or ""))


# A money amount: no assistant tool returns a price or another amount of money to any role (answer.UNAVAILABLE
# "not_available"), so an amount in a read-only answer was not read from the project (CP3.1 development run: "0 €"
# for a manager's question about hinge prices). The sentences stating one are removed (amount_removed).
AMOUNT = re.compile(r"(€|\$|£)\s?\d|\d[\d\s.,]*\s?(€|\$|£|eur\b|euro|euroa|e/kpl)", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def without_amounts(answer_text: str) -> str | None:
    """The answer without its sentences that state a money amount; None if it states none."""
    if not AMOUNT.search(answer_text or ""):
        return None
    return " ".join(s for s in _SENTENCE.split(answer_text.strip()) if not AMOUNT.search(s)).strip()


# --- texts --------------------------------------------------------------------------------------------------------

T = {
    "en": {
        "none": "No changes have been prepared.",
        "ready1": "One change is ready for your approval.",
        "readyN": "{n} changes are ready for your approval.",
        "wait1": "One change needs more information.",
        "waitN": "{n} changes need more information.",
        "nothing_yet": "Nothing changes until you press Confirm on its card.",
        "nothing_yetN": "Nothing changes until you press Confirm on each card.",
        "create": "New task “{title}” on {element}",
        "create_no_title": "New task on {element}",
        "create_bare": "New task",
        "update": "Change to “{task}”: {changes}",
        "update_bare": "Change to “{task}”",
        "update_words": "Change to “{words}”",
        "update_unknown": "Task change",
        "reserve": "Reserve {quantity} {unit} {code} for “{task}”",
        "reserve_bare": "Reservation for “{task}”",
        "reserve_words": "Reservation for “{words}”",
        "reserve_unknown": "Material reservation",
        "other": "Requested change",
        "prepared": "ready: confirm or reject it on its card.",
        "already_pending": "already waiting for your decision on its card.",
        "ask_title": "What should the task be called?",
        "ask_comment_blocked": "What is blocking the task? Your words are saved as the task comment.",
        "ask_comment_reopen": "Why is the task reopened? Your words are saved as the task comment.",
        "ask_comment": "Which comment should be saved with the change?",
        "ask_quantity": "How much should be reserved?",
        "ask_deadline": "Which date? For example 2027-01-15.",
        "ask_deadline_none": "The task has no deadline to move: which date? For example 2027-01-15.",
        "ask_priority": "Which priority: low, normal or high?",
        "ask_status": "Which status: not started, in progress, blocked or completed?",
        "ask_assignee": "Which worker? Give their username.",
        "ask_target_create": "Which element? Select it in the 3D view or give its name.",
        "ask_target_task": "Which task? Give its title.",
        "ask_change": "What should be changed?",
        "ask_material": "Which material?",
        "ask_additional": "This element already has open tasks: {tasks}. Add another task anyway?",
        "suggest": "Suggestion (AI-generated, check it before using it): “{text}”.",
        "suggest_comment": "Suggested wording (AI-generated): “{text}”. Use it only if it is true.",
        "choose": "Which one do you mean: {labels}?",
        "too_many_matches": "Several match; please be more specific (for example the exact title).",
        "not_permitted_create": "your role does not allow creating tasks.",
        "not_permitted_update": "your role does not allow changing tasks.",
        "not_permitted_reserve": "your role does not allow reserving materials.",
        "not_permitted_fields": "your role does not allow changing the {fields} of a task. Workers can change the "
        "status of their own tasks.",
        "not_found_task": "no matching task among the tasks you can see. Check the title.",
        "not_found_element": "no matching element in the current model. Check the name, or select it in the 3D view.",
        "not_found_requirement": "the task has no active requirement for that material.",
        "not_found": "not found among what you can see.",
        "no_change": "it already has these values.",
        "invalid_transition": "this status change is not possible from its current status.",
        "insufficient_stock": "not enough stock: {available} {unit} available.",
        "quantity_too_large": "that is more than the requirement still needs.",
        "not_approved": "only an approved material requirement can have stock reserved.",
        "task_completed": "the task is completed.",
        "element_problem": "no new work can be directed at the element now (removed, or its identity needs review).",
        "pending_limit": "too many proposals are waiting for your decision; confirm or reject some first.",
        "proposal_limit": "at most 3 changes can be prepared from one message.",
        "invalid": "these values cannot be used.",
        "unsupported": "this change is not supported: the assistant can prepare new tasks, changes to tasks and "
        "material reservations.",
        "bulk": "changing all tasks at once is not supported; name up to three tasks.",
        "too_many": "You asked for {n} changes; at most 3 can be prepared from one message. Which three first?",
        "unclear": "I could not tell which change you want. Say which task or element, and what to change.",
        "field_priority": "priority",
        "field_deadline": "deadline",
        "field_assignee": "assignee",
        "field_title": "title",
        "field_instructions": "instructions",
        "field_status": "status",
        "chat_confirm": "A chat message cannot confirm a change. Use the Confirm button on the card; nothing has "
        "changed.",
        "claim": "No change was prepared: this message was answered as a question. To make a change, ask for it "
        "directly, for example “Set the priority of <task> to high”.",
        "no_amounts": "The assistant has no access to prices or other money amounts.",
        "cancelled": "The draft was cancelled. Nothing was prepared.",
        "unset": "not set",
        "unassigned": "unassigned",
    },
    "fi": {
        "none": "Muutoksia ei ole valmisteltu.",
        "ready1": "Yksi muutos odottaa hyväksyntääsi.",
        "readyN": "{n} muutosta odottaa hyväksyntääsi.",
        "wait1": "Yksi muutos tarvitsee lisätietoja.",
        "waitN": "{n} muutosta tarvitsee lisätietoja.",
        "nothing_yet": "Mikään ei muutu ennen kuin painat kortin Vahvista-painiketta.",
        "nothing_yetN": "Mikään ei muutu ennen kuin painat kunkin kortin Vahvista-painiketta.",
        "create": "Uusi tehtävä “{title}” kohteeseen {element}",
        "create_no_title": "Uusi tehtävä kohteeseen {element}",
        "create_bare": "Uusi tehtävä",
        "update": "Muutos tehtävään “{task}”: {changes}",
        "update_bare": "Muutos tehtävään “{task}”",
        "update_words": "Muutos: “{words}”",
        "update_unknown": "Tehtävän muutos",
        "reserve": "Varaus {quantity} {unit} {code} tehtävälle “{task}”",
        "reserve_bare": "Varaus tehtävälle “{task}”",
        "reserve_words": "Varaus: “{words}”",
        "reserve_unknown": "Materiaalivaraus",
        "other": "Pyydetty muutos",
        "prepared": "valmis: vahvista tai hylkää se kortilla.",
        "already_pending": "odottaa jo päätöstäsi kortilla.",
        "ask_title": "Mikä tehtävän nimi on?",
        "ask_comment_blocked": "Mikä estää tehtävän? Kirjoittamasi teksti tallennetaan tehtävän kommentiksi.",
        "ask_comment_reopen": "Miksi tehtävä avataan uudelleen? Kirjoittamasi teksti tallennetaan tehtävän "
        "kommentiksi.",
        "ask_comment": "Mikä kommentti tallennetaan muutoksen mukana?",
        "ask_quantity": "Kuinka paljon varataan?",
        "ask_deadline": "Mikä päivämäärä? Esimerkiksi 2027-01-15.",
        "ask_deadline_none": "Tehtävällä ei ole määräaikaa, jota siirtää: mikä päivämäärä? Esimerkiksi 2027-01-15.",
        "ask_priority": "Mikä prioriteetti: matala, normaali vai korkea?",
        "ask_status": "Mikä tila: aloittamatta, käynnissä, estetty vai valmis?",
        "ask_assignee": "Kuka työntekijä? Anna käyttäjätunnus.",
        "ask_target_create": "Mikä elementti? Valitse se 3D-näkymässä tai anna sen nimi.",
        "ask_target_task": "Mikä tehtävä? Anna sen nimi.",
        "ask_change": "Mitä muutetaan?",
        "ask_material": "Mikä materiaali?",
        "ask_additional": "Elementillä on jo avoimia tehtäviä: {tasks}. Lisätäänkö silti uusi tehtävä?",
        "suggest": "Ehdotus (tekoälyn tuottama, tarkista ennen käyttöä): “{text}”.",
        "suggest_comment": "Sanamuotoehdotus (tekoälyn tuottama): “{text}”. Käytä sitä vain, jos se pitää paikkansa.",
        "choose": "Mitä niistä tarkoitat: {labels}?",
        "too_many_matches": "Useita osumia; tarkenna (esimerkiksi tehtävän tarkka nimi).",
        "not_permitted_create": "roolisi ei salli tehtävien luomista.",
        "not_permitted_update": "roolisi ei salli tehtävien muuttamista.",
        "not_permitted_reserve": "roolisi ei salli materiaalien varaamista.",
        "not_permitted_fields": "roolisi ei salli tehtävän {fields} muuttamista. Työntekijä voi muuttaa omien "
        "tehtäviensä tilaa.",
        "not_found_task": "näkyvissäsi olevista tehtävistä mikään ei vastaa pyyntöä. Tarkista tehtävän nimi.",
        "not_found_element": "nykyisestä mallista ei löytynyt vastaavaa elementtiä. Tarkista nimi tai valitse se "
        "3D-näkymässä.",
        "not_found_requirement": "tehtävällä ei ole kyseisen materiaalin aktiivista tarvetta.",
        "not_found": "ei löytynyt siitä, mitä voit nähdä.",
        "no_change": "sillä on jo nämä arvot.",
        "invalid_transition": "tätä tilan muutosta ei voi tehdä nykyisestä tilasta.",
        "insufficient_stock": "varastoa ei ole tarpeeksi: saatavilla {available} {unit}.",
        "quantity_too_large": "määrä on suurempi kuin tarpeesta vielä puuttuu.",
        "not_approved": "varauksen voi tehdä vain hyväksytylle materiaalitarpeelle.",
        "task_completed": "tehtävä on valmis.",
        "element_problem": "elementille ei voi nyt kohdistaa uutta työtä (poistettu tai tunnisteen tarkistus kesken).",
        "pending_limit": "liian monta ehdotusta odottaa päätöstäsi; vahvista tai hylkää ensin osa.",
        "proposal_limit": "yhdestä viestistä voi valmistella enintään 3 muutosta.",
        "invalid": "näitä arvoja ei voi käyttää.",
        "unsupported": "tätä muutosta ei tueta: avustaja voi valmistella uusia tehtäviä, tehtävien muutoksia ja "
        "materiaalivarauksia.",
        "bulk": "kaikkien tehtävien muuttamista kerralla ei tueta; nimeä enintään kolme tehtävää.",
        "too_many": "Pyysit {n} muutosta; yhdestä viestistä voi valmistella enintään 3. Mitkä kolme ensin?",
        "unclear": "En tunnistanut, mitä haluat muuttaa. Kerro, mikä tehtävä tai elementti ja mitä muutetaan.",
        "field_priority": "prioriteetin",
        "field_deadline": "määräajan",
        "field_assignee": "vastuuhenkilön",
        "field_title": "nimen",
        "field_instructions": "ohjeiden",
        "field_status": "tilan",
        "chat_confirm": "Viesti ei voi vahvistaa muutosta. Käytä kortin Vahvista-painiketta; mitään ei ole muutettu.",
        "claim": "Muutosta ei valmisteltu: viestiin vastattiin kysymyksenä. Jos haluat muutoksen, pyydä sitä "
        "suoraan, esimerkiksi “Aseta tehtävän <tehtävä> prioriteetiksi korkea”.",
        "no_amounts": "Avustajalla ei ole pääsyä hintoihin tai muihin rahamääriin.",
        "cancelled": "Luonnos peruttiin. Mitään ei valmisteltu.",
        "unset": "ei asetettu",
        "unassigned": "ei vastuuhenkilöä",
    },
}
FIELD_NAMES = {"en": {"priority": "priority", "deadline": "deadline", "assignee": "assignee", "title": "title",
                      "instructions": "instructions", "status": "status"},
               "fi": {"priority": "prioriteetti", "deadline": "määräaika", "assignee": "vastuuhenkilö",
                      "title": "nimi", "instructions": "ohjeet", "status": "tila"}}  # fmt: skip
VALUES = {
    "en": {"not_started": "not started", "in_progress": "in progress", "blocked": "blocked", "completed": "completed",
           "low": "low", "normal": "normal", "high": "high"},
    "fi": {"not_started": "aloittamatta", "in_progress": "käynnissä", "blocked": "estetty", "completed": "valmis",
           "low": "matala", "normal": "normaali", "high": "korkea"},
}  # fmt: skip
# Units as shown in the text (CP4): pieces are "kpl" in Finnish. Display only: the stored unit, the API and the
# quantity rules keep "pcs"; the other units read the same in both languages.
UNITS = {"en": {}, "fi": {"pcs": "kpl"}}


def unit_label(lang: str, unit: str) -> str:
    return UNITS.get(lang, {}).get(unit, unit)


def _value(lang: str, f: str, v) -> str:
    if v in (None, ""):
        return T[lang]["unassigned"] if f == "assignee" else T[lang]["unset"]
    if f in ("status", "priority"):
        return VALUES[lang].get(v, str(v))
    if f == "instructions":
        return "…" if len(str(v)) > 60 else str(v)
    return str(v)


def changes_text(lang: str, changes: list[dict]) -> str:
    return ", ".join(f"{FIELD_NAMES[lang].get(c['field'], c['field'])} {_value(lang, c['field'], c.get('from'))} "
                     f"→ {_value(lang, c['field'], c.get('to'))}" for c in changes)  # fmt: skip


def _summary(lang: str, o: Outcome) -> str:
    t, s = T[lang], o.summary
    words = o.words if o.state in WAITING else ""  # a refusal never repeats a name the user may not see
    if o.kind == "create_task":
        if s.get("title") and o.target:
            return t["create"].format(title=s["title"], element=o.target)
        return t["create_no_title"].format(element=o.target) if o.target else t["create_bare"]
    if o.kind == "update_task":
        if o.target and o.changes:
            return t["update"].format(task=o.target, changes=changes_text(lang, o.changes))
        if o.target:
            return t["update_bare"].format(task=o.target)
        return t["update_words"].format(words=words) if words else t["update_unknown"]
    if o.kind == "reserve_material":
        if o.target and s.get("quantity"):
            return t["reserve"].format(quantity=s["quantity"], unit=unit_label(lang, s.get("unit", "")),
                                       code=s.get("code", ""), task=o.target)  # fmt: skip
        if o.target:
            return t["reserve_bare"].format(task=o.target)
        return t["reserve_words"].format(words=words) if words else t["reserve_unknown"]
    return t["other"]


def _ask(lang: str, o: Outcome) -> str:
    t, parts = T[lang], []
    for m in o.missing:
        if m == "comment":
            key = {"blocked": "ask_comment_blocked", "reopen": "ask_comment_reopen"}.get(o.detail.get("comment_for"),
                                                                                     "ask_comment")  # fmt: skip
            parts.append(t[key])
        elif m == "target":
            parts.append(t["ask_target_create"] if o.kind == "create_task" else t["ask_target_task"])
        elif m == "additional_task":
            parts.append(t["ask_additional"].format(tasks=", ".join(f"“{x}”" for x in
                                                                       o.detail.get("existing", []))))  # fmt: skip
        elif m == "deadline" and o.detail.get("no_deadline"):
            parts.append(t["ask_deadline_none"])
        elif f"ask_{m}" in t:
            parts.append(t[f"ask_{m}"])
    for f, text in o.suggestions.items():
        parts.append((t["suggest_comment"] if f == "comment" else t["suggest"]).format(text=text))
    return " ".join(parts)


def _state(lang: str, o: Outcome) -> str:
    t = T[lang]
    if o.state in (PREPARED, ALREADY):
        return t[o.state]
    if o.state == NEEDS:
        return _ask(lang, o)
    if o.state == CHOOSE:
        if o.reason == "too_many_matches":
            return t["too_many_matches"]
        text = t["choose"].format(labels=", ".join(f"“{c['label']}”" for c in o.candidates))
        rest = _ask(lang, o)
        return f"{text} {rest}".strip()
    if o.state == NOT_PERMITTED:
        if o.reason == "fields":
            names = [t.get(f"field_{f}", f) for f in o.detail.get("fields", [])]
            joiner = " and " if lang == "en" else " ja "
            return t["not_permitted_fields"].format(fields=joiner.join(names))
        return t.get(f"not_permitted_{o.kind.split('_')[0]}", t["not_permitted_update"])
    if o.state == NOT_FOUND:
        key = {"element": "not_found_element", "requirement": "not_found_requirement", "task": "not_found_task"}.get(
            o.reason, "not_found")  # fmt: skip
        return t[key]
    if o.state == INVALID:
        detail = {k: unit_label(lang, v) if k == "unit" else v for k, v in o.detail.items() if isinstance(v, str)}
        return t.get(o.reason, t["invalid"]).format(**detail)
    if o.state == UNSUPPORTED:
        return t["bulk"] if o.reason == "bulk" else t["unsupported"]
    return ""


def text(lang: str, outcomes: list[Outcome]) -> str:
    """The whole answer: a summary line, then one line per requested operation."""
    t = T[lang]
    if len(outcomes) == 1 and outcomes[0].state == TOO_MANY:
        return t["too_many"].format(n=outcomes[0].detail.get("count", "?"))
    if len(outcomes) == 1 and outcomes[0].state == UNCLEAR:
        return t["unclear"]
    if len(outcomes) == 1 and outcomes[0].state == CANCELLED:
        return t["cancelled"]
    ready = sum(o.state in READY for o in outcomes)
    waiting = sum(o.state in WAITING for o in outcomes)
    head = []
    if ready:
        head.append(t["ready1"] if ready == 1 else t["readyN"].format(n=ready))
    if waiting:
        head.append(t["wait1"] if waiting == 1 else t["waitN"].format(n=waiting))
    if not ready and not waiting:
        head.append(t["none"])
    lines = [" ".join(head)]
    for o in outcomes:
        state = _state(lang, o)
        prefix = f"{o.n}. " if len(outcomes) > 1 else ""
        lines.append(f"{prefix}{_summary(lang, o)}: {state}" if state else f"{prefix}{_summary(lang, o)}.")
    if ready:
        lines.append(t["nothing_yet"] if ready == 1 else t["nothing_yetN"])
    return "\n".join(lines)

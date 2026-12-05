"""Words for the values a change request names, in English and Finnish (v0.5.0 CP3.1, ADR-005 §10).

The operational extraction (extraction.py) lets the model point at the words of the user's message that state a
value ("as blocked", "korkeaksi", "4 kpl", "2027-01-20", "by a week"). The server then derives the value from those
words itself, with the tables and parsers below, and never takes the model's normalised value on trust:

- status and priority: a word or phrase of the table, in any common inflected form (Finnish stems take endings);
  relative priority words ("raise", "nosta") move one step from the task's current priority;
- quantities: digits (decimal comma or point) or number words one to twenty;
- dates: ISO dates, d.m.yyyy and d.m., day and month names, today/tomorrow, in N days or weeks, weekday names,
  the end of the month; a shift ("by a week", "viikolla") moves the task's current deadline;
- removal: "remove the deadline", "unassign", "poista määräaika".

Anything these tables do not recognise is not a value: the user is asked. This is deliberately a closed list, not a
language model: a missing synonym costs one clarification question, never a wrong value. No native-speaker review of
the Finnish forms has been done.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

# --- text normalisation -------------------------------------------------------------------------------------------

_QUOTES = str.maketrans({"“": '"', "”": '"', "„": '"', "«": '"', "»": '"', "‘": "'", "’": "'", "–": "-", "—": "-"})
_KEEP = re.compile(r"[^0-9a-zåäöéü\-._@/:',\s]")
_SPACE = re.compile(r"\s+")


def norm(text: str | None) -> str:
    """Lower case, typographic quotes and dashes folded, punctuation other than - . _ @ / : ' removed, single spaces.
    Identifiers (HINGE-EI30, demo.installer, 2027-01-20, G-01) survive unchanged apart from case."""
    if not text:
        return ""
    text = text.translate(_QUOTES).lower().replace('"', " ")
    text = _KEEP.sub(" ", text)
    words = [w.strip(".:'/,-") for w in _SPACE.sub(" ", text).strip().split(" ")]
    return " ".join(w for w in words if w)


def tokens(text: str | None) -> list[str]:
    return norm(text).split()


def _matches(entry: str, words: list[str], i: int) -> int:
    """Length (in words) of `entry` matching at words[i]; 0 if it does not. An entry ending in '*' is a stem: the last
    word may continue with up to 8 letters (Finnish case and derivation endings)."""
    parts = entry.split(" ")
    if i + len(parts) > len(words):
        return 0
    for j, part in enumerate(parts):
        word = words[i + j]
        if part.endswith("*"):
            stem = part[:-1]
            if not (word.startswith(stem) and len(word) - len(stem) <= 8):
                return 0
        elif word != part:
            return 0
    return len(parts)


def spans(table: dict[str, tuple[str, ...]], text: str | None) -> list[tuple[str, str]]:
    """(value, the normalised words of `text` that name it) for each value of `table` named in `text`, in order,
    longest phrase first at each position (so "not started" wins over "started")."""
    words = tokens(text)
    entries = sorted(((e, v) for v, es in table.items() for e in es), key=lambda x: -len(x[0].split(" ")))
    out, i = [], 0
    while i < len(words):
        for entry, value in entries:
            n = _matches(entry, words, i)
            if n:
                out.append((value, " ".join(words[i : i + n])))
                i += n
                break
        else:
            i += 1
    return out


def find(table: dict[str, tuple[str, ...]], text: str | None) -> list[str]:
    """Values of `table` named in `text`, in order (see spans)."""
    return [value for value, _ in spans(table, text)]


# --- statuses and priorities --------------------------------------------------------------------------------------

STATUS: dict[str, tuple[str, ...]] = {
    "not_started": ("not started", "not yet started", "to not started", "back to not started", "aloittamat*",
                    "ei aloitettu", "ei vielä aloitettu"),
    "in_progress": ("in progress", "in-progress", "started", "start", "starting", "underway", "ongoing",
                    "working on it", "reopen", "reopened", "käynnissä", "käynnissä olevaksi", "käynnissäolevaksi",
                    "käynnistetyksi", "aloitetuksi", "aloitettu", "aloita", "aloitan", "työn alla", "kesken",
                    "keskeneräiseksi", "avaa uudelleen"),
    "blocked": ("blocked", "block", "stuck", "on hold", "estetty", "estetyksi", "estettynä", "estä", "estyneeksi",
                "jumissa", "pysähdyksissä"),
    "completed": ("completed", "complete", "done", "finished", "finish", "closed", "valmis", "valmiiksi",
                  "valmiina", "valmistunut", "valmistuneeksi", "tehdyksi", "tehty", "suoritetuksi", "suoritettu"),
}  # fmt: skip
PRIORITY: dict[str, tuple[str, ...]] = {
    "high": ("high", "highest", "urgent", "top", "korkea", "korkeaksi", "korkealle", "korkean", "korkeaa",
             "kiireellinen", "kiireelliseksi", "tärkeä", "tärkeäksi"),
    "normal": ("normal", "medium", "standard", "normaali", "normaaliksi", "normaalille", "normaalin", "tavallinen",
               "tavalliseksi", "keskitaso", "keskitasoiseksi"),
    "low": ("low", "lowest", "matala", "matalaksi", "matalalle", "matalan", "matalaa", "alhainen", "alhaiseksi",
            "pieneksi", "vähäinen", "vähäiseksi"),
}  # fmt: skip
PRIORITY_STEP: dict[str, tuple[str, ...]] = {
    "+1": ("raise", "increase", "higher", "bump up", "nosta*", "korota*", "korkeammaksi"),
    "-1": ("lower", "decrease", "reduce", "laske*", "alenna*", "matalammaksi", "alemmaksi"),
}
PRIORITY_ORDER = ("low", "normal", "high")


def statuses(text: str | None) -> list[str]:
    return list(dict.fromkeys(find(STATUS, text)))


def priorities(text: str | None) -> list[str]:
    return list(dict.fromkeys(find(PRIORITY, text)))


def priority_step(text: str | None) -> int | None:
    """+1 or -1 for "raise"/"lower" words without a level, else None."""
    steps = set(find(PRIORITY_STEP, text))
    return int(steps.pop()) if len(steps) == 1 else None


def stepped(current: str, step: int) -> str | None:
    i = PRIORITY_ORDER.index(current) + step if current in PRIORITY_ORDER else -1
    return PRIORITY_ORDER[i] if 0 <= i < len(PRIORITY_ORDER) else None


# --- yes / no (a draft's question whether to add another task on the same element) --------------------------------

YES_NO: dict[str, tuple[str, ...]] = {
    "yes": (
        "yes",
        "yeah",
        "yep",
        "sure",
        "anyway",
        "another",
        "additional",
        "add it",
        "new one",
        "kyllä",
        "joo",
        "lisätehtävä*",
        "toinen",
        "toisen",
        "uusi tehtävä",
        "uuden tehtävän",
        "lisää se",
    ),
    "no": ("no", "nope", "don't", "do not", "cancel", "ei", "älä", "peruuta", "peru"),
}


def yes_no(text: str | None) -> str | None:
    found = set(find(YES_NO, text))
    return found.pop() if len(found) == 1 else None


# --- quantities ---------------------------------------------------------------------------------------------------

NUMBER_WORDS: dict[str, int] = {}
for _n, _forms in enumerate([
    (), ("one", "a", "an", "single", "yksi", "yhden", "yhtä", "yksi kappale"),
    ("two", "kaksi", "kahden", "kahta", "kaksi kappaletta"), ("three", "kolme", "kolmen", "kolmea"),
    ("four", "neljä", "neljän", "neljää"), ("five", "viisi", "viiden", "viittä"), ("six", "kuusi", "kuuden", "kuutta"),
    ("seven", "seitsemän", "seitsemää"), ("eight", "kahdeksan", "kahdeksaa"), ("nine", "yhdeksän", "yhdeksää"),
    ("ten", "kymmenen", "kymmentä"), ("eleven", "yksitoista"), ("twelve", "dozen", "a dozen", "kaksitoista"),
    ("thirteen", "kolmetoista"), ("fourteen", "neljätoista"), ("fifteen", "viisitoista"), ("sixteen", "kuusitoista"),
    ("seventeen", "seitsemäntoista"), ("eighteen", "kahdeksantoista"), ("nineteen", "yhdeksäntoista"),
    ("twenty", "kaksikymmentä"),
]):  # fmt: skip
    for _f in _forms:
        NUMBER_WORDS[_f] = _n
_NUMBER = re.compile(r"(?<![\w.,-])(\d{1,7}(?:[.,]\d{1,3})?)(?=\s|$|[a-zåäö])")


def quantities(text: str | None) -> list[Decimal]:
    """Numbers in the words: digits ("4", "2,5", "4kpl") or number words ("four", "neljä")."""
    out: list[Decimal] = []
    n = norm(text)
    for m in _NUMBER.finditer(n):
        try:
            out.append(Decimal(m.group(1).replace(",", ".")))
        except InvalidOperation:
            continue
    words = n.split()
    i = 0
    while i < len(words):
        two = " ".join(words[i : i + 2])
        if two in NUMBER_WORDS:
            out.append(Decimal(NUMBER_WORDS[two]))
            i += 2
            continue
        if words[i] in NUMBER_WORDS:
            out.append(Decimal(NUMBER_WORDS[words[i]]))
        i += 1
    return out


# --- dates --------------------------------------------------------------------------------------------------------

MONTHS_EN = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
             "november", "december"]  # fmt: skip
MONTHS_FI = ["tammikuu", "helmikuu", "maaliskuu", "huhtikuu", "toukokuu", "kesäkuu", "heinäkuu", "elokuu", "syyskuu",
             "lokakuu", "marraskuu", "joulukuu"]  # fmt: skip
WEEKDAYS = [("monday", "mon", "maanantai"), ("tuesday", "tue", "tiistai"), ("wednesday", "wed", "keskiviikko"),
            ("thursday", "thu", "torstai"), ("friday", "fri", "perjantai"), ("saturday", "sat", "lauantai"),
            ("sunday", "sun", "sunnuntai")]  # fmt: skip


def _month(word: str) -> int | None:
    for i, name in enumerate(MONTHS_EN):
        if word == name or (len(word) >= 3 and name.startswith(word) and word in (name[:3], name[:4])):
            return i + 1
    for i, stem in enumerate(MONTHS_FI):
        if word.startswith(stem) and len(word) - len(stem) <= 3:  # tammikuuta, tammikuun
            return i + 1
    return None


def _weekday(word: str) -> int | None:
    for i, forms in enumerate(WEEKDAYS):
        if word in forms[:2] or (word.startswith(forms[2]) and len(word) - len(forms[2]) <= 4):
            return i
    return None


def _safe(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _upcoming(month: int, day: int, today: date) -> date | None:
    """A day and month without a year: this year, or next year if that date has passed."""
    d = _safe(today.year, month, day)
    if d is not None and d < today:
        d = _safe(today.year + 1, month, day)
    return d


_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DMY = re.compile(r"(?<![\d.])(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?(?![\d])")
_IN_N = re.compile(r"\bin (?:(\d{1,3}|[a-z]+) )?(day|days|week|weeks)\b|\b(?:(\d{1,3}|[a-zäö]+) )?(päivän|viikon) "
                   r"(?:päästä|kuluttua|sisällä)\b")  # fmt: skip
_SHIFT_EN = re.compile(r"\bby (\d{1,3}|a|one|two|three|four|five|six|seven|eight|nine|ten) (day|days|week|weeks)\b"
                       r"|\b(\d{1,3}|a|one|two|three) (day|days|week|weeks) (later|earlier)\b")  # fmt: skip
_SHIFT_FI = re.compile(r"(?:\b(\d{1,3}|yhdellä|kahdella|kolmella|neljällä|viidellä|kuudella|seitsemällä|"
                       r"kymmenellä) )?\b(päivällä|viikolla)\b")  # fmt: skip
_FI_ADESSIVE = {"yhdellä": 1, "kahdella": 2, "kolmella": 3, "neljällä": 4, "viidellä": 5, "kuudella": 6,
                "seitsemällä": 7, "kymmenellä": 10}  # fmt: skip
_EARLIER = re.compile(r"\b(earlier|forward|sooner|aikaisemmaksi|aiemmaksi|aikaista\w*|aikaisemmin|aiemmin)\b")
_REMOVE = re.compile(r"\b(remove|clear|delete|drop|no|without)\b.{0,20}\bdeadline|\bdeadline\b.{0,10}\b(removed|none)"
                     r"|\bpoista\w*\b.{0,20}\bmääräa(ika|ja)|\bilman määräaikaa|\bei määräaikaa")  # fmt: skip


def _count(word: str) -> int | None:
    if word.isdigit():
        return int(word)
    return NUMBER_WORDS.get(word)


def dates(text: str | None, today: date) -> set[date]:
    """Every date the words name, relative ones counted from today."""
    n = norm(text)
    words = n.split()
    out: set[date] = set()
    for m in _ISO.finditer(n):
        if d := _safe(int(m.group(1)), int(m.group(2)), int(m.group(3))):
            out.add(d)
    for m in _DMY.finditer(n):
        day, month = int(m.group(1)), int(m.group(2))
        d = _safe(int(m.group(3)), month, day) if m.group(3) else _upcoming(month, day, today)
        if d:
            out.add(d)
    for i, w in enumerate(words):
        month = _month(w)
        if month is None:
            continue
        before = words[i - 1].rstrip(".") if i else ""
        before = re.sub(r"(st|nd|rd|th)$", "", before)
        after = re.sub(r"(st|nd|rd|th)$", "", words[i + 1].rstrip(".,")) if i + 1 < len(words) else ""
        year = None
        for k in (i + 1, i + 2):
            if k < len(words) and re.fullmatch(r"\d{4}", words[k].rstrip(".,")):
                year = int(words[k].rstrip(".,"))
        if before == "of" and i >= 2:  # "15th of January"
            before = re.sub(r"(st|nd|rd|th)$", "", words[i - 2].rstrip("."))
        day = int(before) if before.isdigit() else (int(after) if after.isdigit() and len(after) <= 2 else None)
        if day:
            d = _safe(year, month, day) if year else _upcoming(month, day, today)
            if d:
                out.add(d)
    if re.search(r"\b(today|tänään)\b", n):
        out.add(today)
    if re.search(r"\b(day after tomorrow|ylihuomen\w*)\b", n):
        out.add(today + timedelta(days=2))
    elif re.search(r"\b(tomorrow|huomenna|huomiseen|huomiseksi)\b", n):
        out.add(today + timedelta(days=1))
    for m in _IN_N.finditer(n):
        count = _count(m.group(1) or m.group(3) or "") or 1  # "in a week", "viikon päästä"
        unit = m.group(2) or m.group(4) or ""
        out.add(today + timedelta(days=count * (7 if unit.startswith(("week", "viiko")) else 1)))
    if re.search(r"\b(end of (the |this )?month|kuun loppuun|kuukauden loppuun)\b", n):
        out.add(date(today.year, today.month, calendar.monthrange(today.year, today.month)[1]))
    for w in words:
        wd = _weekday(w)
        if wd is not None:
            ahead = (wd - today.weekday()) % 7 or 7
            out.add(today + timedelta(days=ahead))
    return out


def shift_days(text: str | None) -> int | None:
    """A move of the current deadline ("by a week", "2 days later", "viikolla", "kahdella päivällä"), signed."""
    n = norm(text)
    days = None
    if m := _SHIFT_EN.search(n):
        count = m.group(1) or m.group(3)
        unit = m.group(2) or m.group(4)
        c = 1 if count in ("a", "one") else _count(count)
        if c is not None:
            days = c * (7 if unit.startswith("week") else 1)
            if m.group(5) == "earlier":
                days = -days
    elif m := _SHIFT_FI.search(n):
        c = 1 if not m.group(1) else (_FI_ADESSIVE.get(m.group(1)) or _count(m.group(1)))
        if c is not None:
            days = c * (7 if m.group(2) == "viikolla" else 1)
    if days is not None and _EARLIER.search(n) and days > 0:
        days = -days
    return days


def removes_deadline(text: str | None) -> bool:
    return bool(_REMOVE.search(norm(text)))


UNASSIGN = re.compile(r"\b(unassign\w*|nobody|no one|no assignee|remove the assignee|poista\w* (vastuuhenkilö|"
                      r"tekijä)\w*|ei vastuuhenkilöä|ei kenellekään)\b")  # fmt: skip


def unassigns(text: str | None) -> bool:
    return bool(UNASSIGN.search(norm(text)))

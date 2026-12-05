"""Search words for the assistant's text filters (CP3): word matching and a small Finnish-English alias list.

The project's material, element and task names are in English, while Finnish questions lead the model to search
with Finnish words ("saranat"), which found nothing in CP2 and was then reported as "not in the data". This module
turns a search text into word groups:

- every word of the query must match (AND), in any order;
- a word matches if the text contains it or, for a known Finnish word form, one of its English aliases (OR);
- exact identifiers are never translated or split: product codes (HINGE-EI30), element marks (G-01), GlobalIds and
  usernames (demo.installer) stay one word, unchanged.

It only narrows a query that already runs inside the user's authorized scope (the callers filter an authorized
queryset or list), so it cannot widen what anyone sees. It is a controlled alias list for common construction terms,
not a translation system: unknown Finnish words are searched as they are. No native-speaker review has been done.
"""

from __future__ import annotations

import re

# (Finnish stems or exact forms, English aliases). A stem matches a word that starts with it and continues with at
# most MAX_SUFFIX letters (Finnish case and plural endings); entries with exact=True match only the listed forms
# (short words whose stems would match unrelated words). Longest stems are tried first ("kaapelihyll" before
# "kaapel", "pistorasi" before "rasi").
MAX_SUFFIX = 6
_ALIASES: list[tuple[tuple[str, ...], tuple[str, ...], bool]] = [
    (("ovi", "ovet", "oven", "ovea", "ovia", "ovien", "oviin", "oveen", "ovessa", "ovelle", "ovissa"), ("door",), True),
    (("palo",), ("fire",), True),
    (("palokatkotehtäv", "palokatko"), ("fire-stop",), False),  # CP3 dev cp3-30: "palokatkotehtävä" found nothing
    (("ikkun",), ("window",), False),
    (("saran",), ("hinge",), False),
    (("ovenpainik", "painik", "ovenkahv", "kahv"), ("handle",), False),
    (("pistorasi",), ("socket", "outlet"), False),
    (("kaapelihyll", "kaapelikanav"), ("cable tray", "tray"), False),
    (("kaapel",), ("cable",), False),
    (("jakokesku", "sähkökesku", "keskukse", "keskus"), ("distribution board",), False),
    (("valaisi", "valaisim", "kattovalaisi", "kattovalaisim"), ("light",), False),
    (("kytkin", "kytkim"), ("switch",), False),
    (("kojerasi", "upporasi"), ("back box", "box"), False),
    (("pesualla", "pesualtaa"), ("washbasin",), False),
    (("tuloilmalait", "tuloilmaventtiil"), ("air terminal", "diffuser"), False),
    (("seinä", "seini", "väliseinä"), ("wall",), False),
    (("pilar",), ("column",), False),
    (("karm", "kehy", "ovikarm"), ("frame",), False),
    (("toimitu", "toimituks"), ("delivery",), False),
    (("varau", "varaukse"), ("reservation",), False),
]
_STEMS = sorted(((s, en) for forms, en, exact in _ALIASES if not exact for s in forms), key=lambda x: -len(x[0]))
_EXACT = {form: en for forms, en, exact in _ALIASES if exact for form in forms}
_IDENTIFIER = re.compile(r"[0-9$_.@]|^[A-Z0-9]{2,}(-[A-Z0-9]+)+$")  # codes, marks, GlobalIds, usernames
_FI_WORD = re.compile(r"^[a-zåäö]+$")
STOPWORDS = {"the", "a", "an", "of", "for", "and", "or", "in", "on", "with", "to", "is", "are", "any", "there",
             "ja", "tai", "onko", "ovatko", "mikä", "mitkä", "mitä", "missä", "kuinka", "paljon", "ei",
             "varastossa", "meillä"}  # fmt: skip
MAX_WORDS = 6


def aliases(word: str) -> tuple[str, ...]:
    """English aliases of one lower-case Finnish word form, or () if it is not in the list."""
    if word in _EXACT:
        return _EXACT[word]
    if not _FI_WORD.match(word):
        return ()
    for stem, en in _STEMS:
        if word.startswith(stem) and len(word) - len(stem) <= MAX_SUFFIX:
            return en
    return ()


def _words(query: str) -> list[str]:
    out = []
    for token in query.split():
        token = token.strip(",;:!?()\"'")
        if not token:
            continue
        if _IDENTIFIER.search(token):  # an identifier: one word, unchanged
            out.append(token)
        else:  # Finnish compounds are often hyphenated (palo-ovien): each part is a word
            out += [p for p in token.split("-") if p]
    return [w for w in out if w.lower() not in STOPWORDS][:MAX_WORDS]


def word_groups(query: str) -> list[tuple[str, ...]]:
    """[(word, alias, ...), ...]: each group must match (any of its alternatives, case-insensitively)."""
    groups = []
    for word in _words(query):
        lower = word.lower()
        groups.append((word, *[a for a in aliases(lower) if a != lower]))
    return groups


def interpreted(groups: list[tuple[str, ...]]) -> list[str] | None:
    """How the query was read, for the tool result, when an alias was used ("saranat → hinge"); else None."""
    used = [f"{g[0]} → {' / '.join(g[1:])}" for g in groups if len(g) > 1]
    return used or None


def matches(groups: list[tuple[str, ...]], *texts: str | None) -> bool:
    """Every group has an alternative contained in one of the texts (for lists already filtered by authorization)."""
    hay = " ".join(t for t in texts if t).lower()
    return all(any(alt.lower() in hay for alt in g) for g in groups)


def q_filter(groups: list[tuple[str, ...]], *fields: str):
    """The same rule as a Django Q over the given text fields (icontains)."""
    from django.db.models import Q

    combined = Q()
    for g in groups:
        any_alt = Q()
        for alt in g:
            for f in fields:
                any_alt |= Q(**{f"{f}__icontains": alt})
        combined &= any_alt
    return combined

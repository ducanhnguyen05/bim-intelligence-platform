"""Document search (ADR-007, S5): PostgreSQL full text over the pages of current, published, permitted revisions only.

Every request starts from policy.authorised_pages() for the caller as they are now; nothing is cached. A word matches
in any of three ways, so that Finnish inflections, English words and equipment codes all work without a model:
- as a prefix of the word as written (simple configuration): `suodat` finds `suodattimen`;
- as a prefix of its Finnish stem and as its English stem: `huolto` finds `huoltoväli`, `filters` finds `filter`;
- as a code, letters and digits only: `AHU-01`, `ahu01` and `AHU 01`... find `AHU-01` (the page's extracted codes).
All words must match (AND). Limits: compound words are not split (searching `väli` does not find `huoltoväli`), and a
stem can differ between inflected forms (Finnish consonant gradation): this is lexical search, not semantic.

Metadata hits are returned separately: documents whose title, issuer, references or visible link labels contain every
word, so a scanned document without text can still be found by its name. A technician's link labels are only the
links they may see.

The query is never parsed from user text: words are reduced to lexemes by PostgreSQL itself (ts_lexize), quoted, and
cast to tsquery.
"""

from __future__ import annotations

import re
import unicodedata

from django.db import connection
from django.db.models import BooleanField, F, FloatField, Q
from django.db.models.expressions import RawSQL

from . import policy
from .models import Document, DocumentPage

MAX_QUERY = 200
MAX_WORDS = 12
PAGE_SIZE = 20
MAX_PAGE = 50
START, STOP = "\ue000", "\ue001"  # snippet markers; removed from page text during extraction
HEADLINE = (
    f'StartSel={START}, StopSel={STOP}, MaxWords=30, MinWords=12, ShortWord=2, MaxFragments=2, FragmentDelimiter=" … "'  # noqa: E501
)
WORD = re.compile(r"[^\W_]+")
CONTROL = re.compile(r"[\x00-\x1f\x7f\ue000\ue001]")


class QueryError(ValueError):
    pass


def words(q: str) -> list[str]:
    q = CONTROL.sub(" ", unicodedata.normalize("NFC", q or "")).strip()
    if not q:
        raise QueryError("Type something to search for.")
    if len(q) > MAX_QUERY:
        raise QueryError(f"At most {MAX_QUERY} characters.")
    tokens = [t for t in q.split() if WORD.search(t)][:MAX_WORDS]
    if not tokens:
        raise QueryError("Search for words or codes.")
    return tokens


def _quote(lexeme: str) -> str:
    return "'" + lexeme.replace("\\", "\\\\").replace("'", "''") + "'"


def _stems(parts: list[str]) -> dict[str, tuple[str | None, str | None]]:
    """Finnish and English stems of each part, by PostgreSQL's own snowball dictionaries (None for a stop word)."""
    if not parts:
        return {}
    with connection.cursor() as cur:
        cur.execute(
            "SELECT p, (ts_lexize('finnish_stem', p))[1], (ts_lexize('english_stem', p))[1] FROM unnest(%s::text[]) p",
            [parts],
        )
        return {p: (fi, en) for p, fi, en in cur.fetchall()}


def build_query(tokens: list[str]) -> str:
    """A tsquery text: every token must match; a token matches as a code, or every one of its word parts matches."""
    split = [[p.lower() for p in WORD.findall(t)] for t in tokens]
    stems = _stems(sorted({p for parts in split for p in parts}))
    terms = []
    for parts in split:
        alternatives = []
        joined = "".join(parts)
        if any(c.isdigit() for c in joined) and any(c.isalpha() for c in joined):
            alternatives.append(_quote(joined) + ":*A")  # codes carry weight A
        words_q = []
        for p in parts:
            fi, en = stems.get(p, (None, None))
            alts = [_quote(p) + ":*"]
            if fi and fi != p:
                alts.append(_quote(fi) + ":*")
            if en and en not in (p, fi):
                alts.append(_quote(en))
            words_q.append("(" + " | ".join(alts) + ")")
        alternatives.append("(" + " & ".join(words_q) + ")")
        terms.append("(" + " | ".join(alternatives) + ")")
    return " & ".join(terms)


def headline_query(tokens: list[str]) -> str:
    """The words to mark in snippets: any of them, as written or stemmed. The page was found by build_query (every
    token); marking needs only one word, because a code typed without its punctuation ("AHU01") never matches the
    simple configuration's tokens ("ahu", "01") and would otherwise leave the whole snippet unmarked."""
    split = [[p.lower() for p in WORD.findall(t)] for t in tokens]
    stems = _stems(sorted({p for parts in split for p in parts}))
    alts: list[str] = []
    for p in sorted({p for parts in split for p in parts}):
        fi, en = stems.get(p, (None, None))
        for form in dict.fromkeys(x for x in (p, fi, en) if x):
            alts.append(_quote(form) + ":*")
    return " | ".join(alts)


def _visible_docs(user, project, role, filters: dict):
    docs = policy.documents(user, project, role).filter(status=Document.Status.ACTIVE, current_revision__isnull=False)
    for f in ("category", "language", "system_tag"):
        if filters.get(f):
            docs = docs.filter(**{f: filters[f]})
    if filters.get("asset"):
        from service.models import ServiceAsset

        type_id = ServiceAsset.objects.filter(pk=filters["asset"], project=project).values("equipment_type_id")
        reach = policy.links(user, project, role).filter(
            Q(asset_id=filters["asset"]) | Q(equipment_type_id__in=type_id)
        )
        docs = docs.filter(pk__in=reach.values("document_id"))
    return docs


def metadata_hits(user, project, role, tokens: list[str], docs) -> list[Document]:
    """Documents whose own fields or visible link labels contain every token (case-insensitive), at most 20."""
    links = policy.links(user, project, role)
    for t in tokens:
        label = links.filter(
            Q(equipment_type__code__icontains=t) | Q(equipment_type__name__icontains=t)
            | Q(asset__code__icontains=t) | Q(asset__name__icontains=t) | Q(work_order__title__icontains=t)
        )  # fmt: skip
        docs = docs.filter(
            Q(title__icontains=t) | Q(issuer__icontains=t)
            | Q(current_revision__original_title__icontains=t)
            | Q(current_revision__original_reference__icontains=t)
            | Q(pk__in=label.values("document_id"))
        )  # fmt: skip
    return list(docs.select_related("current_revision").order_by("title", "pk")[:20])


def search(user, project, role: str, q: str, page: int = 1, filters: dict | None = None) -> dict:
    tokens = words(q)
    if not 1 <= page <= MAX_PAGE:
        raise QueryError(f"Page must be between 1 and {MAX_PAGE}.")
    query = build_query(tokens)
    docs = _visible_docs(user, project, role, filters or {})
    pages = (
        DocumentPage.objects.filter(revision_id__in=docs.values("current_revision_id"))
        .alias(hit=RawSQL("document_page.tsv @@ %s::tsquery", [query], output_field=BooleanField()))
        .filter(hit=True)
        .annotate(rank=RawSQL("ts_rank_cd(document_page.tsv, %s::tsquery)", [query], output_field=FloatField()))
    )
    total = pages.count()
    start = (page - 1) * PAGE_SIZE
    rows = list(
        pages.annotate(doc_title=F("revision__document__title"))
        .order_by("-rank", "doc_title", "revision_id", "page_number")
        .select_related("revision__document")[start : start + PAGE_SIZE]
    )
    snippets = _snippets([r.pk for r in rows], headline_query(tokens))
    return {
        "query": " ".join(tokens),
        "count": total,
        "page": page,
        "page_size": PAGE_SIZE,
        "has_more": start + PAGE_SIZE < total and page < MAX_PAGE,
        "results": [
            {
                "document": str(r.revision.document_id),
                "title": r.revision.document.title,
                "category": r.revision.document.category,
                "revision": str(r.revision_id),
                "revision_number": r.revision.number,
                "page": r.page_number,
                "label": r.label,
                "quality": r.quality,
                "snippet": snippets.get(r.pk, ""),
            }
            for r in rows
        ],
        "documents": [
            {"id": str(d.pk), "title": d.title, "category": d.category, "revision": str(d.current_revision_id)}
            for d in (metadata_hits(user, project, role, tokens, docs) if page == 1 else [])
        ],
        "markers": [START, STOP],
    }


def _snippets(page_ids: list[int], query: str) -> dict[int, str]:
    """Highlighted excerpts. The simple configuration marks prefix matches of the words as written."""
    if not page_ids:
        return {}
    with connection.cursor() as cur:
        cur.execute(
            "SELECT id, ts_headline('simple', text, %s::tsquery, %s) FROM document_page WHERE id = ANY(%s)",
            [query, HEADLINE, page_ids],
        )
        return dict(cur.fetchall())

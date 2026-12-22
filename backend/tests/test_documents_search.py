"""CP3.1 S5: full-text search over current, published, permitted pages only."""

from __future__ import annotations

import pytest

from documents import search, services
from documents import synthetic as pdfs

from .document_helpers import META, extract_all, latest, new_document, published, upload_revision


def hits(s, who, q, **params):
    query = "&".join(f"{k}={v}" for k, v in params.items())
    r = s.get(who, f"/api/projects/{s.project.pk}/documents/search/?q={q}&{query}")
    assert r.status_code == 200, r.content
    return r.json()


@pytest.fixture
def library(dv):
    dv.manual = published(dv)
    dv.warranty = published(
        dv,
        pdfs.warranty("AHU-H1", "2026-01-01", "2028-12-31"),
        META | {"title": "AHU-H1 warranty", "category": "warranty", "audience": "managers"},
    )
    return dv


@pytest.mark.parametrize(
    "q, page",
    [
        ("Tuloilmasuodattimen", 3),  # exact Finnish word
        ("tuloilmasuodatin", 3),  # another inflection: the Finnish stem as a prefix
        ("huoltotaulukko", 3),
        ("painehäv", 3),  # a prefix as written
        ("F7-592x592-H1", 3),  # a code as printed
        ("f7592x592h1", 3),  # the same code without punctuation
        ("FAN-EC-450", 3),
        ("filters", 2),  # English stem: "filters" finds "filter"
        ("jännitteettömäksi", 2),
        ("troubleshooting", 4),
    ],
)
def test_finnish_english_words_and_codes_find_the_right_page(library, q, page):
    body = hits(library, "fiona", q)
    assert body["count"] >= 1
    first = body["results"][0]
    assert (first["document"], first["page"]) == (str(library.manual.pk), page), body["results"]


def test_every_word_must_match(library):
    assert hits(library, "fiona", "suodatin fan")["count"] == 1
    assert hits(library, "fiona", "suodatin xylophone")["count"] == 0


def test_results_carry_labels_and_highlighted_snippets(library):
    body = hits(library, "fiona", "Troubleshooting")
    r = body["results"][0]
    start, stop = body["markers"]
    assert r["label"] == "3"  # the printed page label, not the physical page number
    assert f"{start}Troubleshooting{stop}" in r["snippet"]


def test_snippets_mark_the_words_even_when_a_code_is_typed_without_punctuation(library):
    # "FAN-EC-450" written as "fanec450" finds the page as a code, but cannot be marked in the text as printed: the
    # other word is marked anyway (a snippet without any mark looked like an unrelated page).
    body = hits(library, "fiona", "fanec450 huoltotaulukko")
    assert body["count"] >= 1
    start, stop = body["markers"]
    assert all(start in r["snippet"] and stop in r["snippet"] for r in body["results"]), body["results"]
    body = hits(library, "fiona", "FAN-EC-450")
    assert any(f"{start}FAN{stop}" in r["snippet"] for r in body["results"]), body["results"]


def test_a_technician_searches_only_documents_for_their_work(library):
    assert hits(library, "tess", "suodatin")["count"] == 0  # no order yet
    library.order()
    assert hits(library, "tess", "suodatin")["count"] == 1
    assert hits(library, "tess", "Takuuaika")["count"] == 0  # the warranty is for managers
    assert hits(library, "fiona", "Takuuaika")["count"] == 1
    assert hits(library, "theo", "suodatin")["count"] == 0


def test_only_the_current_revision_is_searched(library):
    doc = library.manual
    upload_revision(library, doc, body=pdfs.manual(revision="C", unit="AHU-H9"))
    extract_all()
    assert hits(library, "fiona", "AHU-H9")["count"] == 0  # a draft is not searchable
    rev = latest(doc)
    services.publish(library.fiona, rev.pk, rev.row_version, applies=True, same_product=True)
    found = hits(library, "fiona", "AHU-H9")
    assert found["count"] >= 1 and {r["revision"] for r in found["results"]} == {str(rev.pk)}
    doc.refresh_from_db()
    services.withdraw(library.fiona, doc.pk, doc.row_version, "Recalled")
    assert hits(library, "fiona", "AHU-H9")["count"] == 0


def test_a_scanned_document_is_found_by_its_title_not_its_pages(dv):
    doc = published(dv, pdfs.scanned(), META | {"title": "Signed handover scan"})
    body = hits(dv, "fiona", "handover")
    assert body["count"] == 0
    assert [d["id"] for d in body["documents"]] == [str(doc.pk)]


def test_metadata_hits_use_only_links_the_caller_can_see(library):
    library.order()
    other = library.register(gid=__import__("tests.ifc_edits", fromlist=["COLUMN"]).COLUMN, code="C-77", name="Col")
    doc = library.manual
    services.add_link(
        library.fiona, doc.pk, doc.row_version, {"kind": "asset", "id": str(other.pk)}, applies=True, reason="Same"
    )
    assert [d["id"] for d in hits(library, "fiona", "C-77")["documents"]] == [str(doc.pk)]
    assert hits(library, "tess", "C-77")["documents"] == []  # tess cannot see the link to C-77


def test_filters_narrow_by_category_and_asset(library):
    assert hits(library, "fiona", "AHU-H1", category="warranty")["count"] == 1
    assert hits(library, "fiona", "AHU-H1", asset=library.asset.pk)["count"] >= 2
    r = library.get("fiona", f"/api/projects/{library.project.pk}/documents/search/?q=x&category=poem")
    assert r.status_code == 400


@pytest.mark.parametrize(
    "q",
    ["'", "\\", "a & b | !c", "x:* <-> y", "'); DROP TABLE document_page; --", "ä" * 64, "*", "(((", "a:A", "null\x00"],
)
def test_query_syntax_from_users_is_never_interpreted(library, q):
    from urllib.parse import quote

    r = library.get("fiona", f"/api/projects/{library.project.pk}/documents/search/?q={quote(q)}")
    assert r.status_code in (200, 400)


def test_empty_long_and_paged_queries(library):
    url = f"/api/projects/{library.project.pk}/documents/search/"
    assert library.get("fiona", url + "?q=").status_code == 400
    assert library.get("fiona", url + "?q=" + "a" * 201).status_code == 400
    assert library.get("fiona", url + "?q=a&page=0").status_code == 400
    assert library.get("fiona", url + "?q=a&page=51").status_code == 400


def test_paging_is_stable(dv):
    for i in range(3):
        published(dv, pdfs.many_pages(10, text="Pump maintenance step {n}"), META | {"title": f"Pump {i}"})
    first = hits(dv, "fiona", "pump")
    assert first["count"] == 30 and first["has_more"] is True
    second = hits(dv, "fiona", "pump", page=2)
    keys = [(r["revision"], r["page"]) for r in first["results"] + second["results"]]
    assert len(set(keys)) == 30


def test_build_query_quotes_every_lexeme(db):
    q = search.build_query(["AHU-01", "o'clock"])
    assert "'ahu01':*A" in q
    assert "'o':*" in q and "'clock':*" in q


def test_a_draft_upload_is_never_found(dv):
    new_document(dv, meta=META | {"title": "Draft only"})
    extract_all()
    body = hits(dv, "fiona", "suodatin")
    assert body["count"] == 0 and body["documents"] == []

"""CP3.1: verified equipment types and the asset's primary warranty with its evidence (CP3-D8)."""

from __future__ import annotations

import pytest

from documents import services
from documents import synthetic as pdfs
from documents.models import DocumentEvent
from service.models import ServiceEvent

from .document_helpers import META, extract_all, latest, published, upload_revision

WARRANTY = META | {"title": "W-1 warranty certificate", "category": "warranty", "audience": "managers"}
TYPE = {"code": "ahu-h", "name": "Air handling unit", "manufacturer": "Harbour Synthetic", "model_designation": "H 1"}


def certificate(dv):
    return published(dv, pdfs.warranty("W-1", "2026-01-01", "2028-12-31"), WARRANTY)


def set_warranty(dv, who="fiona", **fields):
    dv.asset.refresh_from_db()
    return dv.post(who, f"/api/assets/{dv.asset.pk}/warranty/", {"row_version": dv.asset.row_version} | fields)


def test_types_are_created_and_edited_by_managers_with_unique_codes(dv):
    url = f"/api/projects/{dv.project.pk}/equipment-types/"
    r = dv.post("fiona", url, TYPE)
    assert r.status_code == 201, r.content
    t = r.json()
    assert (t["code"], t["assets"], t["documents"]) == ("AHU-H", 0, 0)
    r = dv.post("frank", url, TYPE | {"name": "Other"})
    assert (r.status_code, r.json()["code"]) == (409, "code_exists")
    assert dv.post("tess", url, TYPE | {"code": "X"}).status_code == 403
    assert dv.post("fiona", url, TYPE | {"manufacturer": ""}).status_code == 400
    r = dv.patch("fiona", f"/api/equipment-types/{t['id']}/", {"row_version": t["row_version"], "notes": "Roof"})
    assert r.json()["notes"] == "Roof"
    kinds = list(DocumentEvent.objects.filter(equipment_type_id=t["id"]).values_list("kind", flat=True))
    assert sorted(kinds) == ["type_created", "type_edited"]


def test_a_type_is_assigned_by_a_person_and_a_mismatch_must_be_confirmed(dv):
    t = services.create_type(dv.fiona, dv.project.pk, TYPE)
    dv.asset.refresh_from_db()
    from service.models import ServiceAsset

    ServiceAsset.objects.filter(pk=dv.asset.pk).update(manufacturer="Other Maker Oy")
    dv.asset.refresh_from_db()
    url = f"/api/assets/{dv.asset.pk}/equipment-type/"
    r = dv.post("fiona", url, {"row_version": dv.asset.row_version, "equipment_type": str(t.pk)})
    assert (r.status_code, r.json()["code"]) == (409, "type_mismatch")
    assert "manufacturer" in r.json()["detail"]
    r = dv.post(
        "fiona",
        url,
        {
            "row_version": dv.asset.row_version,
            "equipment_type": str(t.pk),
            "confirm_mismatch": True,
            "reason": "Rebadged unit",
        },
    )
    assert r.status_code == 200
    assert r.json()["equipment_type"]["code"] == "AHU-H"
    event = ServiceEvent.objects.filter(asset=dv.asset).order_by("-pk").first()
    assert event.changes["equipment_type"][1]["code"] == "AHU-H" and event.comment == "Rebadged unit"
    assert dv.post("tess", url, {"row_version": 99, "equipment_type": None}).status_code in (403, 404)


def test_the_warranty_source_must_be_the_current_certificate_linked_to_the_asset(dv):
    manual = published(dv)
    cert = certificate(dv)
    r = set_warranty(dv, source_revision_id=str(manual.current_revision_id))
    assert (r.status_code, r.json()["code"]) == (400, "invalid_source")
    r = set_warranty(dv, source_revision_id="not-a-uuid")
    assert (r.status_code, r.json()["code"]) == (400, "invalid_source")
    r = set_warranty(dv, warranty_from="2026-01-01", warranty_until="2025-12-31")
    assert (r.status_code, r.json()["code"]) == (400, "warranty_dates")
    r = set_warranty(
        dv,
        warranty_from="2026-01-01",
        warranty_until="2028-12-31",
        warranty_issuer="Harbour Synthetic Equipment Co.",
        warranty_contact="service@example.test",
        source_revision_id=str(cert.current_revision_id),
        reason="From the certificate",
    )
    assert r.status_code == 200, r.content
    a = r.json()
    assert (a["warranty_from"], a["warranty_until"]) == ("2026-01-01", "2028-12-31")
    assert a["warranty_source"]["revision"] == str(cert.current_revision_id)
    assert a["warranty_evidence"] == {"state": "current", "reasons": []}


@pytest.mark.parametrize("ending", ["supersede", "withdraw", "unlink"])
def test_ending_the_certificate_flags_the_warranty_for_review_without_moving_it(dv, ending):
    cert = certificate(dv)
    source = cert.current_revision_id
    set_warranty(dv, warranty_until="2028-12-31", source_revision_id=str(source))
    if ending == "supersede":
        upload_revision(dv, cert, body=pdfs.warranty("W-1", "2026-01-01", "2029-12-31"))
        extract_all()
        rev = latest(cert)
        services.publish(dv.fiona, rev.pk, rev.row_version, applies=True, same_product=True)
    elif ending == "withdraw":
        services.withdraw(dv.fiona, cert.pk, cert.row_version, "Wrong certificate")
    else:
        services.add_link(dv.fiona, cert.pk, cert.row_version, {"kind": "project"}, applies=True, reason="Site-wide")
        cert.refresh_from_db()
        link = cert.links.get(asset=dv.asset)
        services.remove_link(dv.fiona, link.pk, cert.row_version, "Not this asset")
    a = dv.get("fiona", f"/api/assets/{dv.asset.pk}/").json()
    expected = {"supersede": "superseded", "withdraw": "withdrawn", "unlink": "unlinked"}[ending]
    assert a["warranty_evidence"]["state"] == "needs_review"
    assert expected in a["warranty_evidence"]["reasons"]
    assert a["warranty_source"]["revision"] == str(source)  # the pointer is kept, never moved
    assert a["warranty_until"] == "2028-12-31"


def test_technicians_see_dates_and_type_but_not_issuer_contact_or_source(dv):
    cert = certificate(dv)
    set_warranty(
        dv,
        warranty_from="2026-01-01",
        warranty_until="2028-12-31",
        warranty_contact="+358 40 000 0000",
        source_revision_id=str(cert.current_revision_id),
    )
    dv.order()
    a = dv.get("tess", f"/api/assets/{dv.asset.pk}/").json()
    assert (a["warranty_from"], a["warranty_until"], a["equipment_type"]) == ("2026-01-01", "2028-12-31", None)
    for hidden in ("warranty_issuer", "warranty_contact", "warranty_source", "warranty_evidence"):
        assert hidden not in a


def test_a_documents_used_as_warranty_evidence_are_listed_on_the_document(dv):
    cert = certificate(dv)
    set_warranty(dv, source_revision_id=str(cert.current_revision_id))
    body = dv.get("fiona", f"/api/documents/{cert.pk}/").json()
    assert [w["code"] for w in body["warranty_of"]] == ["W-1"]


def test_replacing_an_asset_never_carries_its_type_or_warranty_evidence_over(dv):
    cert = certificate(dv)
    t = services.create_type(dv.fiona, dv.project.pk, TYPE)
    dv.asset.refresh_from_db()
    r = dv.post(
        "fiona",
        f"/api/assets/{dv.asset.pk}/equipment-type/",
        {"row_version": dv.asset.row_version, "equipment_type": str(t.pk)},
    )
    assert r.status_code == 200, r.content
    source = str(cert.current_revision_id)
    r = set_warranty(dv, warranty_from="2026-01-01", warranty_until="2028-12-31", warranty_contact="x@example.test",
                     warranty_issuer="Harbour Synthetic", source_revision_id=source)  # fmt: skip
    assert r.status_code == 200, r.content
    dv.asset.refresh_from_db()
    r = dv.post("fiona", f"/api/assets/{dv.asset.pk}/replace/",
                {"row_version": dv.asset.row_version, "reason": "Exchanged", "code": "W-2", "name": "New unit",
                 "warranty_source": str(cert.current_revision_id), "equipment_type": str(t.pk)})  # fmt: skip
    assert r.status_code == 201, r.content
    new = r.json()
    assert new["equipment_type"] is None and new["warranty_source"] is None
    assert (new["warranty_from"], new["warranty_until"], new["warranty_issuer"], new["warranty_contact"]) == (
        None,
        None,
        "",
        "",
    )
    old = dv.get("fiona", f"/api/assets/{dv.asset.pk}/").json()
    assert old["status"] == "retired" and old["warranty_source"]["revision"] == str(cert.current_revision_id)
    assert old["equipment_type"]["code"] == "AHU-H"

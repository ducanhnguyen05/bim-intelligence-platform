"""CP3.1 S7: the opt-in synthetic Harbour documents (seed_harbour_documents)."""

from __future__ import annotations

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client

from documents.models import Document, DocumentRevision, EquipmentType
from projects.models import Project
from service.models import ServiceAsset

from .test_harbour_demo import seeded  # noqa: F401 - fixture


@pytest.fixture
def documents(seeded, settings):  # noqa: F811
    settings.DOCUMENT_MIN_FREE_STORAGE_BYTES = 0
    call_command("seed_harbour_documents")
    return Project.objects.get(name="Harbour Workshop (demo)")


@pytest.mark.django_db
def test_it_refuses_unless_allowed_and_without_the_harbour_project(monkeypatch):
    monkeypatch.delenv("ALLOW_DEMO_DATA", raising=False)
    with pytest.raises(CommandError, match="ALLOW_DEMO_DATA"):
        call_command("seed_harbour_documents")
    monkeypatch.setenv("ALLOW_DEMO_DATA", "true")
    with pytest.raises(CommandError, match="seed_harbour_demo first"):
        call_command("seed_harbour_documents")


@pytest.mark.django_db
def test_the_seed_shows_every_library_state_and_stays_synthetic(documents, capsys):
    p = documents
    assert p.data_provenance == "synthetic_demo" and p.ai_mode == "disabled"
    assert EquipmentType.objects.filter(project=p).count() == 2
    docs = {d.title: d for d in Document.objects.filter(project=p)}
    assert len(docs) == 6
    manual = docs["Air handling unit AHU-01: operation and maintenance"]
    states = sorted(manual.revisions.values_list("number", "review_state"))
    assert states == [(1, "superseded"), (2, "published")]
    revs = DocumentRevision.objects.filter(project=p)
    assert sorted(revs.values_list("extraction_state", flat=True)) == sorted(
        ["ready", "ready", "ready", "ready", "no_text", "ready", "unsupported"]
    )
    assert revs.filter(review_state="in_review").count() == 1
    ahu = ServiceAsset.objects.get(project=p, code="AHU-01")
    assert str(ahu.warranty_until) == "2029-02-28" and ahu.warranty_source.document.category == "warranty"
    assert ServiceAsset.objects.filter(project=p, equipment_type__code="EXIT-DEMO").count() == 2
    capsys.readouterr()
    call_command("seed_harbour_documents")
    assert "nothing changed" in capsys.readouterr().out
    assert Document.objects.filter(project=p).count() == 6
    with pytest.raises(CommandError, match="never deleted"):
        call_command("seed_harbour_demo", "--remove")


@pytest.mark.django_db
def test_harbour_technicians_see_only_documents_for_their_work(documents):
    from django.contrib.auth import get_user_model

    def search(username, q):
        c = Client()
        c.force_login(get_user_model().objects.get(username=username))
        return c.get(f"/api/projects/{documents.pk}/documents/search/?q={q}").json()

    assert search("harbour.facility", "suodatin")["count"] >= 1
    assert search("harbour.facility", "Takuuaika")["count"] == 1
    for tech in ("harbour.technician-a", "harbour.technician-b"):
        assert search(tech, "Takuuaika")["count"] == 0  # the warranty is for managers
    c = Client()
    c.force_login(get_user_model().objects.get(username="harbour.site-manager"))
    assert c.get(f"/api/projects/{documents.pk}/documents/").status_code == 403


@pytest.mark.django_db
def test_the_seed_waits_for_a_revision_a_running_worker_took(seeded, settings, monkeypatch):  # noqa: F811
    """With the worker running (as during a live rollout), it may claim a seed revision first: the seed waits."""
    from documents import extraction
    from documents.management.commands import seed_harbour_documents as seed

    settings.DOCUMENT_MIN_FREE_STORAGE_BYTES = 0
    real_run_next, taken = extraction.run_next, []

    def worker_first():
        if not taken:  # the other worker claims the first revision and is still reading it
            taken.append(extraction.claim())
            return False
        return real_run_next()

    def sleep(_seconds):
        if taken and taken[0] is not None and len(taken) == 1:  # ... and finishes it meanwhile
            extraction.run(DocumentRevision.objects.select_related("blob").get(pk=taken[0].pk))
            taken.append(None)

    monkeypatch.setattr(extraction, "run_next", worker_first)
    monkeypatch.setattr(seed.time, "sleep", sleep)
    call_command("seed_harbour_documents")
    assert taken[0] is not None and len(taken) == 2
    p = Project.objects.get(name="Harbour Workshop (demo)")
    assert Document.objects.filter(project=p).count() == 6
    assert not DocumentRevision.objects.filter(project=p, extraction_state__in=["queued", "running"]).exists()


@pytest.mark.django_db
def test_a_half_seeded_project_is_reported_not_passed_over(documents, monkeypatch):
    from documents.management.commands import seed_harbour_documents as seed

    monkeypatch.setattr(seed, "TITLES", seed.TITLES | {"A document the run never reached"})
    with pytest.raises(CommandError, match="only part of its documents"):
        call_command("seed_harbour_documents")
    assert Document.objects.filter(project=documents).count() == 6

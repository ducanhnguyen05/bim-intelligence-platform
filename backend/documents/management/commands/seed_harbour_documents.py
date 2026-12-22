"""Optional demonstration documents for v0.6.0 CP3.1 in the "Harbour Workshop (demo)" project (seed_harbour_demo).

Every PDF is generated here (documents/synthetic.py): original, fictitious text, no real manual, product or company.
It adds two verified equipment types, six documents in the states the library shows (published with history,
warranty evidence, a scan without text, one in review, one unsupported), and the primary warranty of AHU-01, all
through the same services as the API, by harbour.facility. Extraction runs here, in the same limited child process
the worker uses. The assistant stays disabled; the project stays synthetic (trusted seed).

It refuses unless ALLOW_DEMO_DATA=true is set for this run, and only touches the Harbour demo project. Running it again
changes nothing. There is no --remove: documents are never deleted (CP3-D10), and seed_harbour_demo --remove then
refuses too.
"""

from __future__ import annotations

import time

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from config.env import env_bool
from documents import extraction, services, storage
from documents import synthetic as pdfs
from documents.models import Document, DocumentRevision, EquipmentType
from projects import provenance
from service.management.commands.seed_harbour_demo import MAKER, PROJECT
from service.management.commands.seed_harbour_demo import Command as Harbour
from service.models import ServiceAsset

TYPES = [  # code, name, model designation (= the assets' model numbers), asset codes
    ("AHU-DEMO", "Air handling unit, 3200 l/s", "AHU-DEMO-3200", ["AHU-01"]),
    ("EXIT-DEMO", "Emergency exit light, 3 h", "EXIT-DEMO-3H", ["EL-01", "EL-02"]),
]
TITLES = {
    "Air handling unit AHU-01: operation and maintenance",
    "AHU-01 warranty certificate",
    "Emergency exit light EXIT-DEMO-3H: testing",
    "Handover inspection record (scanned)",
    "Smoke detector SMOKE-DEMO-OPT datasheet",
    "Fire door certificate (protected copy)",
}


class Command(BaseCommand):
    help = "Add synthetic service documents to the Harbour demo project (requires ALLOW_DEMO_DATA=true)."

    def handle(self, *args, **options):
        if not env_bool("ALLOW_DEMO_DATA", False):
            raise CommandError("Refusing to touch demo data: set ALLOW_DEMO_DATA=true for this command only.")
        project = Harbour.projects().first()
        if project is None:
            raise CommandError(f"No {PROJECT!r} project: run seed_harbour_demo first.")
        if Document.objects.filter(project=project).exists() or EquipmentType.objects.filter(project=project).exists():
            titles = set(Document.objects.filter(project=project).values_list("title", flat=True))
            if not titles >= TITLES:
                # An earlier run stopped half-way (documents are never deleted, CP3-D10): say so, change nothing.
                raise CommandError(
                    f"The Harbour demo has only part of its documents ({len(titles & TITLES)} of {len(TITLES)}); "
                    "nothing changed."
                )
            self.stdout.write("The Harbour demo already has documents; nothing changed.")
            return
        fm = get_user_model().objects.get(username="harbour.facility")
        owner = get_user_model().objects.get(username="harbour.owner")
        with provenance.trusted_seed():
            counts = self.create(project, fm, owner)
        self.stdout.write(
            f"Added {counts['types']} equipment types and {counts['documents']} documents "
            f"({counts['revisions']} revisions, {counts['pages']} pages) to {PROJECT}."
        )

    def create(self, project, fm, owner) -> dict:
        assets = {a.code: a for a in ServiceAsset.objects.filter(project=project)}
        types = {}
        for code, name, model, codes in TYPES:
            t = services.create_type(
                fm, project.pk, {"code": code, "name": name, "manufacturer": MAKER, "model_designation": model}
            )
            types[code] = t
            for asset_code in codes:
                a = ServiceAsset.objects.get(pk=assets[asset_code].pk)
                services.assign_type(fm, a.pk, a.row_version, t.pk, reason="Checked the nameplate")
        to_type = lambda code: {"kind": "equipment_type", "id": str(types[code].pk)}  # noqa: E731
        to_asset = lambda code: {"kind": "asset", "id": str(assets[code].pk)}  # noqa: E731

        manual = self.document(
            project,
            fm,
            pdfs.manual("AHU-01", "A", 6, MAKER),
            "AHU-01-manual-A.pdf",
            {
                "title": "Air handling unit AHU-01: operation and maintenance",
                "category": "manual",
                "language": "en",
                "audience": "technicians",
                "system_tag": "hvac",
                "issuer": MAKER,
                "original_reference": "Rev. A",
            },
            to_type("AHU-DEMO"),
        )
        self.revision(
            fm,
            manual,
            pdfs.manual("AHU-01", "B", 3, MAKER),
            "AHU-01-manual-B.pdf",
            {"original_reference": "Rev. B"},
            "Filter interval shortened by the manufacturer.",
        )
        warranty = self.document(
            project,
            fm,
            pdfs.warranty("AHU-01", "2026-03-01", "2029-02-28", MAKER),
            "AHU-01-warranty.pdf",
            {
                "title": "AHU-01 warranty certificate",
                "category": "warranty",
                "language": "en",
                "audience": "managers",
                "issuer": MAKER,
            },
            to_asset("AHU-01"),
        )
        a = ServiceAsset.objects.get(pk=assets["AHU-01"].pk)
        services.set_warranty(
            fm,
            a.pk,
            a.row_version,
            {
                "warranty_from": "2026-03-01",
                "warranty_until": "2029-02-28",
                "warranty_issuer": MAKER,
                "warranty_contact": "service desk (demo)",
                "source_revision_id": str(warranty.current_revision_id),
            },
            "Dates from the certificate",
        )
        self.document(
            project,
            fm,
            pdfs.leaflet(
                "Emergency exit light EXIT-DEMO-3H",
                [
                    "Monthly: press the test button; the lamp must light on battery.",
                    "Yearly: full rated-duration test (3 h). Replace the battery if it fails.",
                    "Kuukausittain: paina testipainiketta; valon on palettava akulla.",
                    "Vuosittain: täyden kestoajan testi (3 h). Vaihda akku, jos testi ei mene läpi.",
                ],
            ),
            "EXIT-DEMO-3H.pdf",
            {
                "title": "Emergency exit light EXIT-DEMO-3H: testing",
                "category": "manual",
                "language": "fi",
                "audience": "technicians",
                "system_tag": "fire_safety",
                "issuer": MAKER,
            },
            to_type("EXIT-DEMO"),
        )
        self.document(
            project,
            fm,
            pdfs.scanned(2),
            "handover-scan.pdf",
            {
                "title": "Handover inspection record (scanned)",
                "category": "inspection",
                "language": "fi",
                "audience": "managers",
                "issued_on": "2026-02-15",
            },
            {"kind": "project"},
        )
        datasheet = self.document(
            project,
            fm,
            pdfs.datasheet(
                "SMOKE-DEMO-OPT",
                [
                    "Optical smoke detector, 24 V DC, alarm current 25 mA.",
                    "Test with aerosol yearly; replace the detector head every 10 years.",
                    "Optinen savuilmaisin; testaa vuosittain testiaerosolilla.",
                ],
            ),
            "SMOKE-DEMO-OPT.pdf",
            {
                "title": "Smoke detector SMOKE-DEMO-OPT datasheet",
                "category": "datasheet",
                "language": "en",
                "audience": "technicians",
                "system_tag": "fire_safety",
                "issuer": MAKER,
            },
            to_asset("SD-01"),
            publish=False,
        )
        rev = datasheet.revisions.get()
        services.submit(fm, rev.pk, rev.row_version, "Please check the replacement interval.")
        self.document(
            project,
            fm,
            pdfs.encrypted(
                pdfs.leaflet(
                    "Fire door FIRE-DOOR-DEMO-EI60", ["Fire resistance EI 60. Check the closer and the seals yearly."]
                )
            ),
            "fire-door-protected.pdf",
            {
                "title": "Fire door certificate (protected copy)",
                "category": "other",
                "language": "en",
                "audience": "managers",
            },
            to_asset("FD-01"),
            publish=False,
        )
        return {
            "types": len(types),
            "documents": Document.objects.filter(project=project).count(),
            "revisions": DocumentRevision.objects.filter(project=project).count(),
            "pages": sum(r.page_count or 0 for r in DocumentRevision.objects.filter(project=project)),
        }

    @staticmethod
    def extract(rev_id) -> DocumentRevision:
        """Runs the waiting extractions here. A revision that a running worker took first is awaited: it ends within
        the child's time limit, or the worker's stale check takes it back."""
        deadline = time.monotonic() + settings.DOCUMENT_EXTRACT_TIMEOUT_SECONDS + 60
        while True:
            while extraction.run_next():
                pass
            rev = DocumentRevision.objects.get(pk=rev_id)
            if rev.extraction_state not in DocumentRevision.PENDING_EXTRACTION:
                return rev
            if rev.extraction_state != DocumentRevision.Extraction.RUNNING or time.monotonic() > deadline:
                raise CommandError("Extraction did not finish (is the database disk short of space?).")
            time.sleep(0.5)

    def document(self, project, fm, body, filename, meta, target, publish=True) -> Document:
        staged = storage.stage([body], 10 * 1024 * 1024)
        try:
            rev = services.create_document(fm, project.pk, meta, staged, filename)
        finally:
            staged.discard()
        rev = self.extract(rev.pk)
        doc = Document.objects.get(pk=rev.document_id)
        services.add_link(fm, doc.pk, doc.row_version, target)
        if publish:
            rev.refresh_from_db()
            services.publish(fm, rev.pk, rev.row_version, applies=True, reason="Checked against the equipment")
        return Document.objects.get(pk=doc.pk)

    def revision(self, fm, doc, body, filename, meta, reason) -> None:
        staged = storage.stage([body], 10 * 1024 * 1024)
        try:
            rev = services.add_revision(fm, doc.pk, doc.row_version, meta, staged, filename)
        finally:
            staged.discard()
        rev = self.extract(rev.pk)
        services.publish(fm, rev.pk, rev.row_version, applies=True, same_product=True, reason=reason)

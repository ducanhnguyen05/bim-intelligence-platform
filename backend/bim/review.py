"""Confirming an element's identity after review (v0.3.0, ADR-002/ADR-003).

Ingestion flags an anchor `needs_review` when its GlobalId was duplicated or its IFC class changed. While
flagged, no task can be created on it or assigned to a worker. A person who has checked the element in the
current version can confirm it, with a note. Confirmation never moves tasks; it only clears the flag and
appends an audit entry. Earlier reasons are kept.
"""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from projects import access, locks
from projects.models import IfcModel

from .models import BimObject, ElementSnapshot

MIN_NOTE = 20
MAX_NOTE = 2000


class ReviewError(Exception):
    def __init__(self, status: int, code: str, detail: str):
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


def unreviewed_reasons(obj: BimObject) -> list[dict]:
    """The reasons recorded since the last confirmation."""
    reasons = obj.review_reasons
    last = max((i for i, r in enumerate(reasons) if r.get("code") == "reviewed"), default=-1)
    return reasons[last + 1 :]


def confirm_identity(user, model: IfcModel, global_id: str, version_id, note: str) -> BimObject:
    with transaction.atomic():
        locks.membership(model.project_id, shared=True)
        access.require(user, model.project, "identity.confirm")
        # The same lock ingestion's store() takes: a new version cannot become current while this runs.
        model = IfcModel.objects.select_for_update(of=("self",)).select_related("current_version").get(pk=model.pk)
        current = model.current_version
        if current is None or str(current.pk) != str(version_id):
            raise ReviewError(
                409,
                "version_changed",
                "The model has a newer current version. Review the element in that version and confirm again.",
            )
        obj = BimObject.objects.select_for_update().filter(model=model, global_id=global_id).first()
        if obj is None:
            raise ReviewError(404, "element_not_found", "There is no such element in this model.")
        if not obj.needs_review:
            raise ReviewError(409, "not_flagged", "This element's identity does not need review.")
        snap = ElementSnapshot.objects.filter(version=current, bim_object=obj).only("duplicate_count").first()
        if obj.status == BimObject.Status.REMOVED or snap is None:
            raise ReviewError(409, "element_removed", "This element is not in the model's current version.")
        if snap.duplicate_count > 1:
            raise ReviewError(
                409,
                "duplicate_unresolved",
                f"{snap.duplicate_count} elements share this GlobalId in the current version. Fix the IFC export "
                "and upload a new version; a duplicated identity cannot be confirmed.",
            )
        obj.review_reasons = [
            *obj.review_reasons,
            {
                "code": "reviewed",
                "by_id": user.pk,
                "by": user.username,
                "at": timezone.now().isoformat(),
                "version": current.number,
                "note": note,
                "previous_reasons": unreviewed_reasons(obj),
            },
        ]
        obj.needs_review = False
        obj.save(update_fields=["review_reasons", "needs_review", "updated_at"])
    return obj

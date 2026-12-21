"""Service write operations (ADR-006). Each runs in one transaction, takes its locks in the documented order
(projects/locks.py, steps 1, 3 and 4a-4e), checks the caller's role and the row's state again under those locks, and
writes its history event in the same transaction.

Decisions that are not obvious from the code:
- Work needs an assignee before it starts. Giving started work to someone else, or to nobody, returns it to `open`, so
  the next technician starts it themselves. Work under review can be neither reassigned nor cancelled: decide first.
- A manager may start, block, resume and submit for the assigned technician, but must name them (`on_behalf_of`).
  The history and the record then show both people.
- Nobody reviews work they performed or submitted. There is no exception for a project with a single manager.
- The asset's condition follows accepted work only, and only when that work was performed later than the condition
  already known (on the same day: submitted later).
"""

from __future__ import annotations

import re
from datetime import date

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.http import Http404
from django.utils import timezone

from bim.models import BimObject, ElementSnapshot
from projects import access, locks
from projects.models import ModelVersion, Project, ProjectMembership

from . import policy
from .models import (
    OBSERVED_CONDITIONS,
    CompletionRecord,
    Condition,
    MaintenancePlan,
    Priority,
    RecordAmendment,
    ServiceAsset,
    ServiceEvent,
    ServiceRequest,
    WorkOrder,
)

Role = ProjectMembership.Role
A = ServiceAsset.Status
W = WorkOrder.Status
R = ServiceRequest.Status
Review = CompletionRecord.Review
Kind = ServiceEvent.Kind

MAX_BULK = 200
MAX_CHECKLIST = 50
EARLIEST = date(1900, 1, 1)
CODE = re.compile(r"[A-Z0-9](?:[A-Z0-9 ._/-]{0,30}[A-Z0-9])?")
ASSET_TEXT = {"manufacturer": 200, "model_number": 200, "serial_number": 200, "notes": 10_000}
ASSET_DATES = ("installed_on", "commissioned_on", "warranty_until")
# status -> statuses reachable through change_status(); submit(), review() and assignment make the other changes
MOVES = {
    W.OPEN: {W.IN_PROGRESS, W.CANCELLED},
    W.IN_PROGRESS: {W.BLOCKED, W.CANCELLED},
    W.BLOCKED: {W.IN_PROGRESS, W.CANCELLED},
}
STARTED = (W.IN_PROGRESS, W.BLOCKED)
EDITABLE = (W.OPEN, W.IN_PROGRESS, W.BLOCKED)
RESULTS = ("ok", "not_ok", "na")


class ServiceError(Exception):
    """A refused operation: status, machine-readable code, message, the current row if the caller may see it, and
    per-item reasons for bulk registration."""

    def __init__(self, status: int, code: str, detail: str, row=None, items: list | None = None):
        super().__init__(detail)
        self.status, self.code, self.detail, self.row, self.items = status, code, detail, row, items


# --- shared steps -------------------------------------------------------------------------------------------------


def person(user) -> dict | None:
    return {"id": user.pk, "username": user.username} if user is not None else None


def iso(value):
    return value.isoformat() if isinstance(value, date) else value


def event(subject, actor, kind: str, changes: dict | None = None, comment: str = "", behalf=None, *,
          operation: str = "") -> ServiceEvent:  # fmt: skip
    """One history row. `actor` is the person who acted; without one, `operation` names what did (the scheduler)."""
    field = {ServiceAsset: "asset", WorkOrder: "work_order", ServiceRequest: "request",
             MaintenancePlan: "plan"}[type(subject)]  # fmt: skip
    assert (actor is None) == bool(operation), "an event has a person or an operation"
    return ServiceEvent.objects.create(
        project_id=subject.project_id,
        actor=actor,
        actor_name=actor.username if actor is not None else "",
        operation=operation,
        on_behalf_of_name=behalf.username if behalf is not None and behalf.pk != actor.pk else "",
        at=timezone.now(),
        kind=kind,
        changes=changes or {},
        comment=comment,
        **{field: subject},
    )


def _begin(user, project_id, capability: str) -> tuple[Project, str]:
    """Step 1: the membership lock, then the caller's role as it is now."""
    locks.membership(project_id, shared=True)
    project = Project.objects.filter(pk=project_id).first()
    if project is None:
        raise Http404
    return project, access.require(user, project, capability)


def _refs(model, pk, *fields):
    """Values of a row that never change, read before its lock."""
    row = model.objects.filter(pk=pk).values("project_id", *fields).first()
    if row is None:
        raise Http404
    return row


def _asset(pk, *, share: bool = False) -> ServiceAsset:
    if share:
        ServiceAsset.objects.raw("SELECT id FROM service_asset WHERE id = %s FOR SHARE", [pk])[0]
        return ServiceAsset.objects.select_related("bim_object").get(pk=pk)
    return ServiceAsset.objects.select_for_update(of=("self",)).select_related("bim_object", "responsible").get(pk=pk)


def _order(user, role: str, pk) -> WorkOrder:
    w = WorkOrder.objects.select_for_update(of=("self",)).select_related("asset", "assignee").get(pk=pk)
    if not policy.manages(role) and (w.assignee_id != user.pk or w.status == W.CANCELLED):
        raise Http404
    return w


def _lock_plan(pk) -> None:
    MaintenancePlan.objects.select_for_update(of=("self",)).filter(pk=pk).values_list("pk", flat=True).first()


def _request(user, role: str, pk) -> ServiceRequest:
    r = ServiceRequest.objects.select_for_update(of=("self",)).select_related("asset").get(pk=pk)
    if not policy.manages(role) and r.requester_id != user.pk:
        raise Http404
    return r


NOUN = {ServiceAsset: "asset", WorkOrder: "work order", ServiceRequest: "request", MaintenancePlan: "plan"}


def _check_version(row, row_version) -> None:
    if type(row_version) is not int:
        raise ServiceError(400, "row_version_required", "Send the row_version you saw, as an integer.")
    if row_version != row.row_version:
        raise ServiceError(
            409, "stale", f"This {NOUN[type(row)]} was changed by someone else. Reload it and try again.", row
        )


def _save(row) -> None:
    row.row_version += 1
    row.save()


def _member(project: Project, user_id, roles) -> bool:
    return ProjectMembership.objects.filter(project=project, user_id=user_id, role__in=roles).exists()


def _user(project: Project, user_id, roles, code: str, detail: str):
    if user_id is None:
        return None
    user = get_user_model().objects.filter(pk=user_id).first() if type(user_id) is int else None
    if user is None or not _member(project, user.pk, roles):
        raise ServiceError(400, code, detail)
    return user


def technician(project: Project, user_id):
    return _user(
        project, user_id, (Role.TECHNICIAN,), "assignee_not_technician",
        "Work orders can only be assigned to service technicians of this project.",
    )  # fmt: skip


def responsible(project: Project, user_id):
    return _user(
        project, user_id, (Role.OWNER, Role.FACILITY_MANAGER), "responsible_not_eligible",
        "The responsible person must be an owner or facility manager of this project.",
    )  # fmt: skip


# --- assets -------------------------------------------------------------------------------------------------------


def normal_code(value: str) -> str:
    code = " ".join(value.split()).upper()
    if not CODE.fullmatch(code):
        raise ServiceError(
            400, "invalid_code", "An asset code has 1 to 32 letters, digits, spaces or . _ / - between them."
        )
    return code


def _current_elements(project: Project, version_id, global_ids) -> tuple[ModelVersion, dict[str, ElementSnapshot]]:
    """Step 3: the model locked against ingestion and identity review, and the wanted elements of its current
    version."""
    version = ModelVersion.objects.select_related("model").filter(pk=version_id, model__project=project).first()
    if version is None:
        raise ServiceError(404, "version_not_found", "This model version is not in the project.")
    if locks.model_for_share(version.model_id) != version.pk or not version.is_usable:
        raise ServiceError(
            409,
            "not_current_version",
            "A newer version of this model is now current. Reload the model and select the element again.",
        )
    snaps = ElementSnapshot.objects.select_related("bim_object").filter(version=version, global_id__in=global_ids)
    return version, {s.global_id: s for s in snaps}


def element_problem(snap: ElementSnapshot | None) -> tuple[str, str] | None:
    """Why this element cannot become an asset, or None."""
    if snap is None:
        return "element_not_found", "This element is not in the model's current version."
    obj = snap.bim_object
    if obj.status == BimObject.Status.REMOVED:
        return "element_removed", "This element is not in the model's current version."
    if obj.needs_review or snap.duplicate_count > 1:
        return "element_needs_review", "The element's identity needs review. An owner or manager must confirm it first."
    if snap.is_spatial or snap.is_opening:
        return "not_equipment", "Spaces, storeys and openings cannot be registered as equipment."
    return None


def _create_asset(user, project, version, obj, code, name, fields, changes=None) -> ServiceAsset:
    now = timezone.now()
    condition = fields.get("condition", Condition.UNKNOWN)
    known = condition != Condition.UNKNOWN
    asset = ServiceAsset.objects.create(
        project=project,
        bim_object=obj,
        confirmed_version=version,
        code=code,
        name=name,
        created_by=user,
        condition_on=timezone.localdate() if known else None,
        condition_entered_at=now if known else None,
        **fields,
    )
    stated = {"code": code, "name": name, "status": asset.status, "condition": condition,
              "criticality": asset.criticality, "responsible": person(asset.responsible),
              **{f: iso(getattr(asset, f)) for f in (*ASSET_DATES, *ASSET_TEXT) if getattr(asset, f)}}  # fmt: skip
    event(asset, user, Kind.CREATED, {k: [None, v] for k, v in stated.items()} | (changes or {}))
    return asset


def _taken(project: Project, object_ids, codes) -> tuple[dict, set]:
    """({bim_object_id: code of its current asset}, codes in use), read under the registration lock."""
    current = ServiceAsset.objects.filter(bim_object_id__in=object_ids).exclude(status=A.RETIRED)
    used = ServiceAsset.objects.filter(project=project, code__in=codes).values_list("code", flat=True)
    return dict(current.values_list("bim_object_id", "code")), set(used)


CODE_USED = "Another asset of this project, possibly a retired one, already has this code."


def _asset_fields(project: Project, fields: dict) -> dict:
    """Optional fields with the responsible person resolved (under the membership lock)."""
    fields = dict(fields)
    if "responsible_id" in fields:
        fields["responsible"] = responsible(project, fields.pop("responsible_id"))
    return fields


def register_asset(user, project: Project, *, version_id, global_id: str, code: str, name: str, **fields):
    with transaction.atomic():
        project, _ = _begin(user, project.pk, "service.manage")
        version, snaps = _current_elements(project, version_id, [global_id])
        snap = snaps.get(global_id)
        if problem := element_problem(snap):
            raise ServiceError(404 if problem[0] == "element_not_found" else 409, *problem)
        locks.service_registration(project.pk)
        current, used = _taken(project, [snap.bim_object_id], [code])
        if snap.bim_object_id in current:
            raise ServiceError(409, "asset_exists", f"Already registered as {current[snap.bim_object_id]}.")
        if code in used:
            raise ServiceError(409, "code_exists", CODE_USED)
        return _create_asset(user, project, version, snap.bim_object, code, name, _asset_fields(project, fields))


def _bulk_check(project, version_id, items) -> tuple[ModelVersion, list[dict], dict]:
    """Each item with the element as the server knows it, and why it is refused (or None)."""
    version, snaps = _current_elements(project, version_id, [i["global_id"] for i in items])
    locks.service_registration(project.pk)
    current, used = _taken(project, [s.bim_object_id for s in snaps.values()], [i["code"] for i in items])
    seen_ids, seen_codes, checked = set(), set(), []
    for i in items:
        snap = snaps.get(i["global_id"])
        problem = element_problem(snap)
        if problem is None and snap.bim_object_id in current:
            problem = "asset_exists", f"Already registered as {current[snap.bim_object_id]}."
        if problem is None and i["global_id"] in seen_ids:
            problem = "duplicate_element", "This element is in the list more than once."
        if problem is None and i["code"] in seen_codes:
            problem = "duplicate_code", "Another item in the list has this code."
        if problem is None and i["code"] in used:
            problem = "code_exists", CODE_USED
        seen_ids.add(i["global_id"])
        seen_codes.add(i["code"])
        checked.append({
            "global_id": i["global_id"], "code": i["code"], "name": i["name"],
            "element": {"name": snap.name, "ifc_class": snap.ifc_class, "storey": snap.storey_name} if snap else None,
            "ok": problem is None,
            "reason": {"code": problem[0], "detail": problem[1]} if problem else None,
        })  # fmt: skip
    return version, checked, snaps


def preview_assets(user, project: Project, version_id, items: list[dict]) -> list[dict]:
    with transaction.atomic():
        project, _ = _begin(user, project.pk, "service.manage")
        return _bulk_check(project, version_id, items)[1]


def register_assets(user, project: Project, version_id, items: list[dict]) -> list[ServiceAsset]:
    """All or nothing: every item is checked again under the locks, and one refused item refuses the list."""
    with transaction.atomic():
        project, _ = _begin(user, project.pk, "service.manage")
        version, checked, snaps = _bulk_check(project, version_id, items)
        if refused := sum(not c["ok"] for c in checked):
            raise ServiceError(
                409, "items_refused", f"{refused} of {len(items)} items cannot be registered. Nothing was registered.",
                items=checked,
            )  # fmt: skip
        return [
            _create_asset(user, project, version, snaps[i["global_id"]].bim_object, i["code"], i["name"], {},
                          {"bulk": [None, len(items)]})
            for i in items
        ]  # fmt: skip


def update_asset(user, pk, row_version, fields: dict) -> ServiceAsset:
    """Edit what a person entered. The element never changes; retiring and replacing have their own operations."""
    with transaction.atomic():
        project, _ = _begin(user, _refs(ServiceAsset, pk)["project_id"], "service.manage")
        if "code" in fields:
            locks.service_registration(project.pk)
        asset = _asset(pk)
        _check_version(asset, row_version)
        if asset.status == A.RETIRED:
            raise ServiceError(409, "asset_retired", "A retired asset cannot be changed.", asset)
        fields = _asset_fields(project, fields)
        changes = {}
        for name, new in fields.items():
            old = getattr(asset, name)
            if old == new:
                continue
            changes[name] = [person(old), person(new)] if name == "responsible" else [iso(old), iso(new)]
            setattr(asset, name, new)
        if not changes:
            return asset
        if "code" in changes and _taken(project, [], [asset.code])[1]:
            raise ServiceError(409, "code_exists", CODE_USED)
        if "condition" in changes:
            known = asset.condition != Condition.UNKNOWN
            asset.condition_on = timezone.localdate() if known else None
            asset.condition_entered_at = timezone.now() if known else None
        _save(asset)
        event(asset, user, Kind.EDIT, changes)
    return asset


def _retire(user, asset: ServiceAsset, reason: str, kind: str, changes: dict) -> None:
    if WorkOrder.objects.filter(asset=asset, status__in=WorkOrder.ACTIVE).exists():
        raise ServiceError(409, "open_work_orders", "Complete or cancel this asset's open work orders first.", asset)
    if ServiceRequest.objects.filter(asset=asset, status__in=ServiceRequest.OPEN).exists():
        raise ServiceError(409, "open_requests", "Decide this asset's open requests first.", asset)
    old = asset.status
    asset.status = A.RETIRED
    asset.retired_at = timezone.now()
    _save(asset)
    event(asset, user, kind, {"status": [old, A.RETIRED.value], **changes}, reason)
    from .plans import retire_with_asset  # step 4c, after the asset's lock

    retire_with_asset(user, asset, reason)


def retire_asset(user, pk, row_version, reason: str) -> ServiceAsset:
    with transaction.atomic():
        _begin(user, _refs(ServiceAsset, pk)["project_id"], "service.manage")
        asset = _asset(pk)
        _check_version(asset, row_version)
        if asset.status == A.RETIRED:
            raise ServiceError(409, "asset_retired", "This asset is already retired.", asset)
        _retire(user, asset, reason, Kind.RETIRED, {})
    return asset


def replace_asset(user, pk, row_version, reason: str, *, code: str, name: str, **fields) -> ServiceAsset:
    """The equipment was physically exchanged: retire this asset and register the new one on the same element.
    Nothing of the old asset is copied; its history stays with it."""
    with transaction.atomic():
        refs = _refs(ServiceAsset, pk, "bim_object__global_id", "bim_object__model__current_version_id")
        project, _ = _begin(user, refs["project_id"], "service.manage")
        version, snaps = _current_elements(
            project, refs["bim_object__model__current_version_id"], [refs["bim_object__global_id"]]
        )
        locks.service_registration(project.pk)
        old = _asset(pk)
        _check_version(old, row_version)
        if old.status == A.RETIRED:
            raise ServiceError(409, "asset_retired", "This asset is already retired.", old)
        if problem := element_problem(snaps.get(refs["bim_object__global_id"])):
            code_ = "element_removed" if problem[0] == "element_not_found" else problem[0]  # it was there once
            raise ServiceError(409, code_, problem[1], old)
        if _taken(project, [], [code])[1]:
            raise ServiceError(409, "code_exists", CODE_USED)
        _retire(user, old, reason, Kind.REPLACED, {"replaced_by": [None, code]})
        new = _create_asset(user, project, version, old.bim_object, code, name, _asset_fields(project, fields),
                            {"replaces": [None, old.code]})  # fmt: skip
        ServiceAsset.objects.filter(pk=old.pk).update(replaced_by=new)
    return new


def confirm_location(user, pk, row_version, version_id, reason: str) -> ServiceAsset:
    """A person checked that this asset is still the element in the model's current version (CP2). Ends a location
    hold. Identity reviews of the element stay with owners and managers (identity.confirm): a facility manager is told
    to ask them first. Checked under the model lock, so an ingestion that makes another version current wins."""
    with transaction.atomic():
        refs = _refs(ServiceAsset, pk, "bim_object__global_id")
        project, _ = _begin(user, refs["project_id"], "service.manage")
        version, snaps = _current_elements(project, version_id, [refs["bim_object__global_id"]])  # step 3
        asset = _asset(pk)  # step 4b
        _check_version(asset, row_version)
        if asset.status == A.RETIRED:
            raise ServiceError(409, "asset_retired", "A retired asset cannot be changed.", asset)
        if version.model_id != asset.bim_object.model_id:
            raise ServiceError(400, "other_model", "Choose the current version of this asset's model.")
        if not reason:
            raise ServiceError(400, "comment_required", "Say how the location was checked.")
        snap = snaps.get(refs["bim_object__global_id"])
        if snap is None or asset.bim_object.status == BimObject.Status.REMOVED:
            raise ServiceError(
                409,
                "element_removed",
                "This element is not in the model's current version. Retire "
                "the asset, or register the equipment on the element that represents it now.",
                asset,
            )
        if asset.bim_object.needs_review or snap.duplicate_count > 1:
            raise ServiceError(409, "identity_review_needed", "The identity of this element is under review. An owner "
                               "or manager has to resolve the review in the model first.", asset)  # fmt: skip
        held = policy.with_location(ServiceAsset.objects.filter(pk=asset.pk)).values_list("missed_version", flat=True)
        if not held[0]:
            raise ServiceError(409, "not_held", "The location of this asset is not in doubt.", asset)
        old = asset.confirmed_version
        asset.confirmed_version = version
        _save(asset)
        event(asset, user, Kind.LOCATION, {"confirmed_version": [old.number, version.number]}, reason)
    return asset


# --- work orders --------------------------------------------------------------------------------------------------


def checklist_definition(items: list[dict]) -> list[dict]:
    return [{"id": n, "text": i["text"], "mandatory": i["mandatory"]} for n, i in enumerate(items, start=1)]


REVIEW_MANDATORY = "Repairs and inspections are always reviewed. Only preventive work can finish without review."


def _create_order(user, project, asset, *, kind, title, instructions="", checklist=(), priority=Priority.NORMAL,
                  assignee=None, due_date=None, review_required=True, request=None, plan=None, occurrence_date=None,
                  operation="", extra=None) -> WorkOrder:  # fmt: skip
    """user is None for an order the scheduler creates from a plan; `operation` then names it in the history."""
    if asset.status == A.RETIRED:
        raise ServiceError(409, "asset_retired", "This asset is retired. Register the current equipment instead.")
    if not review_required and kind != WorkOrder.Kind.PREVENTIVE:
        raise ServiceError(400, "review_mandatory", REVIEW_MANDATORY)
    locks.service_numbering(project.pk)
    last = WorkOrder.objects.filter(project=project).aggregate(n=Max("number"))["n"] or 0
    order = WorkOrder.objects.create(
        project=project, asset=asset, request=request, number=last + 1, kind=kind, title=title,
        instructions=instructions, checklist=checklist_definition(checklist), priority=priority, assignee=assignee,
        due_date=due_date, review_required=review_required, created_by=user, plan=plan, occurrence_date=occurrence_date,
    )  # fmt: skip
    event(order, user, Kind.CREATED, {
        "title": [None, title], "kind": [None, kind], "status": [None, order.status], "priority": [None, priority],
        "due_date": [None, iso(due_date)], "assignee": [None, person(assignee)],
        "review_required": [None, review_required],
        **({"request": [None, str(request.pk)]} if request else {}),
        **({"plan": [None, plan.number], "occurrence": [None, iso(occurrence_date)]} if plan else {}),
        **(extra or {}),
    }, operation=operation)  # fmt: skip
    return order


def create_order(user, project: Project, *, asset_id, assignee_id=None, **fields) -> WorkOrder:
    """Allowed while the asset's location is held: a bad export must not stop maintenance."""
    with transaction.atomic():
        project, _ = _begin(user, project.pk, "service.manage")
        if not ServiceAsset.objects.filter(pk=asset_id, project=project).exists():
            raise ServiceError(404, "asset_not_found", "This asset is not in the project.")
        asset = _asset(asset_id, share=True)
        return _create_order(user, project, asset, assignee=technician(project, assignee_id), **fields)


def update_order(user, pk, row_version, fields: dict) -> WorkOrder:
    """Edit and assign (owners and facility managers), while the order is open, in progress or blocked."""
    with transaction.atomic():
        project, role = _begin(user, _refs(WorkOrder, pk)["project_id"], "service.manage")
        order = _order(user, role, pk)
        _check_version(order, row_version)
        if order.status not in EDITABLE:
            why = ("It is awaiting review: approve or reject the submission first."
                   if order.status == W.AWAITING_REVIEW else "It is final. Create a new work order.")  # fmt: skip
            raise ServiceError(409, "not_editable", f"This work order cannot be changed. {why}", order)
        fields = dict(fields)
        if "checklist" in fields:
            fields["checklist"] = checklist_definition(fields["checklist"])
        edits, assignment, returned = {}, None, None
        for name in ("title", "instructions", "priority", "due_date", "checklist", "review_required"):
            if name in fields and fields[name] != getattr(order, name):
                edits[name] = [iso(getattr(order, name)), iso(fields[name])]
        if "checklist" in edits and order.status != W.OPEN:
            raise ServiceError(409, "work_started", "The checklist is fixed once work has started.", order)
        if edits.get("review_required") == [True, False]:
            if order.kind != WorkOrder.Kind.PREVENTIVE:
                raise ServiceError(400, "review_mandatory", REVIEW_MANDATORY)
            if order.status != W.OPEN or order.records.exists():
                raise ServiceError(409, "work_started", "Review cannot be switched off once work has started.", order)
        for name in edits:
            setattr(order, name, fields[name])
        if "assignee_id" in fields and fields["assignee_id"] != order.assignee_id:
            new = technician(project, fields["assignee_id"])
            assignment = [person(order.assignee), person(new)]
            order.assignee = new
            if order.status in STARTED:
                returned = [order.status, W.OPEN.value]
                order.status, order.started_at = W.OPEN, None
        if not edits and assignment is None:
            return order
        _save(order)
        if edits:
            event(order, user, Kind.EDIT, edits)
        if assignment is not None:
            event(order, user, Kind.ASSIGNMENT, {"assignee": assignment, **({"status": returned} if returned else {})})
    return order


def _behalf(user, role: str, order: WorkOrder, on_behalf_of):
    """The technician this step is done for. Technicians act for themselves; a manager must name the assignee."""
    if not policy.manages(role):
        if on_behalf_of not in (None, user.pk):
            raise ServiceError(400, "not_the_assignee", "Technicians act only for themselves.")
        return user
    if order.assignee is None:
        raise ServiceError(409, "not_assigned", "Assign a service technician first.", order)
    if on_behalf_of is None:
        raise ServiceError(
            400, "attribution_required",
            "Only the assigned technician does this. To record it on their behalf, send their id as on_behalf_of.",
        )  # fmt: skip
    if on_behalf_of != order.assignee_id:
        raise ServiceError(400, "not_the_assignee", "on_behalf_of must be the technician this order is assigned to.")
    return order.assignee


def change_status(user, pk, row_version, status: str, comment: str = "", on_behalf_of=None) -> WorkOrder:
    """Start, block and resume (the assigned technician, or a manager naming them) and cancel (managers)."""
    with transaction.atomic():
        refs = _refs(WorkOrder, pk, "plan_id")
        _, role = _begin(user, refs["project_id"], "service.view")
        if status == W.CANCELLED and refs["plan_id"] and policy.manages(role):
            _lock_plan(refs["plan_id"])  # step 4c, before the order
        order = _order(user, role, pk)
        if status == W.CANCELLED:
            access.require(user, order.project, "service.manage")
        _check_version(order, row_version)
        if status not in MOVES.get(order.status, ()):
            raise ServiceError(
                409, "invalid_transition", f"This work order is {order.get_status_display().lower()}; it cannot "
                f"become {W(status).label.lower()} here.", order,
            )  # fmt: skip
        if status in (W.BLOCKED, W.CANCELLED) and not comment:
            what = "what is blocking the work" if status == W.BLOCKED else "why the work order is cancelled"
            raise ServiceError(400, "comment_required", f"Say {what}.")
        behalf = None if status == W.CANCELLED else _behalf(user, role, order, on_behalf_of)
        old, order.status = order.status, W(status)
        now = timezone.now()
        if status == W.IN_PROGRESS and old == W.OPEN:
            order.started_at = now
        if status == W.CANCELLED:
            order.cancelled_at = now
        _save(order)
        event(order, user, Kind.STATUS, {"status": [old, status]}, comment, behalf)
        if status == W.CANCELLED:
            from .plans import order_cancelled

            order_cancelled(user, order, comment)
    return order


# --- completion ---------------------------------------------------------------------------------------------------


def checklist_results(definition: list[dict], results: dict[int, dict]) -> list[dict]:
    """The order's checklist with the submitted results, as stored in the record."""
    if unknown := set(results) - {i["id"] for i in definition}:
        raise ServiceError(400, "checklist_mismatch", f"The checklist has no item {min(unknown)}.")
    out, missing = [], []
    for item in definition:
        r = results.get(item["id"])
        if r is None and item["mandatory"]:
            missing.append(item["text"])
            continue
        result, note = (r["result"], r["note"]) if r else (None, "")
        if not note and (result == "not_ok" or (result == "na" and item["mandatory"])):
            raise ServiceError(400, "checklist_note_required", f"Add a note to \"{item['text']}\": say what was found "
                               "or why it does not apply.")  # fmt: skip
        out.append({**item, "result": result, "note": note})
    if missing:
        raise ServiceError(400, "checklist_incomplete", f"Answer every mandatory item: {'; '.join(missing)}.")
    return out


def _context(order: WorkOrder, asset: ServiceAsset) -> dict:
    return {
        "order": {"id": str(order.pk), "number": order.number, "kind": order.kind, "title": order.title,
                  "instructions": order.instructions, "due_date": iso(order.due_date)},
        "asset": {"id": str(asset.pk), "code": asset.code, "name": asset.name, "manufacturer": asset.manufacturer,
                  "model_number": asset.model_number, "serial_number": asset.serial_number,
                  "global_id": asset.bim_object.global_id, "ifc_class": asset.bim_object.ifc_class},
    }  # fmt: skip


def _apply_condition(user, asset: ServiceAsset, record: CompletionRecord) -> dict:
    """An accepted record updates the asset's condition unless a newer observation is already known. Returns what to
    note in the order's history."""
    known = (asset.condition_on, asset.condition_entered_at)
    if asset.condition_on is not None and (record.performed_on, record.submitted_at) <= known:
        return {"asset_condition_kept": [record.condition, asset.condition]}
    changes = {"condition": [asset.condition, record.condition],
               "condition_on": [iso(asset.condition_on), iso(record.performed_on)]}  # fmt: skip
    asset.condition = record.condition
    asset.condition_on, asset.condition_entered_at = record.performed_on, record.submitted_at
    _save(asset)
    event(asset, user, Kind.CONDITION, changes, f"From the accepted work on WO-{record.context['order']['number']}.")
    return {"asset_condition": changes["condition"]}


def submit(user, pk, row_version, *, performed_on: date, work_done: str, condition: str, results: dict[int, dict],
           defects="", parts_text="", minutes=None, follow_up="", on_behalf_of=None):  # fmt: skip
    """Finish the work: writes the record and moves the order to review, or completes it when no review is required."""
    with transaction.atomic():
        refs = _refs(WorkOrder, pk, "asset_id", "plan_id")
        _, role = _begin(user, refs["project_id"], "service.view")
        asset = _asset(refs["asset_id"])
        if refs["plan_id"]:
            _lock_plan(refs["plan_id"])  # step 4c: completion may move the plan
        order = _order(user, role, pk)
        _check_version(order, row_version)
        if order.status != W.IN_PROGRESS:
            raise ServiceError(409, "invalid_transition", "Only work in progress can be submitted.", order)
        performer = _behalf(user, role, order, on_behalf_of)
        if performed_on > timezone.localdate():
            raise ServiceError(400, "performed_in_future", "The work cannot have been performed in the future.")
        if condition not in OBSERVED_CONDITIONS:
            raise ServiceError(400, "condition_required", "State the condition you found: good, fair or poor.")
        record = CompletionRecord.objects.create(
            project_id=order.project_id, work_order=order, sequence=order.records.count() + 1,
            performed_by=performer, performed_by_name=performer.username,
            submitted_by=user, submitted_by_name=user.username, submitted_at=timezone.now(),
            performed_on=performed_on, work_done=work_done, condition=condition,
            checklist=checklist_results(order.checklist, results), defects=defects, parts_text=parts_text,
            minutes=minutes, follow_up=follow_up, context=_context(order, asset),
            review=Review.PENDING if order.review_required else Review.NOT_REQUIRED,
        )  # fmt: skip
        order.status = W.AWAITING_REVIEW if order.review_required else W.COMPLETED
        order.completed_at = None if order.review_required else record.submitted_at
        _save(order)
        noted = {} if order.review_required else _apply_condition(user, asset, record)
        if not order.review_required:
            from .plans import work_accepted

            work_accepted(user, order, record.performed_on)
        event(order, user, Kind.SUBMISSION,
              {"status": [W.IN_PROGRESS.value, order.status.value], "submission": [None, record.sequence], **noted},
              "", performer)  # fmt: skip
    return order, record


def review(user, pk, row_version, decision: str, note: str = ""):
    """Approve (completes the order) or reject with a reason (the work goes back). One decision per submission."""
    with transaction.atomic():
        refs = _refs(WorkOrder, pk, "asset_id", "plan_id")
        project, role = _begin(user, refs["project_id"], "service.review")
        asset = _asset(refs["asset_id"])
        if refs["plan_id"]:
            _lock_plan(refs["plan_id"])  # step 4c: approval may move the plan
        order = _order(user, role, pk)
        _check_version(order, row_version)
        if order.status != W.AWAITING_REVIEW:
            raise ServiceError(409, "not_under_review", "This work order is not awaiting review.", order)
        record = order.records.get(review=Review.PENDING)
        if user.pk in (record.performed_by_id, record.submitted_by_id):
            raise ServiceError(
                403, "self_review",
                "You performed or submitted this work, so another owner or facility manager must review it.",
            )  # fmt: skip
        if decision == Review.REJECTED and not note:
            raise ServiceError(400, "comment_required", "Say what has to be done before this can be approved.")
        record.review, record.review_note = Review(decision), note
        record.reviewed_by, record.reviewed_by_name, record.reviewed_at = user, user.username, timezone.now()
        record.save()
        changes = {"submission": [record.sequence, record.sequence]}
        if decision == Review.APPROVED:
            order.status, order.completed_at = W.COMPLETED, record.reviewed_at
            changes |= _apply_condition(user, asset, record)
        elif order.assignee_id and _member(project, order.assignee_id, (Role.TECHNICIAN,)):
            order.status = W.IN_PROGRESS
        else:  # the technician left meanwhile: someone else has to take the work over
            changes["assignee"] = [person(order.assignee), None]
            order.status, order.assignee, order.started_at = W.OPEN, None, None
        changes |= {"status": [W.AWAITING_REVIEW.value, order.status.value], "review": [Review.PENDING.value, decision]}
        _save(order)
        event(order, user, Kind.REVIEW, changes, note)
        if decision == Review.APPROVED:
            from .plans import work_accepted

            work_accepted(user, order, record.performed_on)
    return order, record


def amend(user, record_pk, text: str, reason: str) -> RecordAmendment:
    """Correct an accepted record by adding to it. Accepted records are final, so no row lock is needed."""
    with transaction.atomic():
        _begin(user, _refs(CompletionRecord, record_pk)["project_id"], "service.manage")
        record = CompletionRecord.objects.select_related("work_order").get(pk=record_pk)
        if record.review not in CompletionRecord.ACCEPTED:
            raise ServiceError(409, "not_accepted", "Only accepted records are amended. Decide the review instead.")
        amendment = RecordAmendment.objects.create(
            project_id=record.project_id, record=record, text=text, reason=reason, author=user,
            author_name=user.username, at=timezone.now(),
        )  # fmt: skip
        event(record.work_order, user, Kind.AMENDMENT, {"submission": [record.sequence, record.sequence]}, reason)
    return amendment


# --- requests -----------------------------------------------------------------------------------------------------


def _replayed(existing: ServiceRequest, user, sent: dict) -> ServiceRequest:
    if existing.requester_id == user.pk and all(getattr(existing, k) == v for k, v in sent.items()):
        return existing
    raise ServiceError(409, "request_id_conflict", "This request_id was already used for something else.")


def create_request(user, project: Project, *, request_id, work_order_id, kind, description, priority):
    """(request, created). A technician reports a defect or asks a question about the asset of an active order
    assigned to them. The same request_id with the same content returns the first request and changes nothing."""
    sent = {"source_order_id": work_order_id, "kind": kind, "description": description, "priority": priority}
    with transaction.atomic():
        project, _ = _begin(user, project.pk, "service.work_own")
        same_id = ServiceRequest.objects.filter(project=project, request_id=request_id)
        if existing := same_id.first():
            return _replayed(existing, user, sent), False
        asset_id = policy.active_orders(user, project).filter(pk=work_order_id).values_list("asset_id", flat=True)
        if not asset_id:
            raise ServiceError(404, "order_not_found", "You have no active work order with this id.")
        asset = _asset(asset_id[0], share=True)
        WorkOrder.objects.raw("SELECT id FROM work_order WHERE id = %s FOR SHARE", [work_order_id])[0]
        order = policy.active_orders(user, project).filter(pk=work_order_id).first()
        if order is None:  # reassigned or finished while we waited for its lock
            raise ServiceError(404, "order_not_found", "You have no active work order with this id.")
        try:
            with transaction.atomic():
                r = ServiceRequest.objects.create(
                    project=project, asset=asset, request_id=request_id, requester=user, requester_name=user.username,
                    context=_context(order, asset), **sent,
                )  # fmt: skip
        except IntegrityError:  # the same click arrived twice at once; the other one has committed
            existing = same_id.first()
            if existing is None:
                raise
            return _replayed(existing, user, sent), False
        event(r, user, Kind.CREATED, {"kind": [None, kind], "priority": [None, priority], "status": [None, r.status]})
    return r, True


def _check_open(r: ServiceRequest) -> None:
    if r.status not in ServiceRequest.OPEN:
        raise ServiceError(409, "already_decided", f"This request is already {r.get_status_display().lower()}.", r)


def decide(user, pk, row_version, decision: str, note: str = "", order: dict | None = None) -> ServiceRequest:
    """accept (defects: creates the corrective order in the same transaction), answer (clarifications), reject, or
    ask the requester something back. A manager can decide while a question is open, so nobody can block a request
    by not replying."""
    with transaction.atomic():
        refs = _refs(ServiceRequest, pk, "asset_id")
        project, role = _begin(user, refs["project_id"], "service.manage")
        asset = _asset(refs["asset_id"], share=True)
        r = _request(user, role, pk)
        _check_version(r, row_version)
        _check_open(r)
        if decision == "accept" and r.kind != ServiceRequest.Kind.DEFECT:
            raise ServiceError(400, "not_a_defect", "A question is answered; only a defect becomes a work order.")
        if decision == "answer" and r.kind != ServiceRequest.Kind.CLARIFICATION:
            raise ServiceError(400, "not_a_question", "A defect is accepted or rejected; only a question is answered.")
        if decision == "clarify" and r.status == R.NEEDS_CLARIFICATION:
            raise ServiceError(409, "already_asked", "The requester has not replied to the last question yet.", r)
        if decision != "accept" and not note:
            what = {"reject": "why it is rejected", "answer": "the answer", "clarify": "what you need to know"}
            raise ServiceError(400, "comment_required", f"Write {what[decision]}.")
        old = r.status
        r.status = {"accept": R.ACCEPTED, "answer": R.ANSWERED, "reject": R.REJECTED,
                    "clarify": R.NEEDS_CLARIFICATION}[decision]  # fmt: skip
        if decision != "clarify":
            r.decided_by, r.decided_by_name, r.decided_at = user, user.username, timezone.now()
            r.decision_note = note
        _save(r)
        event(r, user, Kind.QUESTION if decision == "clarify" else Kind.DECISION,
              {"status": [old, r.status.value]}, note)  # fmt: skip
        if decision == "accept":
            fields = dict(order or {})
            assignee = technician(project, fields.pop("assignee_id", None))
            title = fields.pop("title", "") or f"Repair: {r.description.splitlines()[0]}"[:200]
            fields = {"instructions": r.description, "priority": r.priority} | fields
            _create_order(user, project, asset, kind=WorkOrder.Kind.CORRECTIVE, title=title, assignee=assignee,
                          request=r, **fields)  # fmt: skip
    return r


def reply(user, pk, row_version, text: str) -> ServiceRequest:
    """The requester answers a question; the request goes back to the board."""
    with transaction.atomic():
        _, role = _begin(user, _refs(ServiceRequest, pk)["project_id"], "service.work_own")
        r = _request(user, role, pk)
        _check_version(r, row_version)
        if r.status != R.NEEDS_CLARIFICATION:
            raise ServiceError(409, "nothing_asked", "There is no open question on this request.", r)
        r.status = R.SUBMITTED
        _save(r)
        event(r, user, Kind.REPLY, {"status": [R.NEEDS_CLARIFICATION.value, R.SUBMITTED.value]}, text)
    return r


def withdraw(user, pk, row_version, reason: str = "") -> ServiceRequest:
    with transaction.atomic():
        _, role = _begin(user, _refs(ServiceRequest, pk)["project_id"], "service.work_own")
        r = _request(user, role, pk)
        _check_version(r, row_version)
        _check_open(r)
        old, r.status = r.status, R.WITHDRAWN
        _save(r)
        event(r, user, Kind.WITHDRAWN, {"status": [old, R.WITHDRAWN.value]}, reason)
    return r


# --- membership changes -------------------------------------------------------------------------------------------


def release_member(project: Project, member, actor, new_role: str | None, reason: str) -> dict:
    """What a member who stops being a technician, or stops being an owner or facility manager, no longer holds.
    Called by projects.members under the exclusive membership lock, in its transaction.

    Unfinished orders return to open and unassigned. An order awaiting review keeps its technician and its
    submission, so the review can finish. Nothing historical is changed."""
    cleared = {"unassigned_work_orders": 0, "cleared_responsibilities": 0}
    if new_role not in (Role.OWNER, Role.FACILITY_MANAGER):
        held = ServiceAsset.objects.select_for_update().filter(project=project, responsible=member)
        for asset in held.exclude(status=A.RETIRED).order_by("pk"):
            asset.responsible = None
            _save(asset)
            event(asset, actor, Kind.EDIT, {"responsible": [person(member), None]}, reason)
            cleared["cleared_responsibilities"] += 1
    if new_role != Role.TECHNICIAN:
        from .plans import release_default_assignee  # step 4c, before the orders

        cleared["cleared_plan_assignees"] = release_default_assignee(actor, project, member, reason)
        for order in (
            WorkOrder.objects.select_for_update()
            .filter(project=project, assignee=member, status__in=EDITABLE)
            .order_by("pk")
        ):
            changes = {"assignee": [person(member), None]}
            if order.status != W.OPEN:
                changes["status"] = [order.status, W.OPEN.value]
            order.assignee, order.status, order.started_at = None, W.OPEN, None
            _save(order)
            event(order, actor, Kind.ASSIGNMENT, changes, reason)
            cleared["unassigned_work_orders"] += 1
    return cleared

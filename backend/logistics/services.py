"""Logistics write operations (ADR-004). Callable without HTTP: each takes the acting user and checks the role itself.

Every operation runs in one transaction and:
1. takes the project membership lock shared, then re-checks the caller's role under it (a concurrent role change
   or removal either finishes first and is seen, or waits for this operation);
2. takes its row locks in the documented order (projects/locks.py);
3. re-checks everything it depends on under those locks: row_version, requirement status, task status, element
   identity, available stock, remaining quantity on a delivery line;
4. changes stock only by inserting a ledger row. The ledger trigger updates the derived counters in the same
   statement, and the CHECK constraints refuse any state the checks above should already have refused.

Double allocation of physical stock is impossible because every reservation and issue locks the material's
stock_balance row (FOR NO KEY UPDATE) and compares the request with the quantities under that lock, and because
reserved <= on_hand and reserved + issued <= required hold as constraints in PostgreSQL.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import uuid
from datetime import date

from django.db import IntegrityError, transaction
from django.db.models import F
from django.http import Http404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from bim.models import BimObject
from projects import access, audit, locks
from projects.models import Project, ProjectMembership
from tasks.models import Task, TaskEvent
from tasks.services import element_problem, event

from . import quantities
from .errors import LogisticsError
from .models import (
    CODE_PATTERN,
    Delivery,
    DeliveryLine,
    InventoryTxn,
    Material,
    StockBalance,
    Supplier,
    TaskMaterialRequirement,
    Unit,
)

log = logging.getLogger(__name__)

Kind = InventoryTxn.Kind
RS = TaskMaterialRequirement.Status
WORKER = ProjectMembership.Role.WORKER
UNSET = object()
MAX_NOTE = 2000
MAX_REASON = 2000
MAX_LINES = 200


# --- helpers ---------------------------------------------------------------------------------------------------


def normalize_code(value) -> str:
    if not isinstance(value, str):
        raise LogisticsError(400, "invalid_code", "code: must be text.", field="code")
    code = value.strip().upper()
    if not re.fullmatch(CODE_PATTERN, code):
        raise LogisticsError(
            400,
            "invalid_code",
            "code: 1-64 characters from A-Z, 0-9 and . _ / - (letters are stored in upper case).",
            field="code",
        )
    return code


def clean_text(value, field: str, max_len: int, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise LogisticsError(400, "invalid_text", f"{field}: must be text.", field=field)
    if "\x00" in value:
        raise LogisticsError(400, "invalid_text", f"{field}: must not contain NUL characters.", field=field)
    value = value.strip()
    if len(value) > max_len:
        raise LogisticsError(400, "invalid_text", f"{field}: at most {max_len} characters.", field=field)
    if required and not value:
        raise LogisticsError(400, "required", f"{field}: this field is required.", field=field)
    return value


def check_row_version(row, row_version, what: str) -> None:
    if type(row_version) is not int:
        raise LogisticsError(400, "row_version_required", f"Send the {what}'s row_version as an integer.")
    if row_version != row.row_version:
        raise LogisticsError(409, "stale", f"The {what} was changed by someone else. Reload it and try again.")


def lock_membership_and_require(user, project: Project, capability: str) -> str:
    locks.membership(project.pk, shared=True)
    return access.require(user, project, capability)


def task_role(user, task: Task) -> str:
    """The caller's role for a task's materials: non-members, and workers asking about a task not assigned to
    them, get 404 (the task's existence is not revealed)."""
    role = access.role_in(user, task.project)
    if role is None or (role == WORKER and task.assignee_id != user.pk):
        raise Http404
    return role


def require_for_task(user, task: Task, capability: str) -> str:
    """task_role, then the capability (403 for members without it). Call under the membership lock."""
    role = task_role(user, task)
    if role not in access.CAN[capability]:
        raise PermissionDenied(access.MESSAGES[capability])
    return role


def element_issue(obj: BimObject) -> str | None:
    if obj.status == BimObject.Status.REMOVED:
        return "removed"
    if obj.needs_review:
        return "needs_review"
    return None


def material_ref(m: Material) -> dict:
    return {"code": m.code, "name": m.name, "unit": m.unit}


def lock_balance(material_id) -> StockBalance:
    return StockBalance.objects.select_for_update(no_key=True).get(material_id=material_id)


def lock_requirement(project: Project, requirement_id) -> TaskMaterialRequirement:
    req = (
        TaskMaterialRequirement.objects.select_for_update(no_key=True, of=("self",))
        .select_related("material", "task")
        .filter(pk=requirement_id, project=project)
        .first()
        if is_uuid(requirement_id)
        else None
    )
    if req is None:
        raise LogisticsError(404, "requirement_not_found", "This material requirement is not in the project.")
    return req


def lock_line(project: Project, line_id) -> DeliveryLine:
    line = (
        DeliveryLine.objects.select_for_update(no_key=True, of=("self",))
        .select_related("material")
        .filter(pk=line_id, project=project)
        .first()
        if is_uuid(line_id)
        else None
    )
    if line is None:
        raise LogisticsError(404, "delivery_line_not_found", "This delivery line is not in the project.")
    return line


def bump(model, pk) -> None:
    """Increments row_version without touching the ledger-derived counters."""
    model.objects.filter(pk=pk).update(row_version=F("row_version") + 1, updated_at=timezone.now())


def request_digest(**payload) -> str:
    canonical = json.dumps({k: (str(v) if v is not None else None) for k, v in payload.items()}, sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


def parse_request_id(value) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise LogisticsError(
            400, "request_id_required", "Send a request_id (a UUID made once per submission).", field="request_id"
        ) from exc


def replayed(project: Project, request_id, digest: str) -> InventoryTxn | None:
    """The earlier transaction for this request id, if the same request was already applied.

    The same id with a different payload is refused: it never returns an unrelated earlier result.
    """
    if request_id is None:
        return None
    prior = InventoryTxn.objects.filter(project=project, request_id=request_id).first()
    if prior is None:
        return None
    if prior.request_hash != digest:
        raise LogisticsError(
            409, "request_id_reused", "This request id was already used for a different stock movement."
        )
    return prior


def insert_txn(user, project: Project, material: Material, kind: str, *, on_hand=0, reserved=0, issued=0,
               requirement=None, line=None, reason="", request_id=None, digest="",
               source_import=None) -> InventoryTxn:  # fmt: skip
    try:
        with transaction.atomic():  # savepoint: a lost race on the request id must not abort the outer transaction
            return InventoryTxn.objects.create(
                project=project,
                material=material,
                kind=kind,
                on_hand_delta=on_hand,
                reserved_delta=reserved,
                issued_delta=issued,
                requirement=requirement,
                delivery_line=line,
                source_import=source_import,
                reason=reason,
                actor=user,
                actor_name=user.username if user is not None else "system",
                at=timezone.now(),
                request_id=request_id,
                request_hash=digest,
                ai_proposal=audit.current_proposal(),
            )
    except IntegrityError as exc:
        if request_id is not None and (prior := replayed(project, request_id, digest)) is not None:
            raise Replayed(prior) from exc
        # The checks above run under the locks that make these impossible; this is a safety net, not a path.
        log.warning("inventory constraint refused a checked movement: %s", exc)
        raise LogisticsError(409, "stock_conflict", "The stock changed meanwhile. Reload and try again.") from exc


class Replayed(Exception):  # noqa: N818 - control flow, not an error
    def __init__(self, txn: InventoryTxn):
        super().__init__("replayed")
        self.txn = txn


def material_event(task: Task, user, material: Material, changes: dict, comment: str = "") -> None:
    """A requirement change in the task's history: quantities, statuses and the shared review comment only."""
    event(task, user, TaskEvent.Kind.MATERIALS, {"material": material_ref(material), **changes}, comment)


# --- catalog -----------------------------------------------------------------------------------------------------


MATERIAL_TEXT = {"name": 200, "description": 2000, "category": 100, "manufacturer": 200, "manufacturer_code": 64}


def create_material(user, project: Project, *, code, name, unit, category="", description="", manufacturer="",
                    manufacturer_code="") -> Material:  # fmt: skip
    code = normalize_code(code)
    if unit not in Unit.values:
        raise LogisticsError(400, "invalid_unit", f"unit: one of {', '.join(Unit.values)}.", field="unit")
    values = {
        "name": clean_text(name, "name", 200, required=True),
        "description": clean_text(description, "description", 2000),
        "category": clean_text(category, "category", 100),
        "manufacturer": clean_text(manufacturer, "manufacturer", 200),
        "manufacturer_code": clean_text(manufacturer_code, "manufacturer_code", 64),
    }
    with transaction.atomic():
        lock_membership_and_require(user, project, "materials.manage")
        try:
            with transaction.atomic():
                return Material.objects.create(project=project, code=code, unit=unit, created_by=user, **values)
        except IntegrityError as exc:
            raise LogisticsError(409, "duplicate_code", f"A material with code {code} already exists.") from exc


def material_in_use(material_id) -> bool:
    return (
        TaskMaterialRequirement.objects.filter(material_id=material_id).exists()
        or DeliveryLine.objects.filter(material_id=material_id).exists()
        or InventoryTxn.objects.filter(material_id=material_id).exists()
    )


def update_material(user, project: Project, material_id, row_version, fields: dict) -> Material:
    """Edit catalog fields, the code, the unit (only while unused) or archive/restore (`archived`)."""
    with transaction.atomic():
        lock_membership_and_require(user, project, "materials.manage")
        m = Material.objects.select_for_update(no_key=True).filter(pk=material_id, project=project).first()
        if m is None:
            raise LogisticsError(404, "material_not_found", "This material is not in the project.")
        check_row_version(m, row_version, "material")
        changed = []
        for name, max_len in MATERIAL_TEXT.items():
            if name in fields:
                value = clean_text(fields[name], name, max_len, required=name == "name")
                if value != getattr(m, name):
                    setattr(m, name, value)
                    changed.append(name)
        if "code" in fields and (code := normalize_code(fields["code"])) != m.code:
            m.code = code
            changed.append("code")
        if "unit" in fields and fields["unit"] != m.unit:
            if fields["unit"] not in Unit.values:
                raise LogisticsError(400, "invalid_unit", f"unit: one of {', '.join(Unit.values)}.", field="unit")
            if material_in_use(m.pk):
                raise LogisticsError(409, "unit_in_use", "The unit cannot change once the material is in use.")
            m.unit = fields["unit"]
            changed.append("unit")
        if "archived" in fields:
            if not isinstance(fields["archived"], bool):
                raise LogisticsError(400, "invalid_value", "archived: true or false.", field="archived")
            if fields["archived"] != (m.archived_at is not None):
                m.archived_at = timezone.now() if fields["archived"] else None
                changed.append("archived_at")
        if not changed:
            return m
        m.row_version += 1
        try:
            with transaction.atomic():
                m.save(update_fields=[*changed, "row_version", "updated_at"])
        except IntegrityError as exc:
            if "unit cannot change" in str(exc):  # the trigger's backstop; the locks above make this unreachable
                raise LogisticsError(409, "unit_in_use", "The unit cannot change once the material is in use.") from exc
            raise LogisticsError(409, "duplicate_code", f"A material with code {m.code} already exists.") from exc
    return m


# --- suppliers and deliveries ------------------------------------------------------------------------------------


def create_supplier(user, project: Project, name) -> Supplier:
    name = clean_text(name, "name", 200, required=True)
    with transaction.atomic():
        lock_membership_and_require(user, project, "commercial.manage")
        try:
            with transaction.atomic():
                return Supplier.objects.create(project=project, name=name, created_by=user)
        except IntegrityError as exc:
            raise LogisticsError(409, "duplicate_supplier", "A supplier with this name already exists.") from exc


DATE_RANGE_DAYS = 731  # expected dates within two years of today, as in the Excel import


def parse_date(value, field: str) -> date:
    parsed = value if isinstance(value, date) else None
    if isinstance(value, str) and len(value) == 10:
        with contextlib.suppress(ValueError):
            parsed = date.fromisoformat(value)
    if parsed is None:
        raise LogisticsError(400, "invalid_date", f"{field}: a date like 2026-12-31.", field=field)
    if abs((parsed - timezone.localdate()).days) > DATE_RANGE_DAYS:
        raise LogisticsError(400, "invalid_date", f"{field}: must be within two years of today.", field=field)
    return parsed


def create_delivery(user, project: Project, *, supplier_id, reference, lines, note="") -> Delivery:
    """An expected delivery with its lines. Nothing is received yet: receipts are recorded one by one."""
    reference = clean_text(reference, "reference", 64, required=True)
    note = clean_text(note, "note", MAX_NOTE)
    if not isinstance(lines, list) or not lines:
        raise LogisticsError(400, "lines_required", "lines: at least one line.", field="lines")
    if len(lines) > MAX_LINES:
        raise LogisticsError(400, "too_many_lines", f"lines: at most {MAX_LINES}.", field="lines")
    with transaction.atomic():
        lock_membership_and_require(user, project, "commercial.manage")
        supplier = in_project(Supplier, project, supplier_id)
        if supplier is None:
            raise LogisticsError(404, "supplier_not_found", "This supplier is not in the project.")
        material_ids = []
        for i, line in enumerate(lines):
            if not isinstance(line, dict):
                raise LogisticsError(400, "invalid_line", f"lines[{i}]: must be an object.", field="lines")
            material_ids.append(str(line.get("material_id")))
        locks.materials_for_share([i for i in material_ids if is_uuid(i)])
        materials = {str(m.pk): m for m in Material.objects.filter(project=project, pk__in=[
            i for i in material_ids if is_uuid(i)])}  # fmt: skip
        if len(set(material_ids)) != len(material_ids):
            raise LogisticsError(400, "duplicate_line", "lines: each material at most once per delivery.")
        rows = []
        for i, line in enumerate(lines):
            m = materials.get(material_ids[i])
            if m is None:
                raise LogisticsError(404, "material_not_found", f"lines[{i}]: this material is not in the project.")
            if m.archived_at is not None:
                raise LogisticsError(409, "material_archived", f"lines[{i}]: {m.code} is archived.")
            rows.append(
                DeliveryLine(
                    project=project,
                    material=m,
                    ordered_quantity=quantities.quantity(
                        line.get("ordered_quantity"), m.unit, field=f"lines[{i}].ordered_quantity"
                    ),
                    expected_date=parse_date(line.get("expected_date"), f"lines[{i}].expected_date"),
                    unit_price=quantities.price(line.get("unit_price"), field=f"lines[{i}].unit_price"),
                )  # fmt: skip
            )
        try:
            with transaction.atomic():
                delivery = Delivery.objects.create(
                    project=project, supplier=supplier, reference=reference, note=note, created_by=user
                )
        except IntegrityError as exc:
            raise LogisticsError(409, "duplicate_reference", "A delivery with this reference already exists.") from exc
        for row in rows:
            row.delivery = delivery
        DeliveryLine.objects.bulk_create(rows)
    return delivery


def in_project(model, project: Project, pk):
    """The row of this project with this id, or None (also for a malformed id)."""
    return model.objects.filter(pk=pk, project=project).first() if is_uuid(pk) else None


def is_uuid(value) -> bool:
    if not isinstance(value, (str, uuid.UUID)):
        return False
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def update_delivery_line(user, project: Project, line_id, row_version, *, expected_date=UNSET, close=False,
                         close_reason="") -> DeliveryLine:  # fmt: skip
    """Change the expected date (supplier delays) or close the line: the rest will not come."""
    with transaction.atomic():
        lock_membership_and_require(user, project, "commercial.manage")
        line = lock_line(project, line_id)
        check_row_version(line, row_version, "delivery line")
        fields = []
        if expected_date is not UNSET:
            new = parse_date(expected_date, "expected_date")
            if line.closed_at is not None:
                raise LogisticsError(409, "line_closed", "This delivery line is closed.")
            if new != line.expected_date:
                line.expected_date = new
                fields.append("expected_date")
        if close:
            if line.closed_at is not None:
                raise LogisticsError(409, "line_closed", "This delivery line is already closed.")
            line.closed_at = timezone.now()
            line.close_reason = clean_text(close_reason, "close_reason", MAX_REASON, required=True)
            fields += ["closed_at", "close_reason"]
        if fields:
            line.row_version += 1
            line.save(update_fields=[*fields, "row_version", "updated_at"])
    return line


# --- stock movements ---------------------------------------------------------------------------------------------


def post_transaction(
    user,
    project: Project,
    *,
    kind: str,
    quantity,
    request_id,
    requirement_id=None,
    delivery_line_id=None,
    material_id=None,
    row_version=None,
    reason="",
) -> tuple[InventoryTxn, bool]:
    """Record one stock movement. Returns (the ledger row, whether it was an earlier identical request)."""
    request_id = parse_request_id(request_id)
    reason = clean_text(reason, "reason", MAX_REASON)
    handlers = {
        Kind.RECEIPT: lambda: _receipt(user, project, delivery_line_id, quantity, row_version, request_id, reason),
        Kind.CORRECTION: lambda: _correction(
            user, project, material_id, delivery_line_id, quantity, row_version, request_id, reason
        ),
        Kind.RESERVE: lambda: _on_requirement(user, project, Kind.RESERVE, requirement_id, quantity, row_version,
                                              request_id, reason),
        Kind.RELEASE: lambda: _on_requirement(user, project, Kind.RELEASE, requirement_id, quantity, row_version,
                                              request_id, reason),
        Kind.ISSUE: lambda: _on_requirement(user, project, Kind.ISSUE, requirement_id, quantity, row_version,
                                            request_id, reason),
        Kind.RETURN: lambda: _on_requirement(user, project, Kind.RETURN, requirement_id, quantity, row_version,
                                             request_id, reason),
    }  # fmt: skip
    if kind not in handlers:
        raise LogisticsError(
            400, "invalid_kind", f"kind: one of {', '.join(handlers)} (opening stock comes from an import)."
        )
    try:
        return handlers[kind](), False
    except Replayed as r:
        return r.txn, True


def _receipt(user, project, line_id, quantity, row_version, request_id, reason) -> InventoryTxn:
    with transaction.atomic():
        lock_membership_and_require(user, project, "inventory.manage")
        line = lock_line(project, line_id)
        balance = lock_balance(line.material_id)
        q = quantities.quantity(quantity, line.material.unit)
        digest = request_digest(kind=Kind.RECEIPT, line=line.pk, quantity=q, reason=reason)
        if prior := replayed(project, request_id, digest):
            raise Replayed(prior)
        check_row_version(line, row_version, "delivery line")
        if line.closed_at is not None:
            raise LogisticsError(409, "line_closed", "This delivery line is closed; nothing more is expected.")
        remaining = line.ordered_quantity - line.received_quantity
        if q > remaining:
            raise LogisticsError(
                409,
                "over_receipt",
                f"Only {quantities.text(remaining)} {line.material.unit} are still expected on this line. "
                "Record extra goods as a stock correction.",
                remaining=quantities.text(remaining),
            )
        txn = insert_txn(user, project, line.material, Kind.RECEIPT, on_hand=q, line=line, reason=reason,
                         request_id=request_id, digest=digest)  # fmt: skip
        bump(DeliveryLine, line.pk)
        del balance  # locked for the duration of the transaction; the trigger updates it
    return txn


def _correction(user, project, material_id, line_id, quantity, row_version, request_id, reason) -> InventoryTxn:
    with transaction.atomic():
        lock_membership_and_require(user, project, "inventory.manage")
        line = None
        if line_id is not None:
            line = lock_line(project, line_id)
            material = line.material
            if material_id is not None and str(material_id) != str(material.pk):
                raise LogisticsError(400, "material_mismatch", "The delivery line is for another material.")
        else:
            material = in_project(Material, project, material_id)
            if material is None:
                raise LogisticsError(404, "material_not_found", "This material is not in the project.")
            locks.materials_for_share([material.pk])  # its unit cannot change while this is checked against it
        balance = lock_balance(material.pk)
        q = quantities.quantity(quantity, material.unit, signed=True)
        digest = request_digest(kind=Kind.CORRECTION, material=material.pk, line=line and line.pk, quantity=q,
                                reason=reason)  # fmt: skip
        if prior := replayed(project, request_id, digest):
            raise Replayed(prior)
        if not reason:
            raise LogisticsError(400, "reason_required", "Say why the stock is corrected.", field="reason")
        if line is not None:
            check_row_version(line, row_version, "delivery line")
            if q > 0:
                raise LogisticsError(
                    400, "invalid_quantity", "A correction on a delivery line can only take back received goods."
                )
            if line.received_quantity + q < 0:
                raise LogisticsError(
                    409,
                    "below_received",
                    f"Only {quantities.text(line.received_quantity)} were received on this line.",
                    received=quantities.text(line.received_quantity),
                )
        if balance.on_hand + q < balance.reserved:
            raise LogisticsError(
                409,
                "below_reserved",
                f"{quantities.text(balance.reserved)} {material.unit} are reserved: release reservations before "
                "removing reserved stock.",
                on_hand=quantities.text(balance.on_hand),
                reserved=quantities.text(balance.reserved),
            )
        txn = insert_txn(user, project, material, Kind.CORRECTION, on_hand=q, line=line, reason=reason,
                         request_id=request_id, digest=digest)  # fmt: skip
        if line is not None:
            bump(DeliveryLine, line.pk)
    return txn


def _on_requirement(user, project, kind, requirement_id, quantity, row_version, request_id, reason) -> InventoryTxn:
    """Reserve, release, issue or return for one requirement."""
    req0 = (
        TaskMaterialRequirement.objects.select_related("task__bim_object")
        .filter(pk=requirement_id, project=project)
        .first()
        if is_uuid(requirement_id)
        else None
    )
    commits = kind in (Kind.RESERVE, Kind.ISSUE)  # these direct stock at the task: task and element must be valid
    with transaction.atomic():
        lock_membership_and_require(user, project, "inventory.manage")
        if req0 is None:
            raise LogisticsError(404, "requirement_not_found", "This material requirement is not in the project.")
        task_status = None
        if commits:
            locks.model_for_share(req0.task.bim_object.model_id)  # waits for an ingestion that may flag the element
            task_status = locks.task_for_share(req0.task_id)
        req = lock_requirement(project, req0.pk)
        balance = lock_balance(req.material_id)
        material = req.material
        q = quantities.quantity(quantity, material.unit)
        digest = request_digest(kind=kind, requirement=req.pk, quantity=q, reason=reason)
        if prior := replayed(project, request_id, digest):
            raise Replayed(prior)
        check_row_version(req, row_version, "requirement")
        unit = material.unit
        if commits:
            if req.status != RS.APPROVED:
                raise LogisticsError(
                    409, "not_approved", "Only an approved requirement can have stock reserved or issued."
                )
            if task_status == Task.Status.COMPLETED:
                raise LogisticsError(409, "task_completed", "The task is completed: no new reservations or issues.")
            obj = BimObject.objects.get(pk=req0.task.bim_object_id)
            if problem := element_problem(obj):
                raise LogisticsError(problem.status, problem.code, problem.detail)
        if kind == Kind.RESERVE:
            missing = req.required_quantity - req.reserved_quantity - req.issued_quantity
            if q > missing:
                raise LogisticsError(
                    409,
                    "over_reservation",
                    f"Only {quantities.text(missing)} {unit} are still missing for this requirement.",
                    missing=quantities.text(missing),
                )
            if q > balance.available:
                raise LogisticsError(
                    409,
                    "insufficient_stock",
                    f"Only {quantities.text(balance.available)} {unit} are available.",
                    available=quantities.text(balance.available),
                )
            deltas = {"reserved": q}
        elif kind == Kind.RELEASE:
            if q > req.reserved_quantity:
                raise LogisticsError(
                    409,
                    "over_release",
                    f"Only {quantities.text(req.reserved_quantity)} {unit} are reserved.",
                    reserved=quantities.text(req.reserved_quantity),
                )
            deltas = {"reserved": -q}
        elif kind == Kind.ISSUE:
            if q > req.reserved_quantity:
                raise LogisticsError(
                    409,
                    "not_reserved",
                    f"Only {quantities.text(req.reserved_quantity)} {unit} are reserved; reserve before issuing.",
                    reserved=quantities.text(req.reserved_quantity),
                )
            deltas = {"on_hand": -q, "reserved": -q, "issued": q}
        else:  # return
            if not reason:
                raise LogisticsError(400, "reason_required", "Say why the material comes back.", field="reason")
            if q > req.issued_quantity:
                raise LogisticsError(
                    409,
                    "over_return",
                    f"Only {quantities.text(req.issued_quantity)} {unit} were issued.",
                    issued=quantities.text(req.issued_quantity),
                )
            deltas = {"on_hand": q, "issued": -q}
        txn = insert_txn(user, project, material, kind, requirement=req, reason=reason, request_id=request_id,
                         digest=digest, **deltas)  # fmt: skip
        bump(TaskMaterialRequirement, req.pk)
        del balance
    return txn


def record_opening_stock(user, project: Project, material_id, quantity, *, reason="Opening stock",
                         request_id=None) -> InventoryTxn:  # fmt: skip
    """First stock of a material without any stock history (used by the Excel import and demo data)."""
    with transaction.atomic():
        lock_membership_and_require(user, project, "inventory.manage")
        material = in_project(Material, project, material_id)
        if material is None:
            raise LogisticsError(404, "material_not_found", "This material is not in the project.")
        locks.materials_for_share([material.pk])
        lock_balance(material.pk)
        if material.archived_at is not None:
            raise LogisticsError(409, "material_archived", f"{material.code} is archived.")
        q = quantities.quantity(quantity, material.unit)
        if InventoryTxn.objects.filter(material=material).exists():
            raise LogisticsError(
                409, "has_history", f"{material.code} already has stock history; record a correction instead."
            )
        digest = request_digest(kind=Kind.OPENING, material=material.pk, quantity=q, reason=reason)
        return insert_txn(user, project, material, Kind.OPENING, on_hand=q, reason=reason, request_id=request_id,
                          digest=digest)  # fmt: skip


# --- requirements ------------------------------------------------------------------------------------------------


def _visible_task(user, task_id) -> Task:
    task = Task.objects.select_related("project", "bim_object").filter(pk=task_id).first() if is_uuid(task_id) else None
    if task is None or access.role_in(user, task.project) is None:
        raise Http404
    return task


def _locked_task(task_id) -> Task:
    return Task.objects.select_for_update(of=("self",)).select_related("project", "bim_object").get(pk=task_id)


def add_requirement(user, task_id, *, material_id, quantity, note="") -> TaskMaterialRequirement:
    note = clean_text(note, "note", MAX_NOTE)
    task0 = _visible_task(user, task_id)
    project = task0.project
    with transaction.atomic():
        locks.membership(project.pk, shared=True)
        require_for_task(user, task0, "requirements.manage")
        locks.model_for_share(task0.bim_object.model_id)
        material = in_project(Material, project, material_id)
        if material is None:
            raise LogisticsError(404, "material_not_found", "This material is not in the project.")
        locks.materials_for_share([material.pk])
        material.refresh_from_db(fields=["archived_at", "unit"])
        task = _locked_task(task0.pk)
        if task.status == Task.Status.COMPLETED:
            raise LogisticsError(409, "task_completed", "The task is completed; reopen it to change its materials.")
        task.bim_object.refresh_from_db(fields=["status", "needs_review"])
        if problem := element_problem(task.bim_object):
            raise LogisticsError(problem.status, problem.code, problem.detail)
        if material.archived_at is not None:
            raise LogisticsError(409, "material_archived", f"{material.code} is archived.")
        q = quantities.quantity(quantity, material.unit)
        if TaskMaterialRequirement.objects.filter(task=task, material=material).exclude(status=RS.CANCELLED).exists():
            raise LogisticsError(
                409, "duplicate_requirement", f"The task already has a requirement for {material.code}; change it."
            )
        if task.materials_not_required:
            task.materials_not_required = False
            task.row_version += 1
            task.save(update_fields=["materials_not_required", "row_version", "updated_at"])
            event(task, user, TaskEvent.Kind.EDIT, {"materials_not_required": [True, False]})
        req = TaskMaterialRequirement.objects.create(
            project=project, task=task, material=material, required_quantity=q, note=note, created_by=user,
            updated_by=user,
        )  # fmt: skip
        material_event(task, user, material, {"action": "added", "quantity": [None, quantities.text(q)],
                                              "status": [None, req.status]})  # fmt: skip
    return req


def _visible_requirement(user, requirement_id) -> TaskMaterialRequirement:
    req0 = (
        TaskMaterialRequirement.objects.select_related("task__project").filter(pk=requirement_id).first()
        if is_uuid(requirement_id)
        else None
    )
    if req0 is None or access.role_in(user, req0.task.project) is None:
        raise Http404
    return req0


def update_requirement(user, requirement_id, row_version, *, quantity=UNSET, note=UNSET) -> TaskMaterialRequirement:
    """Change the quantity (back to review; a lower quantity releases the reservation above it) or the note."""
    req0 = _visible_requirement(user, requirement_id)
    project = req0.task.project
    with transaction.atomic():
        locks.membership(project.pk, shared=True)
        require_for_task(user, req0.task, "requirements.manage")
        task = _locked_task(req0.task_id)
        req = lock_requirement(project, req0.pk)
        check_row_version(req, row_version, "requirement")
        if req.status == RS.CANCELLED:
            raise LogisticsError(409, "cancelled", "This requirement is cancelled.")
        if task.status == Task.Status.COMPLETED:
            raise LogisticsError(409, "task_completed", "The task is completed; reopen it to change its materials.")
        material = req.material
        changes, fields = {}, []
        if quantity is not UNSET:
            q = quantities.quantity(quantity, material.unit)
            if q != req.required_quantity:
                if q < req.issued_quantity:
                    raise LogisticsError(
                        409,
                        "below_issued",
                        f"{quantities.text(req.issued_quantity)} {material.unit} were already issued; Logistics must "
                        "record a return first.",
                        issued=quantities.text(req.issued_quantity),
                    )
                excess = req.reserved_quantity + req.issued_quantity - q
                if excess > 0:
                    lock_balance(material.pk)
                    insert_txn(
                        user, project, material, Kind.RELEASE, reserved=-excess, requirement=req,
                        reason=f"Requirement lowered from {quantities.text(req.required_quantity)} to "
                        f"{quantities.text(q)} by {user.username}.",
                    )  # fmt: skip
                    changes["released"] = quantities.text(excess)
                changes["quantity"] = [quantities.text(req.required_quantity), quantities.text(q)]
                req.required_quantity = q
                fields.append("required_quantity")
                if req.status != RS.PENDING_REVIEW:
                    changes["status"] = [req.status, RS.PENDING_REVIEW]
                    req.status = RS.PENDING_REVIEW
                req.review_comment, req.reviewed_by, req.reviewed_at = "", None, None
                fields += ["status", "review_comment", "reviewed_by", "reviewed_at"]
        if note is not UNSET:
            new_note = clean_text(note, "note", MAX_NOTE)
            if new_note != req.note:
                changes["note"] = [req.note, new_note]
                req.note = new_note
                fields.append("note")
        if not changes:
            return req
        req.updated_by = user
        req.row_version += 1
        req.save(update_fields=[*fields, "updated_by", "row_version", "updated_at"])
        material_event(task, user, material, {"action": "changed", **changes})
    req.refresh_from_db()
    return req


def cancel_requirement(user, requirement_id, row_version) -> TaskMaterialRequirement:
    """Cancel a requirement; its reservation is released. Refused while anything is issued (return it first)."""
    req0 = _visible_requirement(user, requirement_id)
    project = req0.task.project
    with transaction.atomic():
        locks.membership(project.pk, shared=True)
        require_for_task(user, req0.task, "requirements.manage")
        task = _locked_task(req0.task_id)
        req = lock_requirement(project, req0.pk)
        check_row_version(req, row_version, "requirement")
        if req.status == RS.CANCELLED:
            raise LogisticsError(409, "cancelled", "This requirement is already cancelled.")
        if req.issued_quantity > 0:
            raise LogisticsError(
                409,
                "has_issued",
                f"{quantities.text(req.issued_quantity)} {req.material.unit} were issued; Logistics must record a "
                "return first.",
                issued=quantities.text(req.issued_quantity),
            )
        changes = {"action": "cancelled", "status": [req.status, RS.CANCELLED]}
        if req.reserved_quantity > 0:
            lock_balance(req.material_id)
            insert_txn(
                user, project, req.material, Kind.RELEASE, reserved=-req.reserved_quantity, requirement=req,
                reason=f"Requirement cancelled by {user.username}.",
            )  # fmt: skip
            changes["released"] = quantities.text(req.reserved_quantity)
        req.status = RS.CANCELLED
        req.updated_by = user
        req.row_version += 1
        req.save(update_fields=["status", "updated_by", "row_version", "updated_at"])
        material_event(task, user, req.material, changes)
    req.refresh_from_db()
    return req


DECISIONS = {"approve": RS.APPROVED, "request_changes": RS.CHANGES_REQUESTED}


def review_requirement(user, requirement_id, row_version, decision, comment="") -> TaskMaterialRequirement:
    """Logistics approves a requirement or asks the manager to change it (with a comment). Quantities stay."""
    if decision not in DECISIONS:
        raise LogisticsError(400, "invalid_decision", "decision: approve or request_changes.", field="decision")
    comment = clean_text(comment, "comment", MAX_NOTE, required=decision == "request_changes")
    req0 = _visible_requirement(user, requirement_id)
    project = req0.task.project
    with transaction.atomic():
        locks.membership(project.pk, shared=True)
        require_for_task(user, req0.task, "requirements.review")
        task = _locked_task(req0.task_id)
        req = lock_requirement(project, req0.pk)
        check_row_version(req, row_version, "requirement")
        if req.status != RS.PENDING_REVIEW:
            raise LogisticsError(409, "not_pending", "Only a requirement awaiting review can be reviewed.")
        new = DECISIONS[decision]
        changes = {"action": decision, "status": [req.status, new]}
        req.status, req.review_comment, req.reviewed_by, req.reviewed_at = new, comment, user, timezone.now()
        req.row_version += 1
        req.save(update_fields=["status", "review_comment", "reviewed_by", "reviewed_at", "row_version", "updated_at"])
        material_event(task, user, req.material, changes, comment)
    req.refresh_from_db()
    return req

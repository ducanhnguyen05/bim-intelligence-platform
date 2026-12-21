"""REST API for service management: thin views over policy.py (who sees what), read.py and services.py (ADR-006).

Conventions as elsewhere: session + CSRF, JSON object bodies, paginated lists, row_version on every change, and 4xx
with {code, detail} for refused operations. A stale or otherwise conflicting change also returns the row as it is now.
The caller's access is checked before the body is looked at.
"""

from __future__ import annotations

import uuid
from datetime import date

from django.db.models import Q
from django.http import Http404
from rest_framework.exceptions import ParseError, PermissionDenied
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from projects import access
from projects.api import checked_text, json_object, optional_text, required_text

from . import plans as plan_services
from . import policy, read, services
from .models import CompletionRecord, Condition, MaintenancePlan, Priority, ServiceAsset, ServiceRequest, WorkOrder
from .services import ServiceError

A = ServiceAsset.Status
MAX_TEXT = 10_000
MAX_COMMENT = 2000
MAX_MINUTES = 14_400  # ten days


class Pagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 200


def current_row(error: ServiceError, user) -> dict:
    """The conflicting row as the caller may see it now, or nothing when they no longer may."""
    if isinstance(error.row, MaintenancePlan):
        try:
            return {"plan": read.plan_detail(user, plan_services.visible_plan(user, error.row.pk))}
        except (Http404, PermissionDenied):
            return {}
    key, show = {
        ServiceAsset: ("asset", policy.visible_asset),
        WorkOrder: ("work_order", policy.visible_order),
        ServiceRequest: ("request", policy.visible_request),
    }[type(error.row)]
    detail = {"asset": read.asset_detail, "work_order": read.order_detail, "request": read.request_detail}[key]
    row, role = show(user, error.row.pk)
    return {key: detail(user, row, role)}


class ServiceView(APIView):
    def handle_exception(self, exc):
        if not isinstance(exc, ServiceError):
            return super().handle_exception(exc)
        body = {"code": exc.code, "detail": exc.detail}
        if exc.items is not None:
            body["items"] = exc.items
        if exc.row is not None:
            body |= current_row(exc, self.request.user)
        return Response(body, status=exc.status)

    def paginated(self, qs, request, render):
        paginator = Pagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(render(page))

    def project_and_role(self, request, pk, capability="service.view"):
        project = access.get_project(request.user, pk)
        return project, access.require(request.user, project, capability)


# --- request values -----------------------------------------------------------------------------------------------


def to_uuid(field, value) -> uuid.UUID:
    try:
        return uuid.UUID(value if isinstance(value, str) else "")
    except ValueError as exc:
        raise ParseError({field: "Must be an id."}) from exc


def to_date(field, value, required=False) -> date | None:
    if value in (None, "") and not required:
        return None
    if isinstance(value, str) and len(value) == 10:
        try:
            day = date.fromisoformat(value)
        except ValueError:
            day = None
        if day is not None and day >= services.EARLIEST:
            return day
    raise ParseError({field: "Must be a date like 2026-12-31."})


def to_choice(field, value, choices) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ParseError({field: f"Must be one of: {', '.join(choices)}."})
    return value


def to_user_id(field, value):
    if value is None or (type(value) is int and 0 < value < 2**31):
        return value
    raise ParseError({field: "Must be a user id or null."})


def to_bool(field, value) -> bool:
    if not isinstance(value, bool):
        raise ParseError({field: "Must be true or false."})
    return value


def to_objects(field, value, limit) -> list[dict]:
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise ParseError({field: "Must be a list of objects."})
    if len(value) > limit:
        raise ParseError({field: f"At most {limit} items."})
    return value


def row_version(data) -> int:
    value = data.get("row_version")
    if type(value) is not int:
        raise ParseError({"row_version": "Send the row_version you saw, as an integer."})
    return value


def text(data, field, limit=MAX_COMMENT) -> str:
    return optional_text(data, field, limit).strip()


def checklist(value) -> list[dict]:
    out = []
    for item in to_objects("checklist", value, services.MAX_CHECKLIST):
        out.append(
            {"text": required_text(item, "text", 300), "mandatory": to_bool("mandatory", item.get("mandatory", True))}
        )
    return out


def checklist_results(value) -> dict[int, dict]:
    out = {}
    for item in to_objects("checklist", value, services.MAX_CHECKLIST):
        number = item.get("id")
        if type(number) is not int or number in out:
            raise ParseError({"checklist": "Each result needs the id of a different checklist item."})
        out[number] = {
            "result": to_choice("result", item.get("result"), services.RESULTS),
            "note": text(item, "note", 1000),
        }
    return out


# Parsers of optional fields: only the fields that were sent are returned.
ASSET_FIELDS = {
    **{f: (lambda d, f, n=n: checked_text(f, d[f], n).strip()) for f, n in services.ASSET_TEXT.items()},
    **dict.fromkeys(services.ASSET_DATES, lambda d, f: to_date(f, d[f])),
    "status": lambda d, f: to_choice(f, d[f], (A.IN_SERVICE.value, A.OUT_OF_SERVICE.value)),
    "condition": lambda d, f: to_choice(f, d[f], Condition.values),
    "criticality": lambda d, f: to_choice(f, d[f], ServiceAsset.Criticality.values),
    "responsible_id": lambda d, f: to_user_id(f, d[f]),
}
ORDER_FIELDS = {
    "title": lambda d, f: required_text(d, f, 200),
    "instructions": lambda d, f: text(d, f, MAX_TEXT),
    "checklist": lambda d, f: checklist(d[f]),
    "priority": lambda d, f: to_choice(f, d[f], Priority.values),
    "due_date": lambda d, f: to_date(f, d[f]),
    "assignee_id": lambda d, f: to_user_id(f, d[f]),
    "review_required": lambda d, f: to_bool(f, d[f]),
}


def sent(data, parsers, *names) -> dict:
    return {f: parsers[f](data, f) for f in (names or parsers) if f in data}


def asset_identity(data) -> dict:
    return {"code": services.normal_code(required_text(data, "code", 64)), "name": required_text(data, "name", 200)}


# --- list filters -------------------------------------------------------------------------------------------------


class Filters:
    def __init__(self, request):
        self.params = request.query_params
        for name, value in self.params.items():
            if "\x00" in value:
                raise ParseError({name: "Must not contain NUL characters."})

    def get(self, name):
        return self.params.get(name) or None

    def flag(self, name) -> bool:
        return self.params.get(name) in ("1", "true")

    def choices(self, name, allowed):
        value = self.get(name)
        return None if value is None else [to_choice(name, v, allowed) for v in value.split(",")]

    def apply(self, qs, choices=(), ids=()):
        for name, allowed in choices:
            if wanted := self.choices(name, allowed):
                qs = qs.filter(**{f"{name}__in": wanted})
        for name, field in ids:
            if value := self.get(name):
                qs = qs.filter(**{field: to_uuid(name, value)})
        return qs


# --- workspace ----------------------------------------------------------------------------------------------------


class SummaryView(ServiceView):
    def get(self, request, pk):
        project, role = self.project_and_role(request, pk)
        return Response(read.summary(request.user, project, role))


class PeopleView(ServiceView):
    def get(self, request, pk):
        project, _ = self.project_and_role(request, pk, "service.manage")
        return Response(read.people(project))


# --- assets -------------------------------------------------------------------------------------------------------


class AssetListView(ServiceView):
    """Assets: all of the project for managers; for a technician, those with their unfinished work."""

    def get(self, request, pk):
        project, role = self.project_and_role(request, pk)
        f = Filters(request)
        qs = read.asset_rows(policy.assets(request.user, project, role))
        qs = f.apply(
            qs,
            (("status", A.values), ("condition", Condition.values), ("criticality", ServiceAsset.Criticality.values)),
            (("model", "bim_object__model_id"), ("bim_object", "bim_object_id")),
        )
        if v := f.get("global_id"):
            qs = qs.filter(bim_object__global_id=v)
        if f.flag("current"):
            qs = qs.exclude(status=A.RETIRED)
        if f.flag("held"):
            qs = qs.exclude(status=A.RETIRED).filter(policy.held_q())
        if q := f.get("q"):
            q = q.strip()[:200]
            qs = qs.filter(
                Q(code__icontains=q) | Q(name__icontains=q) | Q(manufacturer__icontains=q)
                | Q(model_number__icontains=q) | Q(serial_number__icontains=q)
            )  # fmt: skip
        if policy.manages(role):
            qs = read.with_order_counts(qs)
        return self.paginated(qs.order_by("code"), request, lambda page: read.asset_items(page, role))

    def post(self, request, pk):
        project, role = self.project_and_role(request, pk, "service.manage")
        data = json_object(request)
        asset = services.register_asset(
            request.user,
            project,
            version_id=to_uuid("version_id", data.get("version_id")),
            global_id=required_text(data, "global_id", 22),
            **asset_identity(data),
            **sent(data, ASSET_FIELDS),
        )
        return Response(read.asset_detail(request.user, asset, role), status=201)


class AssetBulkView(ServiceView):
    """POST {mode: preview | confirm, version_id, items: [{global_id, code, name}]}, at most 200 items.

    preview changes nothing and answers every item with its element and the reason it would be refused. confirm
    checks everything again and registers all items or, with 409 items_refused and the same list, none."""

    def post(self, request, pk):
        project, role = self.project_and_role(request, pk, "service.manage")
        data = json_object(request)
        mode = to_choice("mode", data.get("mode"), ("preview", "confirm"))
        version_id = to_uuid("version_id", data.get("version_id"))
        rows = to_objects("items", data.get("items"), services.MAX_BULK)
        if not rows:
            raise ParseError({"items": "Select at least one element."})
        items = [{"global_id": required_text(i, "global_id", 22), **asset_identity(i)} for i in rows]
        if mode == "preview":
            return Response({"items": services.preview_assets(request.user, project, version_id, items)})
        created = services.register_assets(request.user, project, version_id, items)
        rows = read.asset_rows(ServiceAsset.objects.filter(pk__in=[a.pk for a in created])).order_by("code")
        return Response({"assets": read.asset_items(rows, role)}, status=201)


class AssetDetailView(ServiceView):
    def get(self, request, pk):
        asset, role = policy.visible_asset(request.user, pk)
        return Response(read.asset_detail(request.user, asset, role))

    def patch(self, request, pk):
        asset, role = policy.visible_asset(request.user, pk)
        access.require(request.user, asset.project, "service.manage")
        data = json_object(request)
        version = row_version(data)
        fields = sent(data, ASSET_FIELDS)
        if "code" in data:
            fields["code"] = services.normal_code(required_text(data, "code", 64))
        if "name" in data:
            fields["name"] = required_text(data, "name", 200)
        asset = services.update_asset(request.user, pk, version, fields)
        return Response(read.asset_detail(request.user, asset, role))


class AssetRetireView(ServiceView):
    def post(self, request, pk):
        asset, role = policy.visible_asset(request.user, pk)
        access.require(request.user, asset.project, "service.manage")
        data = json_object(request)
        reason = required_text(data, "reason", MAX_COMMENT)
        asset = services.retire_asset(request.user, pk, row_version(data), reason)
        return Response(read.asset_detail(request.user, asset, role))


class AssetReplaceView(ServiceView):
    """The equipment was exchanged: retires this asset and registers the new one on the same element."""

    def post(self, request, pk):
        asset, role = policy.visible_asset(request.user, pk)
        access.require(request.user, asset.project, "service.manage")
        data = json_object(request)
        reason = required_text(data, "reason", MAX_COMMENT)
        new = services.replace_asset(
            request.user, pk, row_version(data), reason, **asset_identity(data), **sent(data, ASSET_FIELDS)
        )
        return Response(read.asset_detail(request.user, new, role), status=201)


# --- work orders --------------------------------------------------------------------------------------------------


class OrderListView(ServiceView):
    def get(self, request, pk):
        project, role = self.project_and_role(request, pk)
        manager = policy.manages(role)
        f = Filters(request)
        qs = f.apply(
            policy.orders(request.user, project, role),
            (("status", WorkOrder.Status.values), ("kind", WorkOrder.Kind.values), ("priority", Priority.values)),
            (("asset", "asset_id"),),
        )
        if manager and (v := f.get("plan")):
            qs = qs.filter(plan_id=to_uuid("plan", v))
        if f.flag("active"):
            qs = qs.filter(status__in=WorkOrder.ACTIVE)
        if f.flag("overdue"):
            qs = qs.filter(read.overdue_q())
        if (v := f.get("assignee")) and manager:  # a technician's list is always their own
            if v == "none":
                qs = qs.filter(assignee__isnull=True)
            elif v.isascii() and v.isdigit() and len(v) < 10:
                qs = qs.filter(assignee_id=int(v))
            else:
                raise ParseError({"assignee": "Must be a user id or 'none'."})
        if q := f.get("q"):
            q = q.strip()[:200]
            asset = Q(asset__code__icontains=q) | Q(asset__name__icontains=q)
            if not manager:  # the asset's current data is not theirs to search once the work is done
                asset &= Q(status__in=WorkOrder.ACTIVE)
            found = Q(title__icontains=q) | asset
            number = q.upper().removeprefix("WO-")
            if number.isascii() and number.isdigit() and len(number) < 10:
                found |= Q(number=int(number))
            qs = qs.filter(found)
        return self.paginated(read.order_rows(qs), request, lambda page: read.order_items(page, role))

    def post(self, request, pk):
        project, role = self.project_and_role(request, pk, "service.manage")
        data = json_object(request)
        order = services.create_order(
            request.user,
            project,
            asset_id=to_uuid("asset_id", data.get("asset_id")),
            kind=to_choice("kind", data.get("kind"), WorkOrder.Kind.values),
            **{"title": required_text(data, "title", 200)} | sent(data, ORDER_FIELDS),
        )
        return Response(read.order_detail(request.user, order, role), status=201)


class OrderView(ServiceView):
    """Operations on one order: access first, then the body, then the service; the answer is the order as it is now
    (or 404 when the caller may no longer see it)."""

    def respond(self, request, pk):
        order, role = policy.visible_order(request.user, pk)
        return Response(read.order_detail(request.user, order, role))


class OrderDetailView(OrderView):
    def get(self, request, pk):
        return self.respond(request, pk)

    def patch(self, request, pk):
        order, _ = policy.visible_order(request.user, pk)
        access.require(request.user, order.project, "service.manage")
        data = json_object(request)
        services.update_order(request.user, pk, row_version(data), sent(data, ORDER_FIELDS))
        return self.respond(request, pk)


class OrderStatusView(OrderView):
    """POST {row_version, status: in_progress | blocked | cancelled, comment, on_behalf_of}."""

    def post(self, request, pk):
        policy.visible_order(request.user, pk)
        data = json_object(request)
        S = WorkOrder.Status
        status = to_choice("status", data.get("status"), (S.IN_PROGRESS.value, S.BLOCKED.value, S.CANCELLED.value))
        services.change_status(
            request.user, pk, row_version(data), status, text(data, "comment"),
            to_user_id("on_behalf_of", data.get("on_behalf_of")),
        )  # fmt: skip
        return self.respond(request, pk)


class OrderSubmitView(OrderView):
    def post(self, request, pk):
        policy.visible_order(request.user, pk)
        data = json_object(request)
        minutes = data.get("minutes")
        if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= MAX_MINUTES):
            raise ParseError({"minutes": f"Must be a whole number from 1 to {MAX_MINUTES}."})
        services.submit(
            request.user, pk, row_version(data),
            performed_on=to_date("performed_on", data.get("performed_on"), required=True),
            work_done=required_text(data, "work_done", MAX_TEXT),
            condition=to_choice("condition", data.get("condition"), [c.value for c in services.OBSERVED_CONDITIONS]),
            results=checklist_results(data.get("checklist", [])),
            defects=text(data, "defects", MAX_TEXT),
            parts_text=text(data, "parts_text", MAX_TEXT),
            minutes=minutes,
            follow_up=text(data, "follow_up", MAX_TEXT),
            on_behalf_of=to_user_id("on_behalf_of", data.get("on_behalf_of")),
        )  # fmt: skip
        return self.respond(request, pk)


class OrderReviewView(OrderView):
    """POST {row_version, decision: approve | reject, note}."""

    def post(self, request, pk):
        order, _ = policy.visible_order(request.user, pk)
        access.require(request.user, order.project, "service.review")
        data = json_object(request)
        decision = to_choice("decision", data.get("decision"), ("approve", "reject"))
        outcome = CompletionRecord.Review.APPROVED if decision == "approve" else CompletionRecord.Review.REJECTED
        services.review(request.user, pk, row_version(data), outcome, text(data, "note"))
        return self.respond(request, pk)


# --- completion records -------------------------------------------------------------------------------------------


class RecordListView(ServiceView):
    """Service history: every submission for managers, their own for a technician."""

    def get(self, request, pk):
        project, role = self.project_and_role(request, pk)
        f = Filters(request)
        qs = f.apply(
            policy.records(request.user, project, role),
            (("review", CompletionRecord.Review.values),),
            (("asset", "work_order__asset_id"), ("work_order", "work_order_id")),
        )
        if v := f.get("performed_after"):
            qs = qs.filter(performed_on__gte=to_date("performed_after", v))
        if v := f.get("performed_before"):
            qs = qs.filter(performed_on__lte=to_date("performed_before", v))
        if q := f.get("q"):  # the stored context, so a search answers nothing about current data
            q = q.strip()[:200]
            qs = qs.filter(
                Q(work_done__icontains=q) | Q(context__asset__code__icontains=q)
                | Q(context__asset__name__icontains=q) | Q(context__order__title__icontains=q)
            )  # fmt: skip
        qs = qs.prefetch_related("amendments").order_by("-performed_on", "-submitted_at")
        return self.paginated(qs, request, lambda page: [read.record_item(r, request.user, role) for r in page])


class RecordDetailView(ServiceView):
    def get(self, request, pk):
        record, role = policy.visible_record(request.user, pk)
        return Response(read.record_item(record, request.user, role))


class RecordAmendmentsView(ServiceView):
    def post(self, request, pk):
        record, role = policy.visible_record(request.user, pk)
        access.require(request.user, record.project, "service.manage")
        data = json_object(request)
        services.amend(
            request.user, pk, required_text(data, "text", MAX_TEXT), required_text(data, "reason", MAX_COMMENT)
        )
        record, role = policy.visible_record(request.user, pk)
        return Response(read.record_item(record, request.user, role), status=201)


# --- requests -----------------------------------------------------------------------------------------------------


class RequestListView(ServiceView):
    def get(self, request, pk):
        project, role = self.project_and_role(request, pk)
        f = Filters(request)
        qs = f.apply(
            policy.requests(request.user, project, role),
            (("status", ServiceRequest.Status.values), ("kind", ServiceRequest.Kind.values)),
            (("asset", "asset_id"), ("work_order", "source_order_id")),
        )
        if f.flag("open"):
            qs = qs.filter(status__in=ServiceRequest.OPEN)
        qs = qs.select_related("work_order").order_by("-created_at", "id")
        return self.paginated(qs, request, lambda page: [read.request_item(r, request.user, role) for r in page])

    def post(self, request, pk):
        """A technician's report from an active order. 201, or 200 when this request_id was already received."""
        project, role = self.project_and_role(request, pk, "service.work_own")
        data = json_object(request)
        r, created = services.create_request(
            request.user,
            project,
            request_id=to_uuid("request_id", data.get("request_id")),
            work_order_id=to_uuid("work_order_id", data.get("work_order_id")),
            kind=to_choice("kind", data.get("kind"), ServiceRequest.Kind.values),
            description=required_text(data, "description", MAX_TEXT),
            priority=to_choice("priority", data.get("priority", "normal"), Priority.values),
        )
        return Response(read.request_detail(request.user, r, role), status=201 if created else 200)


class RequestView(ServiceView):
    def respond(self, request, pk):
        r, role = policy.visible_request(request.user, pk)
        return Response(read.request_detail(request.user, r, role))


class RequestDetailView(RequestView):
    def get(self, request, pk):
        return self.respond(request, pk)


class RequestDecideView(RequestView):
    """POST {row_version, decision: accept | answer | reject | clarify, note, order}. `order` (accept only) may set
    title, instructions, checklist, priority, due_date and assignee_id of the corrective work order."""

    def post(self, request, pk):
        r, _ = policy.visible_request(request.user, pk)
        access.require(request.user, r.project, "service.manage")
        data = json_object(request)
        decision = to_choice("decision", data.get("decision"), ("accept", "answer", "reject", "clarify"))
        order = data.get("order")
        if order is not None:
            if decision != "accept" or not isinstance(order, dict):
                raise ParseError({"order": "An object, only when accepting a defect."})
            names = [f for f in ORDER_FIELDS if f != "review_required"]
            order = sent(order, ORDER_FIELDS, *names)
        services.decide(request.user, pk, row_version(data), decision, text(data, "note", MAX_TEXT), order)
        return self.respond(request, pk)


class RequestReplyView(RequestView):
    def post(self, request, pk):
        r, _ = policy.visible_request(request.user, pk)
        access.require(request.user, r.project, "service.work_own")
        data = json_object(request)
        services.reply(request.user, pk, row_version(data), required_text(data, "text", MAX_TEXT))
        return self.respond(request, pk)


class RequestWithdrawView(RequestView):
    def post(self, request, pk):
        r, _ = policy.visible_request(request.user, pk)
        access.require(request.user, r.project, "service.work_own")
        data = json_object(request)
        services.withdraw(request.user, pk, row_version(data), text(data, "reason"))
        return self.respond(request, pk)


# --- maintenance plans (CP2): owners and facility managers only --------------------------------------------------


def to_int(field, value, low, high) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ParseError({field: f"Must be a whole number from {low} to {high}."})
    return value


PLAN_FIELDS = {
    "title": lambda d, f: required_text(d, f, 200),
    "instructions": lambda d, f: text(d, f, MAX_TEXT),
    "checklist": lambda d, f: checklist(d[f]),
    "priority": lambda d, f: to_choice(f, d[f], Priority.values),
    "review_required": lambda d, f: to_bool(f, d[f]),
    "default_assignee_id": lambda d, f: to_user_id(f, d[f]),
    "lead_days": lambda d, f: to_int(f, d[f], 0, 90),
}
SCHEDULE_FIELDS = {
    "interval_unit": lambda d, f: to_choice(f, d[f], MaintenancePlan.Unit.values),
    "interval_count": lambda d, f: to_int(f, d[f], 1, 120),
}


def preview_flag(data) -> bool:
    return to_bool("preview", data.get("preview", False))


class AssetPlansView(ServiceView):
    """GET: the asset's plans. POST: a new plan; with "preview": true, only the dates it would create orders for."""

    def get(self, request, pk):
        asset, _ = policy.visible_asset(request.user, pk)
        access.require(request.user, asset.project, "service.manage")
        return Response({"results": read.plan_items(MaintenancePlan.objects.filter(asset=asset).order_by("number"))})

    def post(self, request, pk):
        asset, _ = policy.visible_asset(request.user, pk)
        access.require(request.user, asset.project, "service.manage")
        data = json_object(request)
        dry_run = preview_flag(data)
        plan, shown = plan_services.create_plan(
            request.user,
            pk,
            kind=to_choice("kind", data.get("kind"), MaintenancePlan.Kind.values),
            basis=to_choice("basis", data.get("basis"), MaintenancePlan.Basis.values),
            interval_unit=SCHEDULE_FIELDS["interval_unit"](data, "interval_unit"),
            interval_count=SCHEDULE_FIELDS["interval_count"](data, "interval_count"),
            first_due=to_date("first_due", data.get("first_due"), required=True),
            dry_run=dry_run,
            **{"title": required_text(data, "title", 200)} | sent(data, PLAN_FIELDS),
        )
        if dry_run:
            return Response({"preview": shown})
        return Response(read.plan_detail(request.user, plan) | {"preview": shown}, status=201)


class PlanListView(ServiceView):
    """Plans of the project. Filters: state, basis, kind, asset, flag (a due-list group), q."""

    def get(self, request, pk):
        project, _ = self.project_and_role(request, pk, "service.manage")
        f = Filters(request)
        qs = f.apply(
            MaintenancePlan.objects.filter(project=project),
            (("state", MaintenancePlan.State.values), ("basis", MaintenancePlan.Basis.values),
             ("kind", MaintenancePlan.Kind.values)),
            (("asset", "asset_id"),),
        )  # fmt: skip
        if q := f.get("q"):
            q = q.strip()[:200]
            found = Q(title__icontains=q) | Q(asset__code__icontains=q) | Q(asset__name__icontains=q)
            number = q.upper().removeprefix("MP-")
            if number.isascii() and number.isdigit() and len(number) < 10:
                found |= Q(number=int(number))
            qs = qs.filter(found)
        items = read.plan_items(qs.order_by("number"))
        if flag := f.get("flag"):
            to_choice("flag", flag, read.DUE_FLAGS)
            items = [i for i in items if flag in i["flags"]]
        return self.paginated(items, request, lambda page: page)


class PlanView(ServiceView):
    def respond(self, request, plan, status=200, **extra):
        return Response(read.plan_detail(request.user, plan) | extra, status=status)


class PlanDetailView(PlanView):
    def get(self, request, pk):
        return self.respond(request, plan_services.visible_plan(request.user, pk))

    def patch(self, request, pk):
        plan_services.visible_plan(request.user, pk)
        data = json_object(request)
        version = row_version(data)
        refused = sorted(set(data) - set(PLAN_FIELDS) - {"row_version"})
        if refused:
            raise ParseError({refused[0]: "Cannot be changed here. Dates and the interval change through schedule/."})
        plan = plan_services.update_plan(request.user, pk, version, sent(data, PLAN_FIELDS))
        return self.respond(request, plan)


class PlanStateView(PlanView):
    """POST {state: enabled | paused | retired, reason, row_version}. A reason is required to pause or retire."""

    def post(self, request, pk):
        plan_services.visible_plan(request.user, pk)
        data = json_object(request)
        state = to_choice("state", data.get("state"), MaintenancePlan.State.values)
        plan = plan_services.set_state(request.user, pk, row_version(data), state, text(data, "reason"))
        return self.respond(request, plan)


class PlanScheduleView(PlanView):
    """POST {first_due, interval_unit?, interval_count?, reason, row_version, preview?}: the plan's dates start again
    from first_due (calendar) or its next due date becomes first_due (completion-based, also the reset after a
    cancellation)."""

    def post(self, request, pk):
        plan_services.visible_plan(request.user, pk)
        data = json_object(request)
        dry_run = preview_flag(data)
        plan, shown = plan_services.reschedule(
            request.user, pk, row_version(data), text(data, "reason"),
            first_due=to_date("first_due", data.get("first_due"), required=True), dry_run=dry_run,
            **sent(data, SCHEDULE_FIELDS),
        )  # fmt: skip
        if dry_run:
            return Response({"preview": shown})
        return self.respond(request, plan, preview=shown)


class DueListView(ServiceView):
    """Plans and unfinished orders by date, in groups (read.DUE_FLAGS). ?flag= keeps one group."""

    def get(self, request, pk):
        project, _ = self.project_and_role(request, pk, "service.manage")
        data = read.due_list(project)
        if flag := Filters(request).get("flag"):
            to_choice("flag", flag, read.DUE_FLAGS)
            data["results"] = [r for r in data["results"] if flag in r["flags"]]
        return Response(data)


class AssetConfirmLocationView(ServiceView):
    """POST {version_id, reason, row_version}: the asset is still this element in the model's current version."""

    def post(self, request, pk):
        asset, role = policy.visible_asset(request.user, pk)
        access.require(request.user, asset.project, "service.manage")
        data = json_object(request)
        reason = text(data, "reason")
        asset = services.confirm_location(
            request.user, pk, row_version(data), to_uuid("version_id", data.get("version_id")), reason
        )
        return Response(read.asset_detail(request.user, asset, role))


class ServiceOverlayView(ServiceView):
    """Service colours for one model version, for the caller's role. Only the model's current version has them."""

    def get(self, request, pk):
        version = access.get_version(request.user, pk)
        project = version.model.project
        role = access.require(request.user, project, "service.view")
        if version.model.current_version_id != version.pk or not version.is_usable:
            return Response(
                {"available": False, "reason": "historical_version", "elements": [], "uncertain": [],
                 "detail": "Service colours are shown only on the model's current version."}
            )  # fmt: skip
        return Response(read.overlay(request.user, project, role, version))

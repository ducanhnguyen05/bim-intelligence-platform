"""REST API for logistics: thin views over queries.py (reads) and services.py (writes), which check roles.

Conventions as elsewhere: session + CSRF, JSON object bodies, row_version on mutable rows, request_id on stock
movements, 4xx with {code, detail} for refused operations.
"""

from __future__ import annotations

import re
from urllib.parse import unquote

from django.http import HttpResponse
from rest_framework.exceptions import ParseError
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from projects import access
from projects.api import DeferredBodyParser, json_object

from . import importer, queries, readiness, services, template
from .errors import LogisticsError
from .models import DeliveryLine, TaskMaterialRequirement


class Pagination(PageNumberPagination):
    page_size = 100
    page_size_query_param = "page_size"
    max_page_size = 500


class QueuePagination(Pagination):
    page_size = queries.QUEUE_PAGE


class LogisticsView(APIView):
    """A refused operation (LogisticsError, from a query or a service) becomes its 4xx response."""

    def handle_exception(self, exc):
        if isinstance(exc, LogisticsError):
            return Response(exc.body(), status=exc.status)
        return super().handle_exception(exc)

    def paginated(self, items, request, render=list, pagination=Pagination):
        """One page of items (a list or a queryset), rendered by render(page)."""
        paginator = pagination()
        page = paginator.paginate_queryset(items, request, view=self)
        return paginator.get_paginated_response(render(page))


def flag(params, name) -> bool:
    return params.get(name) in ("1", "true")


def clean_param(params, name):
    value = params.get(name)
    if value is not None and "\x00" in value:
        raise ParseError({name: "Must not contain NUL characters."})
    return value or None


def uuid_param(params, name):
    value = clean_param(params, name)
    if value is not None and not services.is_uuid(value):
        raise ParseError({name: "Must be an id."})
    return value


def choices_param(params, name, allowed):
    value = clean_param(params, name)
    if value is None:
        return None
    wanted = value.split(",")
    if any(v not in allowed for v in wanted):
        raise ParseError({name: f"One or more of: {', '.join(allowed)}."})
    return wanted


def row_version(data):
    value = data.get("row_version")
    if type(value) is not int:
        raise ParseError({"row_version": "Send the row_version of the row you changed."})
    return value


# --- catalog ------------------------------------------------------------------------------------------------------


class MaterialListView(LogisticsView):
    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        p = request.query_params
        items = queries.materials(
            request.user,
            project,
            q=clean_param(p, "q"),
            category=clean_param(p, "category"),
            shortage=flag(p, "shortage"),
            include_archived=flag(p, "include_archived"),
        )
        return self.paginated(items, request)

    def post(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "materials.manage")
        data = json_object(request)
        fields = {k: data.get(k, "") for k in services.MATERIAL_TEXT}
        m = services.create_material(request.user, project, code=data.get("code"), unit=data.get("unit"), **fields)
        return Response(queries.material_detail(request.user, m.pk), status=201)


class MaterialDetailView(LogisticsView):
    def get(self, request, pk):
        return Response(queries.material_detail(request.user, pk))

    def patch(self, request, pk):
        m = queries.material_for_change(request.user, pk)
        access.require(request.user, m.project, "materials.manage")
        data = json_object(request)
        allowed = {*services.MATERIAL_TEXT, "code", "unit", "archived"}
        fields = {k: v for k, v in data.items() if k in allowed}
        services.update_material(request.user, m.project, m.pk, row_version(data), fields)
        return Response(queries.material_detail(request.user, m.pk))


# --- the ledger -----------------------------------------------------------------------------------------------------


def movement_response(user, project, txn, replayed: bool) -> dict:
    """The ledger row and the rows it changed, as the caller (owner or logistics) sees them."""
    body = {
        "transaction": queries.transaction_item(queries.transactions(user, project).get(pk=txn.pk)),
        "replayed": replayed,
        "material": queries.material_detail(user, txn.material_id),
    }
    if txn.requirement_id:
        task = queries.task_materials(user, txn.requirement.task_id)
        body["requirement"] = next((r for r in task["requirements"] if r["id"] == str(txn.requirement_id)), None)
        body["readiness"] = task["readiness"]
    if txn.delivery_line_id:
        body["delivery_line"] = queries.line_item(
            DeliveryLine.objects.select_related("material").get(pk=txn.delivery_line_id)
        )
    return body


class TransactionListView(LogisticsView):
    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        p = request.query_params
        qs = queries.transactions(
            request.user,
            project,
            material=uuid_param(p, "material"),
            requirement=uuid_param(p, "requirement"),
            delivery_line=uuid_param(p, "delivery_line"),
            kind=queries.ensure_kind(clean_param(p, "kind")),
        )
        return self.paginated(qs, request, lambda page: [queries.transaction_item(t) for t in page])

    def post(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "inventory.manage")
        data = json_object(request)
        rv = data.get("row_version")
        if rv is not None and type(rv) is not int:
            raise ParseError({"row_version": "Must be an integer."})
        txn, replayed = services.post_transaction(
            request.user,
            project,
            kind=data.get("kind"),
            quantity=data.get("quantity"),
            request_id=data.get("request_id"),
            requirement_id=data.get("requirement_id"),
            delivery_line_id=data.get("delivery_line_id"),
            material_id=data.get("material_id"),
            row_version=rv,
            reason=data.get("reason", ""),
        )
        return Response(movement_response(request.user, project, txn, replayed), status=200 if replayed else 201)


# --- suppliers and deliveries -----------------------------------------------------------------------------------


class SupplierListView(LogisticsView):
    def get(self, request, pk):
        return Response(queries.suppliers(request.user, access.get_project(request.user, pk)))

    def post(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "commercial.manage")
        s = services.create_supplier(request.user, project, json_object(request).get("name"))
        return Response({"id": str(s.pk), "name": s.name, "created_at": s.created_at.isoformat()}, status=201)


class DeliveryListView(LogisticsView):
    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        p = request.query_params
        items = queries.deliveries(request.user, project, open_only=flag(p, "open"), overdue_only=flag(p, "overdue"))
        return self.paginated(items, request)

    def post(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "commercial.manage")
        data = json_object(request)
        d = services.create_delivery(
            request.user,
            project,
            supplier_id=data.get("supplier_id"),
            reference=data.get("reference"),
            lines=data.get("lines"),
            note=data.get("note", ""),
        )
        return Response(queries.delivery_detail(request.user, d.pk), status=201)


class DeliveryDetailView(LogisticsView):
    def get(self, request, pk):
        return Response(queries.delivery_detail(request.user, pk))


class DeliveryLineView(LogisticsView):
    def patch(self, request, pk):
        line = queries.line_for_change(request.user, pk)
        access.require(request.user, line.project, "commercial.manage")
        data = json_object(request)
        closed = data.get("closed")
        if closed not in (None, True):
            raise ParseError({"closed": "Only true: a closed line stays closed."})
        kwargs = {"close": closed is True, "close_reason": data.get("close_reason", "")}
        if "expected_date" in data:
            kwargs["expected_date"] = data["expected_date"]
        services.update_delivery_line(request.user, line.project, line.pk, row_version(data), **kwargs)
        return Response(queries.line_item(DeliveryLine.objects.select_related("material").get(pk=line.pk)))


# --- requirements and readiness ---------------------------------------------------------------------------------


class TaskMaterialsView(LogisticsView):
    def get(self, request, pk):
        return Response(queries.task_materials(request.user, pk))

    def post(self, request, pk):
        data = json_object(request)
        r = services.add_requirement(
            request.user, pk, material_id=data.get("material_id"), quantity=data.get("quantity"),
            note=data.get("note", ""),
        )  # fmt: skip
        return Response(queries.task_materials(request.user, r.task_id), status=201)


class RequirementView(LogisticsView):
    def patch(self, request, pk):
        data = json_object(request)
        kwargs = {k: data[k] for k in ("quantity", "note") if k in data}
        r = services.update_requirement(request.user, pk, row_version(data), **kwargs)
        return Response(queries.task_materials(request.user, r.task_id))


class RequirementCancelView(LogisticsView):
    def post(self, request, pk):
        r = services.cancel_requirement(request.user, pk, row_version(json_object(request)))
        return Response(queries.task_materials(request.user, r.task_id))


class RequirementReviewView(LogisticsView):
    def post(self, request, pk):
        data = json_object(request)
        r = services.review_requirement(
            request.user, pk, row_version(data), data.get("decision"), data.get("comment", "")
        )
        return Response(queries.task_materials(request.user, r.task_id))


class RequirementQueueView(LogisticsView):
    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        p = request.query_params
        qs = queries.requirement_queue(
            request.user,
            project,
            review=choices_param(p, "review", TaskMaterialRequirement.Status.values),
            states=choices_param(p, "readiness", readiness.STATES),
            material=uuid_param(p, "material"),
            bim_object=uuid_param(p, "bim_object"),
            missing=flag(p, "missing"),
            at_risk=flag(p, "at_risk"),
            reserved_on_completed=flag(p, "reserved_on_completed"),
        )
        return self.paginated(qs, request, queries.queue_items, QueuePagination)


class LogisticsSummaryView(LogisticsView):
    def get(self, request, pk):
        return Response(queries.logistics_summary(request.user, access.get_project(request.user, pk)))


# --- Excel import ---------------------------------------------------------------------------------------------------


class AnyBodyParser(DeferredBodyParser):
    """Leaves the body unread whatever its declared type (.xlsx or octet-stream); the view checks the type."""

    media_type = "*/*"


def import_file_name(request) -> str:
    """For display only, never used as a path."""
    name = unquote(request.headers.get("X-File-Name", ""))
    name = re.sub(r"[\x00-\x1f\x7f]", "", re.split(r"[\\/]", name)[-1]).strip()
    return name[:255] or "import.xlsx"


class ImportTemplateView(LogisticsView):
    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "imports.manage")
        response = HttpResponse(template.build(), content_type=importer.XLSX)
        response["Content-Disposition"] = 'attachment; filename="logistics-import-template.xlsx"'
        return response


class ImportListView(LogisticsView):
    """GET: import history. POST: upload a workbook as the raw request body -> its preview.

    As for IFC uploads, every check runs before the body is read: session + CSRF, membership (404), role (403),
    content type (415), declared length (411/413), rate (429). The body is then read once, bounded.
    """

    parser_classes = [AnyBodyParser]

    def get_throttles(self):
        if self.request.method == "POST":
            self.throttle_scope = "import"
            return [ScopedRateThrottle()]
        return []

    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        return self.paginated(queries.imports(request.user, project), request,
                              lambda page: [queries.import_item(i) for i in page])  # fmt: skip

    def post(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "imports.manage")
        content_type = request.content_type.split(";")[0].strip().lower()
        if content_type not in (importer.XLSX, "application/octet-stream"):
            return Response({"code": "unsupported_media_type",
                             "detail": "Upload the .xlsx file as the request body."}, status=415)  # fmt: skip
        try:
            declared = int(request.META["CONTENT_LENGTH"])
        except (KeyError, ValueError):
            return Response({"code": "length_required", "detail": "Content-Length is required."}, status=411)
        if declared > importer.MAX_BYTES:
            return Response({"code": "too_large", "detail": "The workbook is larger than 1 MB."}, status=413)
        data = request._request.read(importer.MAX_BYTES + 1)  # bounded by Content-Length as well
        imp = importer.create_preview(request.user, project, data, import_file_name(request))
        return Response(queries.import_detail(request.user, imp.pk), status=201)


class ImportDetailView(LogisticsView):
    def get(self, request, pk):
        return Response(queries.import_detail(request.user, pk))


class ImportConfirmView(LogisticsView):
    def post(self, request, pk):
        imp = importer.confirm(request.user, pk, json_object(request).get("digest"))
        return Response(queries.import_detail(request.user, imp.pk))

"""REST API: stored element data per version, and the stable BIM object per model."""

from __future__ import annotations

from django.db.models import Q
from django.http import Http404
from rest_framework import serializers
from rest_framework.exceptions import ParseError
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from projects import access
from projects.api import checked_text, json_object

from . import review
from .models import BimObject, ElementSnapshot


class ElementPagination(PageNumberPagination):
    page_size = 200
    page_size_query_param = "page_size"
    max_page_size = 1000


class ElementSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = ElementSnapshot
        fields = ["global_id", "ifc_class", "predefined_type", "name", "storey_global_id", "storey_name", "is_spatial"]
        read_only_fields = fields


class BimObjectSerializer(serializers.ModelSerializer):
    first_version = serializers.IntegerField(source="first_version.number")
    last_seen_version = serializers.IntegerField(source="last_seen_version.number")

    class Meta:
        model = BimObject
        fields = [
            "id", "global_id", "ifc_class", "status", "first_version", "last_seen_version",
            "needs_review", "review_reasons", "created_at",
        ]  # fmt: skip
        read_only_fields = fields


class ElementDetailSerializer(serializers.ModelSerializer):
    bim_object = BimObjectSerializer(read_only=True)
    version = serializers.UUIDField(source="version_id")

    class Meta:
        model = ElementSnapshot
        exclude = ["id"]
        read_only_fields = [f.name for f in ElementSnapshot._meta.fields]


REVIEWER_DETAILS = {"by", "by_id", "note"}


def without_reviewer(reasons: list[dict]) -> list[dict]:
    """Review reasons with the facts about the element (codes, versions, dates), without who reviewed it and what
    they wrote: that is construction review data (ADR-006)."""
    return [
        {k: without_reviewer(v) if k == "previous_reasons" else v for k, v in r.items() if k not in REVIEWER_DETAILS}
        for r in reasons
    ]


def object_json(data: dict, user, project) -> dict:
    if not access.can(access.role_in(user, project), "identity.review_details"):
        data["review_reasons"] = without_reviewer(data["review_reasons"])
    return data


def usable_version(user, pk):
    version = access.get_version(user, pk)
    if not version.is_usable:
        return version, Response(
            {"code": "not_ready", "detail": f"This version is {version.status}.", "status": version.status},
            status=409,
        )
    return version, None


class ElementListView(APIView):
    def get(self, request, pk):
        version, not_ready = usable_version(request.user, pk)
        if not_ready:
            return not_ready
        qs = ElementSnapshot.objects.filter(version=version).order_by("step_id")
        params = request.query_params
        for name in ("ifc_class", "storey", "q"):
            if "\x00" in params.get(name, ""):  # PostgreSQL text cannot hold NUL characters
                raise ParseError({name: "Must not contain NUL characters."})
        if params.get("ifc_class"):
            qs = qs.filter(ifc_class=params["ifc_class"].upper())
        if params.get("storey"):
            qs = qs.filter(storey_global_id=params["storey"])
        if params.get("q"):
            q = params["q"].strip()[:200]
            qs = qs.filter(Q(name__icontains=q) | Q(global_id=q))
        paginator = ElementPagination()
        page = paginator.paginate_queryset(qs.only(*ElementSummarySerializer.Meta.fields), request, view=self)
        return paginator.get_paginated_response(ElementSummarySerializer(page, many=True).data)


class ElementDetailView(APIView):
    def get(self, request, pk, global_id):
        version, not_ready = usable_version(request.user, pk)
        if not_ready:
            return not_ready
        if "\x00" in global_id:  # no GlobalId contains NUL, and PostgreSQL text cannot hold one
            raise Http404
        try:
            snap = ElementSnapshot.objects.select_related(
                "bim_object__first_version", "bim_object__last_seen_version"
            ).get(version=version, global_id=global_id)
        except ElementSnapshot.DoesNotExist as exc:
            raise Http404 from exc
        data = ElementDetailSerializer(snap).data
        object_json(data["bim_object"], request.user, version.model.project)
        return Response(data)


class BimObjectView(APIView):
    def get(self, request, pk, global_id):
        model = access.get_model(request.user, pk)
        if "\x00" in global_id:  # no GlobalId contains NUL, and PostgreSQL text cannot hold one
            raise Http404
        try:
            obj = BimObject.objects.select_related("first_version", "last_seen_version").get(
                model=model, global_id=global_id
            )
        except BimObject.DoesNotExist as exc:
            raise Http404 from exc
        appearances = (
            obj.snapshots.select_related("version")
            .order_by("version__number")
            .values_list("version__number", "version_id")
        )
        data = object_json(BimObjectSerializer(obj).data, request.user, model.project)
        data["versions"] = [{"number": n, "id": str(v)} for n, v in appearances]
        return Response(data)


class ConfirmIdentityView(APIView):
    """POST {version_id, note}: an owner or manager confirms a flagged element's identity (see bim/review.py)."""

    def post(self, request, pk, global_id):
        model = access.get_model(request.user, pk)
        access.require(request.user, model.project, "identity.confirm")
        data = json_object(request)
        note = checked_text("note", data.get("note", ""), review.MAX_NOTE).strip()
        if len(note) < review.MIN_NOTE:
            raise ParseError({"note": f"Describe what you checked (at least {review.MIN_NOTE} characters)."})
        version_id = data.get("version_id")
        if not isinstance(version_id, str):
            raise ParseError({"version_id": "Send the id of the version you reviewed."})
        if "\x00" in global_id:
            raise Http404
        try:
            obj = review.confirm_identity(request.user, model, global_id, version_id, note)
        except review.ReviewError as e:
            return Response({"code": e.code, "detail": e.detail}, status=e.status)
        obj = BimObject.objects.select_related("first_version", "last_seen_version").get(pk=obj.pk)
        return Response(BimObjectSerializer(obj).data)

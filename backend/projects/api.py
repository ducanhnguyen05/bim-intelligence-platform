"""REST API: authentication, projects, models and model versions (including uploads)."""

from __future__ import annotations

import re
from urllib.parse import unquote

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login, logout, password_validation
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, ProtectedError
from django.http import FileResponse, Http404
from django.middleware.csrf import get_token
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from rest_framework import status
from rest_framework.exceptions import ParseError
from rest_framework.parsers import BaseParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from service.services import EDITABLE as OPEN_ORDER
from tasks.services import OPEN as OPEN_TASK

from . import access, members, services
from .models import IfcModel, ProjectMembership
from .serializers import ModelSerializer, ProjectSerializer, VersionSerializer
from .storage import UploadRejected, absolute_path


def user_json(user):
    return {"authenticated": True, "id": user.id, "username": user.username}


MAX_DESCRIPTION = 10_000
MAX_PASSWORD = 4096
DUPLICATE_MODEL = "A model with this name already exists."


def json_object(request) -> dict:
    """The request body as a JSON object; anything else (array, string, number, null) is a 400."""
    data = request.data
    if not isinstance(data, dict):
        raise ParseError("Expected a JSON object.")
    return data


def checked_text(field, value, max_len):
    if not isinstance(value, str):
        raise ParseError({field: "Must be text."})
    if "\x00" in value:  # PostgreSQL text cannot hold NUL characters
        raise ParseError({field: "Must not contain NUL characters."})
    if len(value) > max_len:
        raise ParseError({field: f"At most {max_len} characters."})
    return value


def required_text(data, field, max_len):
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ParseError({field: "This field is required."})
    return checked_text(field, value, max_len).strip()


def optional_text(data, field, max_len):
    value = data.get(field)
    return "" if value is None else checked_text(field, value, max_len)


# --- authentication ---------------------------------------------------------------------------


@method_decorator(ensure_csrf_cookie, name="dispatch")
class CsrfView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"csrfToken": get_token(request)})


class MeView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        if not request.user.is_authenticated:
            return Response({"authenticated": False, "signup_enabled": settings.ALLOW_SIGNUP})
        return Response(user_json(request.user) | {"signup_enabled": settings.ALLOW_SIGNUP})


@method_decorator(csrf_protect, name="dispatch")  # prevents login CSRF (DRF skips CSRF for anonymous users)
class LoginView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        data = json_object(request)
        username = required_text(data, "username", 150)
        password = optional_text(data, "password", MAX_PASSWORD)
        user = authenticate(request, username=username, password=password)
        if user is None:
            return Response({"detail": "Wrong username or password."}, status=status.HTTP_400_BAD_REQUEST)
        login(request, user)
        return Response(user_json(user))


class LogoutView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        logout(request)
        return Response(status=status.HTTP_204_NO_CONTENT)


@method_decorator(csrf_protect, name="dispatch")
class RegisterView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        if not settings.ALLOW_SIGNUP:
            raise Http404
        data = json_object(request)
        username = required_text(data, "username", 150)
        password = optional_text(data, "password", MAX_PASSWORD)
        User = get_user_model()
        candidate = User(username=username)
        try:
            User.username_validator(username)
            password_validation.validate_password(password, candidate)
        except ValidationError as e:
            return Response({"detail": " ".join(e.messages)}, status=status.HTTP_400_BAD_REQUEST)
        try:
            with transaction.atomic():  # savepoint: a duplicate must not break the surrounding transaction
                user = User.objects.create_user(username=username, password=password)
        except IntegrityError:
            return Response({"detail": "This username is taken."}, status=status.HTTP_400_BAD_REQUEST)
        login(request, user)
        return Response(user_json(user), status=status.HTTP_201_CREATED)


# --- projects and models ------------------------------------------------------------------------


class ProjectListView(APIView):
    def get(self, request):
        qs = access.visible_projects(request.user).prefetch_related("memberships")
        return Response(ProjectSerializer(qs, many=True, context={"request": request}).data)

    def post(self, request):
        data = json_object(request)
        name = required_text(data, "name", 200)
        description = optional_text(data, "description", MAX_DESCRIPTION)
        project = services.create_project(request.user, name, description)
        return Response(ProjectSerializer(project, context={"request": request}).data, status=201)


class ProjectDetailView(APIView):
    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        return Response(ProjectSerializer(project, context={"request": request}).data)

    def patch(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "project.edit")
        data = json_object(request)
        if "name" in data:
            project.name = required_text(data, "name", 200)
        if "description" in data:
            project.description = optional_text(data, "description", MAX_DESCRIPTION)
        project.save()
        return Response(ProjectSerializer(project, context={"request": request}).data)

    def delete(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "project.delete")
        try:
            with transaction.atomic():
                project.delete()  # stored files are removed later by `manage.py gc_files`
        except ProtectedError:
            # Operational documents and equipment types are kept with their history (CP3-D10): no cascade.
            return Response(
                {
                    "code": "has_documents",
                    "detail": "This project has service documents or equipment types, which are kept with their "
                    "history. It cannot be deleted.",
                },
                status=409,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class ModelListView(APIView):
    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        models = project.ifc_models.select_related("current_version")
        return Response(ModelSerializer(models, many=True).data)

    def post(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "models.write")
        name = required_text(json_object(request), "name", 200)
        try:
            with transaction.atomic():  # savepoint: the unique constraint decides, also between concurrent requests
                model = IfcModel.objects.create(project=project, name=name, created_by=request.user)
        except IntegrityError:
            return Response({"detail": DUPLICATE_MODEL}, status=400)
        return Response(ModelSerializer(model).data, status=201)


class ModelDetailView(APIView):
    def get(self, request, pk):
        return Response(ModelSerializer(access.get_model(request.user, pk)).data)

    def patch(self, request, pk):
        model = access.get_model(request.user, pk)
        access.require(request.user, model.project, "models.write")
        name = required_text(json_object(request), "name", 200)
        model.name = name
        try:
            with transaction.atomic():
                model.save(update_fields=["name"])
        except IntegrityError:
            return Response({"detail": DUPLICATE_MODEL}, status=400)
        return Response(ModelSerializer(model).data)


# --- versions ------------------------------------------------------------------------------------


UPLOAD_CHUNK = 1024 * 1024
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def upload_filename(request) -> str:
    """The file's name from the X-File-Name header (URL-encoded); used for display only, never as a path."""
    name = unquote(request.headers.get("X-File-Name", ""))
    name = CONTROL_CHARS.sub("", re.split(r"[\\/]", name)[-1]).strip()
    return name[: services.MAX_FILENAME] or "model.ifc"


class DeferredBodyParser(BaseParser):
    """Accepts application/octet-stream without reading it.

    DRF's session authentication runs Django's CSRF check against DRF's request, whose `.POST` parses the body
    with the view's parsers, before the view runs. This parser leaves the body untouched, so the upload view
    can check membership, role, length and quota first and only then stream the bytes.
    """

    media_type = "application/octet-stream"

    def parse(self, stream, media_type=None, parser_context=None):
        return {}


class VersionListView(APIView):
    """GET: the model's versions. POST: upload an IFC file as the raw request body.

    POST /api/models/{id}/versions/
      Content-Type: application/octet-stream, Content-Length required, X-File-Name: <URL-encoded name>,
      X-CSRFToken: <token>. Body: the .ifc file.

    Order of checks, all before a single byte of the body is read: session + CSRF (DRF; for this content type
    Django's CSRF check does not parse the body), membership (404), owner role (403), content type (415),
    declared length (411/413), pending-upload quota (429). Only then is the body streamed to staging, still
    counted against the limit.
    """

    parser_classes = [DeferredBodyParser]  # request.data stays empty; the body is streamed by post()

    def get_throttles(self):
        if self.request.method == "POST":
            self.throttle_scope = "upload"
            return [ScopedRateThrottle()]
        return []

    def get(self, request, pk):
        model = access.get_model(request.user, pk)
        versions = model.versions.select_related("file", "uploaded_by", "model")
        return Response(VersionSerializer(versions, many=True).data)

    def post(self, request, pk):
        model = access.get_model(request.user, pk)
        access.require(request.user, model.project, "models.write")
        if request.content_type.split(";")[0].strip().lower() != "application/octet-stream":
            return Response(
                {
                    "code": "unsupported_media_type",
                    "detail": "Upload the IFC file as the request body with Content-Type: application/octet-stream.",
                },
                status=415,
            )
        try:
            declared = int(request.META["CONTENT_LENGTH"])
        except (KeyError, ValueError):
            return Response({"code": "length_required", "detail": "Content-Length is required."}, status=411)
        if declared > settings.MAX_UPLOAD_BYTES:
            limit = settings.MAX_UPLOAD_BYTES // (1024 * 1024)
            return Response(
                {"code": "too_large", "detail": f"The file is larger than the {limit} MB upload limit."}, status=413
            )
        if rejected := services.too_many_pending(request.user):  # cheap early answer; re-checked under a lock
            return Response({"code": rejected.code, "detail": rejected.message}, status=rejected.status)
        raw = request._request  # Django's request: read() is bounded by Content-Length
        chunks = iter(lambda: raw.read(UPLOAD_CHUNK), b"")
        try:
            version, created = services.add_version(model, request.user, chunks, upload_filename(request))
        except UploadRejected as e:
            return Response({"code": e.code, "detail": e.message}, status=e.status)
        return Response(VersionSerializer(version).data, status=201 if created else 200)


class VersionDetailView(APIView):
    def get(self, request, pk):
        return Response(VersionSerializer(access.get_version(request.user, pk)).data)


class VersionRetryView(APIView):
    def post(self, request, pk):
        version = access.get_version(request.user, pk)
        access.require(request.user, version.model.project, "models.write")
        try:
            version = services.retry_version(version)
        except services.Conflict as e:
            return Response({"detail": str(e)}, status=409)
        return Response(VersionSerializer(version).data)


class VersionFileView(APIView):
    def get(self, request, pk):
        version = access.get_version(request.user, pk)
        path = absolute_path(version.file)
        if not path.exists():
            raise Http404
        etag = f'"{version.file_id}"'
        if request.headers.get("If-None-Match") == etag:
            return Response(status=304)
        response = FileResponse(
            path.open("rb"),
            as_attachment=True,
            filename=version.original_filename,
            content_type="application/octet-stream",
        )
        response["ETag"] = etag
        response["Cache-Control"] = "private, no-transform"
        return response


# --- members -------------------------------------------------------------------------------------


ROLES = [r.value for r in ProjectMembership.Role]


def open_order_counts(project) -> dict[int, int]:
    """Unfinished work orders a technician would lose with the role (work under review stays with them)."""
    rows = project.work_orders.filter(status__in=OPEN_ORDER, assignee__isnull=False).values_list("assignee_id")
    return dict(rows.annotate(n=Count("id")).order_by())


def member_json(m: ProjectMembership, open_tasks: int) -> dict:
    return {"user_id": m.user_id, "username": m.user.username, "role": m.role, "open_task_count": open_tasks}


def role_from(data) -> str:
    role = data.get("role")
    if role not in ROLES:
        raise ParseError({"role": f"Must be one of: {', '.join(ROLES)}."})
    return role


def member_error(e: members.MemberError) -> Response:
    return Response({"code": e.code, "detail": e.detail}, status=e.status)


def open_task_counts(project) -> dict[int, int]:
    rows = project.tasks.filter(status__in=OPEN_TASK, assignee__isnull=False).values_list("assignee_id")
    return dict(rows.annotate(n=Count("id")).order_by())


class MemberListView(APIView):
    def get_throttles(self):
        if self.request.method == "POST":
            self.throttle_scope = "members"
            return [ScopedRateThrottle()]
        return []

    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "members.list")
        counts = open_task_counts(project)
        ms = project.memberships.select_related("user").order_by("user__username")
        rows = [member_json(m, counts.get(m.user_id, 0)) for m in ms]
        if access.can(access.role_in(request.user, project), "service.manage"):  # service data: not for managers
            orders = open_order_counts(project)
            rows = [r | {"open_work_order_count": orders.get(r["user_id"], 0)} for r in rows]
        return Response(rows)

    def post(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "members.manage")
        data = json_object(request)
        username = required_text(data, "username", 150)
        try:
            m = members.add_member(request.user, project, username, role_from(data))
        except members.MemberError as e:
            return member_error(e)
        return Response(member_json(m, 0), status=201)


class MemberDetailView(APIView):
    def patch(self, request, pk, user_id):
        project = access.get_project(request.user, pk)
        access.require(request.user, project, "members.manage")
        role = role_from(json_object(request))
        try:
            m, released = members.change_role(request.user, project, user_id, role)
        except members.MemberError as e:
            return member_error(e)
        return Response({"member": member_json(m, open_task_counts(project).get(m.user_id, 0)), **released})

    def delete(self, request, pk, user_id):
        project = access.get_project(request.user, pk)
        try:
            released = members.remove_member(request.user, project, user_id)
        except members.MemberError as e:
            return member_error(e)
        return Response(released)

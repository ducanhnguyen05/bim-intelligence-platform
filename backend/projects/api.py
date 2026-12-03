"""REST API: authentication, projects, models and model versions (including uploads)."""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login, logout, password_validation
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import FileResponse, Http404
from django.middleware.csrf import get_token
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from rest_framework import status
from rest_framework.exceptions import ParseError
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from . import access, services
from .models import IfcModel, ModelVersion
from .serializers import ModelSerializer, ProjectSerializer, VersionSerializer
from .storage import UploadRejected, absolute_path


def user_json(user):
    return {"authenticated": True, "id": user.id, "username": user.username}


def required_text(data, field, max_len):
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ParseError({field: "This field is required."})
    if len(value) > max_len:
        raise ParseError({field: f"At most {max_len} characters."})
    return value.strip()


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
        username = required_text(request.data, "username", 150)
        password = request.data.get("password") or ""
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
        username = required_text(request.data, "username", 150)
        password = request.data.get("password") or ""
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
        name = required_text(request.data, "name", 200)
        description = request.data.get("description") or ""
        if not isinstance(description, str):
            raise ParseError({"description": "Must be text."})
        project = services.create_project(request.user, name, description)
        return Response(ProjectSerializer(project, context={"request": request}).data, status=201)


class ProjectDetailView(APIView):
    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        return Response(ProjectSerializer(project, context={"request": request}).data)

    def patch(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require_owner(request.user, project)
        if "name" in request.data:
            project.name = required_text(request.data, "name", 200)
        if "description" in request.data:
            project.description = str(request.data.get("description") or "")
        project.save()
        return Response(ProjectSerializer(project, context={"request": request}).data)

    def delete(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require_owner(request.user, project)
        project.delete()  # stored files are removed later by `manage.py gc_files`
        return Response(status=status.HTTP_204_NO_CONTENT)


class ModelListView(APIView):
    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        models = project.ifc_models.select_related("current_version")
        return Response(ModelSerializer(models, many=True).data)

    def post(self, request, pk):
        project = access.get_project(request.user, pk)
        access.require_owner(request.user, project)
        name = required_text(request.data, "name", 200)
        if project.ifc_models.filter(name=name).exists():
            return Response({"detail": "A model with this name already exists."}, status=400)
        model = IfcModel.objects.create(project=project, name=name, created_by=request.user)
        return Response(ModelSerializer(model).data, status=201)


class ModelDetailView(APIView):
    def get(self, request, pk):
        return Response(ModelSerializer(access.get_model(request.user, pk)).data)

    def patch(self, request, pk):
        model = access.get_model(request.user, pk)
        access.require_owner(request.user, model.project)
        name = required_text(request.data, "name", 200)
        if model.project.ifc_models.filter(name=name).exclude(pk=model.pk).exists():
            return Response({"detail": "A model with this name already exists."}, status=400)
        model.name = name
        model.save(update_fields=["name"])
        return Response(ModelSerializer(model).data)


# --- versions ------------------------------------------------------------------------------------


class VersionListView(APIView):
    parser_classes = [MultiPartParser]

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
        access.require_owner(request.user, model.project)
        # Refuse oversized uploads before Django reads the body.
        declared = int(request.META.get("CONTENT_LENGTH") or 0)
        if declared > settings.MAX_UPLOAD_BYTES + 64 * 1024:
            limit = settings.MAX_UPLOAD_BYTES // (1024 * 1024)
            return Response(
                {"code": "too_large", "detail": f"The file is larger than the {limit} MB upload limit."}, status=413
            )
        upload = request.FILES.get("file")
        if upload is None:
            return Response({"code": "no_file", "detail": "Send the IFC file in the 'file' field."}, status=400)
        try:
            version, created = services.add_version(model, request.user, upload.chunks(), upload.name)
        except UploadRejected as e:
            return Response({"code": e.code, "detail": e.message}, status=e.status)
        return Response(VersionSerializer(version).data, status=201 if created else 200)


class VersionDetailView(APIView):
    def get(self, request, pk):
        return Response(VersionSerializer(access.get_version(request.user, pk)).data)


class VersionRetryView(APIView):
    def post(self, request, pk):
        version = access.get_version(request.user, pk)
        access.require_owner(request.user, version.model.project)
        if version.status != ModelVersion.Status.FAILED:
            return Response({"detail": "Only failed versions can be retried."}, status=409)
        return Response(VersionSerializer(services.retry_version(version)).data)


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

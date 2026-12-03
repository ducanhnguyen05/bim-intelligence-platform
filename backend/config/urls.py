from django.contrib import admin
from django.urls import path
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from bim import api as bim_api
from projects import api


@api_view(["GET"])
@authentication_classes([])
@permission_classes([AllowAny])
def health(request):
    return Response({"status": "ok"})


urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/health", health, name="health"),
    # authentication
    path("api/auth/csrf", api.CsrfView.as_view(), name="auth-csrf"),
    path("api/auth/me", api.MeView.as_view(), name="auth-me"),
    path("api/auth/login", api.LoginView.as_view(), name="auth-login"),
    path("api/auth/logout", api.LogoutView.as_view(), name="auth-logout"),
    path("api/auth/register", api.RegisterView.as_view(), name="auth-register"),
    # projects and models
    path("api/projects/", api.ProjectListView.as_view(), name="project-list"),
    path("api/projects/<uuid:pk>/", api.ProjectDetailView.as_view(), name="project-detail"),
    path("api/projects/<uuid:pk>/models/", api.ModelListView.as_view(), name="model-list"),
    path("api/models/<uuid:pk>/", api.ModelDetailView.as_view(), name="model-detail"),
    path("api/models/<uuid:pk>/versions/", api.VersionListView.as_view(), name="version-list"),
    path("api/models/<uuid:pk>/objects/<str:global_id>/", bim_api.BimObjectView.as_view(), name="object-detail"),
    # versions
    path("api/versions/<uuid:pk>/", api.VersionDetailView.as_view(), name="version-detail"),
    path("api/versions/<uuid:pk>/retry/", api.VersionRetryView.as_view(), name="version-retry"),
    path("api/versions/<uuid:pk>/file", api.VersionFileView.as_view(), name="version-file"),
    path("api/versions/<uuid:pk>/elements/", bim_api.ElementListView.as_view(), name="element-list"),
    path(
        "api/versions/<uuid:pk>/elements/<str:global_id>/", bim_api.ElementDetailView.as_view(), name="element-detail"
    ),
]

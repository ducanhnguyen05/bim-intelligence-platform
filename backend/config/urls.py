from django.contrib import admin
from django.db import DatabaseError, connection
from django.urls import path
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from assistant import api as assistant_api
from bim import api as bim_api
from documents import api as documents_api
from logistics import api as logistics_api
from projects import api
from service import api as service_api
from tasks import api as tasks_api


@api_view(["GET"])
@authentication_classes([])
@permission_classes([AllowAny])
def health(request):
    """Liveness and readiness for load balancers and container health checks: 503 if PostgreSQL is unreachable."""
    try:
        with connection.cursor() as c:
            c.execute("SELECT 1")
    except DatabaseError:
        return Response({"status": "unavailable", "database": "unreachable"}, status=503)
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
    path("api/projects/<uuid:pk>/members/", api.MemberListView.as_view(), name="member-list"),
    path("api/projects/<uuid:pk>/members/<int:user_id>/", api.MemberDetailView.as_view(), name="member-detail"),
    path("api/projects/<uuid:pk>/tasks/", tasks_api.TaskListView.as_view(), name="task-list"),
    path("api/projects/<uuid:pk>/tasks/summary/", tasks_api.TaskSummaryView.as_view(), name="task-summary"),
    path("api/projects/<uuid:pk>/tasks/mine/summary/", tasks_api.MyTaskSummaryView.as_view(), name="task-mine-summary"),
    path("api/models/<uuid:pk>/", api.ModelDetailView.as_view(), name="model-detail"),
    path("api/models/<uuid:pk>/versions/", api.VersionListView.as_view(), name="version-list"),
    path("api/models/<uuid:pk>/objects/<str:global_id>/", bim_api.BimObjectView.as_view(), name="object-detail"),
    path(
        "api/models/<uuid:pk>/objects/<str:global_id>/confirm-identity/",
        bim_api.ConfirmIdentityView.as_view(),
        name="object-confirm-identity",
    ),
    # tasks
    path("api/tasks/<uuid:pk>/", tasks_api.TaskDetailView.as_view(), name="task-detail"),
    path("api/tasks/<uuid:pk>/status/", tasks_api.TaskStatusView.as_view(), name="task-status"),
    # versions
    path("api/versions/<uuid:pk>/", api.VersionDetailView.as_view(), name="version-detail"),
    path("api/versions/<uuid:pk>/retry/", api.VersionRetryView.as_view(), name="version-retry"),
    path("api/versions/<uuid:pk>/task-overlay/", tasks_api.TaskOverlayView.as_view(), name="task-overlay"),
    path("api/versions/<uuid:pk>/file", api.VersionFileView.as_view(), name="version-file"),
    path("api/versions/<uuid:pk>/elements/", bim_api.ElementListView.as_view(), name="element-list"),
    path(
        "api/versions/<uuid:pk>/elements/<str:global_id>/", bim_api.ElementDetailView.as_view(), name="element-detail"
    ),
    # logistics (v0.4.0, ADR-004)
    path("api/projects/<uuid:pk>/materials/", logistics_api.MaterialListView.as_view(), name="material-list"),
    path("api/materials/<uuid:pk>/", logistics_api.MaterialDetailView.as_view(), name="material-detail"),
    path(
        "api/projects/<uuid:pk>/inventory/transactions/",
        logistics_api.TransactionListView.as_view(),
        name="inventory-transactions",
    ),
    path("api/projects/<uuid:pk>/suppliers/", logistics_api.SupplierListView.as_view(), name="supplier-list"),
    path("api/projects/<uuid:pk>/deliveries/", logistics_api.DeliveryListView.as_view(), name="delivery-list"),
    path("api/deliveries/<uuid:pk>/", logistics_api.DeliveryDetailView.as_view(), name="delivery-detail"),
    path("api/delivery-lines/<uuid:pk>/", logistics_api.DeliveryLineView.as_view(), name="delivery-line-detail"),
    path("api/tasks/<uuid:pk>/materials/", logistics_api.TaskMaterialsView.as_view(), name="task-materials"),
    path("api/requirements/<uuid:pk>/", logistics_api.RequirementView.as_view(), name="requirement-detail"),
    path(
        "api/requirements/<uuid:pk>/cancel/", logistics_api.RequirementCancelView.as_view(), name="requirement-cancel"
    ),
    path(
        "api/requirements/<uuid:pk>/review/", logistics_api.RequirementReviewView.as_view(), name="requirement-review"
    ),
    path("api/projects/<uuid:pk>/requirements/", logistics_api.RequirementQueueView.as_view(), name="requirement-list"),
    path(
        "api/projects/<uuid:pk>/imports/template/", logistics_api.ImportTemplateView.as_view(), name="import-template"
    ),
    path("api/projects/<uuid:pk>/imports/", logistics_api.ImportListView.as_view(), name="import-list"),
    path("api/imports/<uuid:pk>/", logistics_api.ImportDetailView.as_view(), name="import-detail"),
    path("api/imports/<uuid:pk>/confirm/", logistics_api.ImportConfirmView.as_view(), name="import-confirm"),
    path(
        "api/projects/<uuid:pk>/logistics/summary/",
        logistics_api.LogisticsSummaryView.as_view(),
        name="logistics-summary",
    ),
    # service management (v0.6.0, ADR-006)
    path("api/projects/<uuid:pk>/service/summary/", service_api.SummaryView.as_view(), name="service-summary"),
    path("api/projects/<uuid:pk>/service/people/", service_api.PeopleView.as_view(), name="service-people"),
    path("api/projects/<uuid:pk>/assets/", service_api.AssetListView.as_view(), name="asset-list"),
    path("api/projects/<uuid:pk>/assets/bulk/", service_api.AssetBulkView.as_view(), name="asset-bulk"),
    path("api/assets/<uuid:pk>/", service_api.AssetDetailView.as_view(), name="asset-detail"),
    path("api/assets/<uuid:pk>/retire/", service_api.AssetRetireView.as_view(), name="asset-retire"),
    path("api/assets/<uuid:pk>/replace/", service_api.AssetReplaceView.as_view(), name="asset-replace"),
    path(
        "api/assets/<uuid:pk>/confirm-location/",
        service_api.AssetConfirmLocationView.as_view(),
        name="asset-confirm-location",
    ),
    path("api/assets/<uuid:pk>/plans/", service_api.AssetPlansView.as_view(), name="asset-plans"),
    path("api/projects/<uuid:pk>/maintenance-plans/", service_api.PlanListView.as_view(), name="maintenance-plan-list"),
    path("api/maintenance-plans/<uuid:pk>/", service_api.PlanDetailView.as_view(), name="maintenance-plan-detail"),
    path("api/maintenance-plans/<uuid:pk>/state/", service_api.PlanStateView.as_view(), name="maintenance-plan-state"),
    path(
        "api/maintenance-plans/<uuid:pk>/schedule/",
        service_api.PlanScheduleView.as_view(),
        name="maintenance-plan-schedule",
    ),
    path("api/projects/<uuid:pk>/service/due/", service_api.DueListView.as_view(), name="service-due"),
    path("api/versions/<uuid:pk>/service-overlay/", service_api.ServiceOverlayView.as_view(), name="service-overlay"),
    path("api/projects/<uuid:pk>/work-orders/", service_api.OrderListView.as_view(), name="work-order-list"),
    path("api/work-orders/<uuid:pk>/", service_api.OrderDetailView.as_view(), name="work-order-detail"),
    path("api/work-orders/<uuid:pk>/status/", service_api.OrderStatusView.as_view(), name="work-order-status"),
    path("api/work-orders/<uuid:pk>/submit/", service_api.OrderSubmitView.as_view(), name="work-order-submit"),
    path("api/work-orders/<uuid:pk>/review/", service_api.OrderReviewView.as_view(), name="work-order-review"),
    path("api/projects/<uuid:pk>/service-records/", service_api.RecordListView.as_view(), name="service-record-list"),
    path("api/service-records/<uuid:pk>/", service_api.RecordDetailView.as_view(), name="service-record-detail"),
    path(
        "api/service-records/<uuid:pk>/amendments/",
        service_api.RecordAmendmentsView.as_view(),
        name="service-record-amendments",
    ),
    path(
        "api/projects/<uuid:pk>/service-requests/", service_api.RequestListView.as_view(), name="service-request-list"
    ),
    path("api/service-requests/<uuid:pk>/", service_api.RequestDetailView.as_view(), name="service-request-detail"),
    path(
        "api/service-requests/<uuid:pk>/decide/", service_api.RequestDecideView.as_view(), name="service-request-decide"
    ),
    path("api/service-requests/<uuid:pk>/reply/", service_api.RequestReplyView.as_view(), name="service-request-reply"),
    path(
        "api/service-requests/<uuid:pk>/withdraw/",
        service_api.RequestWithdrawView.as_view(),
        name="service-request-withdraw",
    ),
    # operational documents (v0.6.0 CP3.1, ADR-007)
    path("api/projects/<uuid:pk>/documents/", documents_api.DocumentListView.as_view(), name="document-list"),
    path(
        "api/projects/<uuid:pk>/documents/summary/",
        documents_api.DocumentSummaryView.as_view(),
        name="document-summary",
    ),
    path("api/projects/<uuid:pk>/documents/search/", documents_api.SearchView.as_view(), name="document-search"),
    path("api/projects/<uuid:pk>/equipment-types/", documents_api.TypeListView.as_view(), name="equipment-type-list"),
    path("api/equipment-types/<uuid:pk>/", documents_api.TypeDetailView.as_view(), name="equipment-type-detail"),
    path("api/documents/<uuid:pk>/", documents_api.DocumentDetailView.as_view(), name="document-detail"),
    path("api/documents/<uuid:pk>/history/", documents_api.DocumentHistoryView.as_view(), name="document-history"),
    path("api/documents/<uuid:pk>/revisions/", documents_api.RevisionUploadView.as_view(), name="document-revisions"),
    path(
        "api/documents/<uuid:pk>/links/",
        documents_api.DocumentActionView.as_view(action="link"),
        name="document-links",
    ),
    path(
        "api/documents/<uuid:pk>/withdraw/",
        documents_api.DocumentActionView.as_view(action="withdraw"),
        name="document-withdraw",
    ),
    path(
        "api/documents/<uuid:pk>/archive/",
        documents_api.DocumentActionView.as_view(action="archive"),
        name="document-archive",
    ),
    path("api/document-links/<int:pk>/remove/", documents_api.LinkRemoveView.as_view(), name="document-link-remove"),
    path("api/document-revisions/<uuid:pk>/", documents_api.RevisionDetailView.as_view(), name="revision-detail"),
    path("api/document-revisions/<uuid:pk>/file", documents_api.RevisionFileView.as_view(), name="revision-file"),
    path("api/document-revisions/<uuid:pk>/pages/", documents_api.RevisionPagesView.as_view(), name="revision-pages"),
    path(
        "api/document-revisions/<uuid:pk>/submit/",
        documents_api.RevisionActionView.as_view(action="submit"),
        name="revision-submit",
    ),
    path(
        "api/document-revisions/<uuid:pk>/publish/",
        documents_api.RevisionActionView.as_view(action="publish"),
        name="revision-publish",
    ),
    path(
        "api/document-revisions/<uuid:pk>/reject/",
        documents_api.RevisionActionView.as_view(action="reject"),
        name="revision-reject",
    ),
    path(
        "api/document-revisions/<uuid:pk>/discard/",
        documents_api.RevisionActionView.as_view(action="discard"),
        name="revision-discard",
    ),
    path(
        "api/document-revisions/<uuid:pk>/retry/",
        documents_api.RevisionActionView.as_view(action="retry"),
        name="revision-retry",
    ),
    path("api/assets/<uuid:pk>/equipment-type/", documents_api.AssetTypeView.as_view(), name="asset-equipment-type"),
    path("api/assets/<uuid:pk>/warranty/", documents_api.AssetWarrantyView.as_view(), name="asset-warranty"),
    path("api/assets/<uuid:pk>/documents/", documents_api.AssetDocumentsView.as_view(), name="asset-documents"),
    path(
        "api/work-orders/<uuid:pk>/documents/",
        documents_api.OrderDocumentsView.as_view(),
        name="work-order-documents",
    ),
    # assistant (v0.5.0, ADR-005)
    path("api/projects/<uuid:pk>/assistant/", assistant_api.AssistantStatusView.as_view(), name="assistant-status"),
    path("api/projects/<uuid:pk>/assistant/ask/", assistant_api.AssistantAskView.as_view(), name="assistant-ask"),
    path(
        "api/projects/<uuid:pk>/assistant/proposals/",
        assistant_api.ProposalListView.as_view(),
        name="assistant-proposals",
    ),
    path(
        "api/assistant/proposals/<uuid:proposal_id>/",
        assistant_api.ProposalDetailView.as_view(),
        name="assistant-proposal",
    ),
    path(
        "api/assistant/proposals/<uuid:proposal_id>/confirm/",
        assistant_api.ProposalConfirmView.as_view(),
        name="assistant-proposal-confirm",
    ),
    path(
        "api/assistant/proposals/<uuid:proposal_id>/reject/",
        assistant_api.ProposalRejectView.as_view(),
        name="assistant-proposal-reject",
    ),
    path(
        "api/projects/<uuid:pk>/assistant/targets/",
        assistant_api.AssistantTargetsView.as_view(),
        name="assistant-targets",
    ),
    path(
        "api/assistant/runs/<uuid:run_id>/cancel/", assistant_api.AssistantCancelView.as_view(), name="assistant-cancel"
    ),
]

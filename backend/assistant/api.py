"""Assistant endpoints (ADR-005).

GET  /api/projects/<id>/assistant/       whether the assistant can be used here, by whom, with which provider
POST /api/projects/<id>/assistant/ask/   one question (or one draft action) -> one answer (synchronous, bounded)
POST /api/assistant/runs/<run_id>/cancel/  stop the caller's own run at its next check
GET  /api/projects/<id>/assistant/proposals/        the caller's own pending proposals here (page reload, CP3)
GET  /api/assistant/proposals/<id>/                 one of the caller's own proposals
POST /api/assistant/proposals/<id>/confirm/         execute it (requesting user only, by an explicit click)
POST /api/assistant/proposals/<id>/reject/          decline it (no change)

No endpoint starts a model server: when the configured local server is not running the answer is 503
ai_unavailable. Non-members get 404 as everywhere else; errors carry a stable `code`.
"""

from __future__ import annotations

from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from projects import access

from . import limits, orchestrator, policy, proposals, tools
from .policy import AssistantError


def _error(e: AssistantError) -> Response:
    return Response({"code": e.code, "detail": e.detail, **e.extra}, status=e.status)


class AssistantStatusView(APIView):
    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        role = access.role_in(request.user, project)
        decision = policy.decide(project)
        provider = decision.provider
        supported = bool(tools.registry(role))
        body = {
            "server": provider is not None,  # the server has the assistant switched on at all (else: no panel)
            "enabled": decision.enabled and supported,
            "code": decision.code if supported else "ai_role_unsupported",
            "tools": tools.registry(role) if decision.enabled else [],
            "proposal_tools": list(tools.PROPOSAL_TOOLS.get(role, ())) if decision.enabled else [],
            "proposal_minutes": proposals.lifetime().seconds // 60,
            "provider": None,
            "available": False,
        }
        if provider is not None:
            info = provider.info
            body["provider"] = {"name": info.name, "model": info.model, "label": info.label, "is_ai": info.is_ai}
            body["available"] = provider.available()  # a short GET /models: never starts a model server
        return Response(body)


class AssistantAskView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "assistant"

    def post(self, request, pk):
        data = request.data if isinstance(request.data, dict) else {}
        req = orchestrator.Ask(
            user=request.user,
            project_id=pk,
            question=data.get("question"),
            language=data.get("language", "en"),
            conversation=data.get("conversation"),
            run_id=data.get("run_id"),
            session_key=request.session.session_key,
            viewer=data.get("viewer"),
            draft_action=data.get("draft_action"),  # CP3.1: a draft's controls; then no question is needed
        )
        try:
            return Response(orchestrator.ask(req))
        except AssistantError as e:
            return _error(e)


class AssistantTargetsView(APIView):
    """Re-resolves viewer targets when the user clicks Highlight, Isolate or Focus (CP2): the references must be in
    the caller's own conversation token (bound to user, session, project and role) and still visible now, and each
    is resolved against the current model version. Stale or changed access gives 409, never old targets."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "assistant_targets"

    def post(self, request, pk):
        data = request.data if isinstance(request.data, dict) else {}
        try:
            return Response(orchestrator.targets(request.user, pk, data.get("conversation"), data.get("refs"),
                                                 request.session.session_key))  # fmt: skip
        except AssistantError as e:
            return _error(e)


class AssistantCancelView(APIView):
    def post(self, request, run_id):
        limits.request_cancel(request.user.pk, run_id)
        return Response({"status": "cancel_requested"}, status=202)


class ProposalView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "assistant_proposals"


class ProposalListView(ProposalView):
    """The caller's pending proposals in a project, re-checked against their current role (never anyone else's)."""

    def get(self, request, pk):
        project = access.get_project(request.user, pk)
        return Response({"proposals": proposals.pending_for(request.user, project)})


class ProposalDetailView(ProposalView):
    def get(self, request, proposal_id):
        return Response(proposals.detail(request.user, proposal_id))


class ProposalConfirmView(ProposalView):
    """One explicit confirmation of one proposal. Calls no model; runs the platform's own service in a transaction.
    Repeating it returns the committed result (200) and never executes again."""

    def post(self, request, proposal_id):
        try:
            card, executed = proposals.confirm(request.user, proposal_id)
        except proposals.ProposalError as e:
            return Response(e.body(), status=e.status)
        return Response({"proposal": card, "executed": executed}, status=200)


class ProposalRejectView(ProposalView):
    def post(self, request, proposal_id):
        try:
            return Response({"proposal": proposals.reject(request.user, proposal_id)})
        except proposals.ProposalError as e:
            return Response(e.body(), status=e.status)

"""Who may use the assistant on which project, with which provider (ADR-005). Enforced on the server only.

- The global switch (AI_ENABLED, AI_PROVIDER) and the project's ai_mode must both allow it. A project's ai_mode
  is "disabled" by default and changes only through the operator command `manage.py ai_policy`; for a private
  project, enabling local processing needs the operator's explicit approval flag.
- v0.5.0 has local providers only (the local model server, or the scripted test provider). There is no hosted
  provider and no fallback: when the configured provider is unavailable the answer is 503 ai_unavailable.
- Membership and role come from the database on every check, never from the client.
"""

from __future__ import annotations

from dataclasses import dataclass

from projects import access
from projects.models import Project

from . import providers


class AssistantError(Exception):
    def __init__(self, status: int, code: str, detail: str, **extra):
        super().__init__(code)
        self.status, self.code, self.detail, self.extra = status, code, detail, extra


DISABLED = AssistantError(409, "ai_disabled", "The assistant is not enabled for this project.")


@dataclass(frozen=True)
class Decision:
    enabled: bool
    code: str | None
    provider: providers.Provider | None


def decide(project: Project) -> Decision:
    provider = providers.configured()
    if provider is None or project.ai_mode != Project.AiMode.LOCAL:
        return Decision(False, "ai_disabled", provider)
    return Decision(True, None, provider)


def recheck(user, project_id, role: str) -> Project:
    """Re-read the project policy and the user's membership (before every model call, before every tool and before
    the answer is returned). Raises AssistantError when either changed."""
    project = Project.objects.filter(pk=project_id).only("id", "name", "ai_mode", "data_provenance").first()
    if project is None or access.role_in(user, project) != role:
        raise AssistantError(409, "ai_access_changed", "Your access to this project changed. Ask again.")
    if project.ai_mode != Project.AiMode.LOCAL or providers.configured() is None:
        raise AssistantError(409, "ai_disabled", "The assistant was disabled for this project.")
    return project

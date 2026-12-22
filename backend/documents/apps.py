from django.apps import AppConfig


class DocumentsConfig(AppConfig):
    """Operational documents: protected PDF storage, revisions, extraction, links, search (v0.6.0 CP3.1, ADR-007)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "documents"

    def ready(self):
        from . import checks  # noqa: F401 - registers the system checks

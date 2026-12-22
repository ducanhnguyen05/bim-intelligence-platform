"""System checks for document storage settings."""

from pathlib import Path

from django.conf import settings
from django.core.checks import Info, Warning, register


@register()
def database_disk_path(app_configs, **kwargs):
    """Without DOCUMENT_DB_DISK_PATH the worker cannot check free database space before it writes extracted text."""
    path = getattr(settings, "DOCUMENT_DB_DISK_PATH", "")
    if not path:
        return [
            Info(
                "DOCUMENT_DB_DISK_PATH is not set: the document worker and uploads cannot check free space on the "
                "database disk.",
                hint="Set DOCUMENT_DB_DISK_PATH to a folder on the PostgreSQL data filesystem (for example the data "
                "directory), readable by this process. Where the database runs elsewhere (another container or "
                "host), watch its disk separately.",
                id="documents.I001",
            )
        ]
    if not Path(path).exists():
        return [
            Warning(
                f"DOCUMENT_DB_DISK_PATH does not exist: {path}",
                hint="Point it to a folder on the PostgreSQL data filesystem.",
                id="documents.W002",
            )
        ]
    return []

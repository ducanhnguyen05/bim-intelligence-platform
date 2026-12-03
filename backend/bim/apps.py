from django.apps import AppConfig


class BimConfig(AppConfig):
    """IFC-derived data: stable BIM object anchors, per-version element snapshots and the ingestion pipeline."""

    name = "bim"
    default_auto_field = "django.db.models.BigAutoField"

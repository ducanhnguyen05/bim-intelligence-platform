from django.apps import AppConfig


class ServiceConfig(AppConfig):
    """Service management: registered assets, work orders, requests, completion records and their history."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "service"

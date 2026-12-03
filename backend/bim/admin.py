from django.contrib import admin

from projects.admin import ReadOnlyAdmin

from .models import BimObject, ElementSnapshot


@admin.register(BimObject)
class BimObjectAdmin(ReadOnlyAdmin):
    list_display = ["global_id", "ifc_class", "status", "model", "last_seen_version"]
    list_filter = ["status"]
    search_fields = ["global_id"]
    list_select_related = ["model", "last_seen_version"]


@admin.register(ElementSnapshot)
class ElementSnapshotAdmin(ReadOnlyAdmin):
    list_display = ["global_id", "ifc_class", "name", "storey_name", "version"]
    list_filter = ["ifc_class"]
    search_fields = ["global_id", "name"]
    list_select_related = ["version"]

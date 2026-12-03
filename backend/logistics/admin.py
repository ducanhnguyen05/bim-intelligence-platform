from django.contrib import admin

from projects.admin import ReadOnlyAdmin

from .models import Delivery, DeliveryLine, InventoryTxn, Material, Supplier, TaskMaterialRequirement


# Read-only: every change goes through the services, which check roles, take locks and write the ledger.
@admin.register(Material)
class MaterialAdmin(ReadOnlyAdmin):
    list_display = ["code", "name", "unit", "category", "archived_at", "project"]
    list_filter = ["unit"]
    search_fields = ["code", "name"]
    list_select_related = ["project"]


@admin.register(Supplier)
class SupplierAdmin(ReadOnlyAdmin):
    list_display = ["name", "project", "created_at"]
    list_select_related = ["project"]


@admin.register(Delivery)
class DeliveryAdmin(ReadOnlyAdmin):
    list_display = ["reference", "supplier", "project", "created_at"]
    list_select_related = ["supplier", "project"]


@admin.register(DeliveryLine)
class DeliveryLineAdmin(ReadOnlyAdmin):
    list_display = ["delivery", "material", "ordered_quantity", "received_quantity", "expected_date", "closed_at"]
    list_select_related = ["delivery", "material"]


@admin.register(TaskMaterialRequirement)
class RequirementAdmin(ReadOnlyAdmin):
    list_display = ["task", "material", "status", "required_quantity", "reserved_quantity", "issued_quantity"]
    list_filter = ["status"]
    list_select_related = ["task", "material"]


@admin.register(InventoryTxn)
class InventoryTxnAdmin(ReadOnlyAdmin):
    list_display = ["id", "at", "kind", "material", "on_hand_delta", "reserved_delta", "issued_delta", "actor_name"]
    list_filter = ["kind"]
    list_select_related = ["material"]

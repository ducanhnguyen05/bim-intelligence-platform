from django.contrib import admin

from .models import IfcModel, ModelVersion, Project, ProjectMembership, StoredFile


class ReadOnlyAdmin(admin.ModelAdmin):
    """For data written only by the upload and ingestion pipeline: viewable, never editable here."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class MembershipInline(admin.TabularInline):
    model = ProjectMembership
    extra = 0
    autocomplete_fields = ["user"]


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ["name", "created_by", "created_at"]
    search_fields = ["name"]
    inlines = [MembershipInline]


@admin.register(IfcModel)
class IfcModelAdmin(admin.ModelAdmin):
    list_display = ["name", "project", "current_version", "created_at"]
    list_select_related = ["project", "current_version"]
    search_fields = ["name", "project__name"]
    readonly_fields = ["current_version"]


@admin.register(ModelVersion)
class ModelVersionAdmin(ReadOnlyAdmin):
    list_display = ["model", "number", "status", "ifc_schema", "original_filename", "uploaded_at"]
    list_filter = ["status", "ifc_schema"]
    list_select_related = ["model"]


@admin.register(StoredFile)
class StoredFileAdmin(ReadOnlyAdmin):
    list_display = ["sha256", "size_bytes", "created_at"]

from rest_framework import serializers

from .models import IfcModel, ModelVersion, Project


class ProjectSerializer(serializers.ModelSerializer):
    role = serializers.SerializerMethodField()
    model_count = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = ["id", "name", "description", "created_at", "updated_at", "role", "model_count"]
        read_only_fields = ["id", "created_at", "updated_at", "role", "model_count"]

    def get_role(self, obj):
        user = self.context["request"].user
        return next((m.role for m in obj.memberships.all() if m.user_id == user.id), None)

    def get_model_count(self, obj):
        return obj.ifc_models.count()


class VersionSerializer(serializers.ModelSerializer):
    uploaded_by = serializers.CharField(source="uploaded_by.username", default=None, read_only=True)
    sha256 = serializers.CharField(source="file_id", read_only=True)
    size_bytes = serializers.IntegerField(source="file.size_bytes", read_only=True)
    is_current = serializers.SerializerMethodField()

    class Meta:
        model = ModelVersion
        fields = [
            "id", "model", "number", "status", "is_current", "original_filename", "uploaded_by", "uploaded_at",
            "size_bytes", "sha256", "ifc_schema", "attempts", "started_at", "finished_at", "error", "warnings",
            "stats", "length_unit_scale", "extractor_version", "ifcopenshell_version",
        ]  # fmt: skip
        read_only_fields = fields

    def get_is_current(self, obj):
        return obj.model.current_version_id == obj.pk


class VersionBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = ModelVersion
        fields = ["id", "number", "status", "original_filename", "uploaded_at", "ifc_schema"]
        read_only_fields = fields


class ModelSerializer(serializers.ModelSerializer):
    current_version = VersionBriefSerializer(read_only=True)
    latest_version = serializers.SerializerMethodField()

    class Meta:
        model = IfcModel
        fields = ["id", "project", "name", "current_version", "latest_version", "created_at"]
        read_only_fields = ["id", "project", "current_version", "latest_version", "created_at"]

    def get_latest_version(self, obj):
        latest = obj.versions.order_by("-number").first()
        return VersionBriefSerializer(latest).data if latest else None

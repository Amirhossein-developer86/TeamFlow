from rest_framework import serializers

from apps.audits.models import AuditLog
from apps.organizations.api.v1.serializers import UserBriefSerializer


class AuditLogSerializer(serializers.ModelSerializer):
    actor = UserBriefSerializer(read_only=True)  # null: the system
    model = serializers.CharField(source="content_type.model", read_only=True)
    task = serializers.IntegerField(source="related_task_id", read_only=True)

    class Meta:
        model = AuditLog
        fields = (
            "id",
            "actor",
            "action",
            "model",
            "object_id",
            "object_repr",
            "changes",
            "task",
            "created_at",
        )
        read_only_fields = fields

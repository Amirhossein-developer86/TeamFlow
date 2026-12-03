from rest_framework import serializers

from apps.notifications.models import Notification
from apps.organizations.api.v1.serializers import UserBriefSerializer


class NotificationSerializer(serializers.ModelSerializer):
    """
    A notification as the REST API and the WebSocket show it. The only thing a
    client can change is `is_read` (`read_at` follows it).
    """

    organization = serializers.IntegerField(source="organization_id", read_only=True)
    actor = UserBriefSerializer(read_only=True)  # null: the system
    task = serializers.IntegerField(source="task_id", read_only=True)
    comment = serializers.IntegerField(source="comment_id", read_only=True)  # null unless a mention

    class Meta:
        model = Notification
        fields = (
            "id",
            "organization",
            "type",
            "message",
            "actor",
            "task",
            "comment",
            "is_read",
            "read_at",
            "created_at",
        )
        read_only_fields = tuple(field for field in fields if field != "is_read")

    def validate(self, attrs):
        # PATCH is partial, but `is_read` is the only thing there is to edit.
        if "is_read" not in attrs:
            raise serializers.ValidationError({"is_read": "This field is required."})
        return attrs

    def update(self, instance, validated_data):
        if validated_data["is_read"]:
            instance.mark_read()
        else:
            instance.mark_unread()
        return instance

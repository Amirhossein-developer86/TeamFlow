import re

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from rest_framework import serializers

from apps.comments.models import Comment
from apps.organizations.api.v1.serializers import UserBriefSerializer
from apps.organizations.models import Membership
from apps.organizations.permissions import ADMIN_ROLES
from apps.teams.models import TeamMembership

User = get_user_model()

# `@name@company.com`: the mention is the email address of the user. The first
# character must not be part of a word, so the address inside "mail x@acme.com"
# is not a mention.
MENTION_RE = re.compile(r"(?<![\w.+-])@([\w.+-]+@[\w-]+(?:\.[\w-]+)+)")
MAX_MENTIONS = 20


def resolve_mentions(comment):
    """
    The users named in the comment, who may be mentioned: active members of the
    organization who can see the task (owners/admins of the organization and
    members of the team of the project). The author never mentions himself, and
    unknown or ineligible addresses are silently ignored.
    """
    emails = {email.lower() for email in MENTION_RE.findall(comment.body)}
    if not emails:
        return []
    emails = sorted(emails)[:MAX_MENTIONS]

    organization_members = Membership.objects.filter(
        organization_id=comment.organization_id
    ).values("user_id")
    organization_admins = Membership.objects.filter(
        organization_id=comment.organization_id, role__in=ADMIN_ROLES
    ).values("user_id")
    team_members = TeamMembership.objects.filter(team_id=comment.task.project.team_id).values(
        "user_id"
    )
    users = User.objects.filter(email__in=emails, is_active=True, pk__in=organization_members)
    users = users.filter(Q(pk__in=organization_admins) | Q(pk__in=team_members))
    return list(users.exclude(pk=comment.author_id).order_by("id"))


class CommentSerializer(serializers.ModelSerializer):
    """Context: request, and `task` when a comment is created."""

    author = UserBriefSerializer(read_only=True)
    mentions = UserBriefSerializer(many=True, read_only=True)

    class Meta:
        model = Comment
        fields = ("id", "task", "author", "body", "mentions", "created_at", "updated_at")
        read_only_fields = ("id", "task", "author", "mentions", "created_at", "updated_at")
        extra_kwargs = {"body": {"max_length": 5000}}

    def validate(self, attrs):
        # PATCH is partial, but the body is the only thing a comment has to edit.
        if "body" not in attrs:
            raise serializers.ValidationError({"body": "This field is required."})
        return attrs

    def create(self, validated_data):
        request = self.context["request"]
        with transaction.atomic():
            comment = Comment.objects.create(
                organization=request.tenant,
                task=self.context["task"],
                author=request.user,
                body=validated_data["body"],
            )
            comment.mentions.set(resolve_mentions(comment))
        return comment

    def update(self, instance, validated_data):
        body = validated_data["body"]
        if body == instance.body:
            return instance
        with transaction.atomic():
            instance.body = body
            instance.save(update_fields=["body", "updated_at"])
            instance.mentions.set(resolve_mentions(instance))
        return instance

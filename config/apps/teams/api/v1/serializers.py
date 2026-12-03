from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.organizations.api.v1.serializers import UserBriefSerializer
from apps.organizations.models import Membership as OrganizationMembership
from apps.teams.models import Team, TeamMembership
from apps.teams.permissions import ADMIN_MANAGEABLE_ROLES, Role, get_effective_role

User = get_user_model()

# Same message for "no such user" and "user of another organization", so the
# endpoint cannot be used to find out which emails exist in other tenants.
NOT_AN_ORGANIZATION_MEMBER = "No member of this organization has this email."


class TeamSerializer(serializers.ModelSerializer):
    my_role = serializers.SerializerMethodField()
    members_count = serializers.SerializerMethodField()

    class Meta:
        model = Team
        fields = (
            "id",
            "name",
            "description",
            "my_role",
            "members_count",
            "created_by",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "created_by", "created_at", "updated_at")

    def get_my_role(self, obj):
        """The user's own role in the team (null for an organization admin who is not in it)."""
        if hasattr(obj, "my_role"):  # annotated by the views
            return obj.my_role
        request = self.context["request"]
        return (
            TeamMembership.objects.filter(team=obj, user=request.user)
            .values_list("role", flat=True)
            .first()
        )

    def get_members_count(self, obj):
        count = getattr(obj, "members_count", None)
        if count is None:
            count = obj.memberships.count()
        return count

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("This field may not be blank.")
        duplicates = Team.objects.filter(
            organization=self.context["request"].tenant, name__iexact=value
        )
        if self.instance is not None:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise serializers.ValidationError("A team with this name already exists.")
        return value

    def create(self, validated_data):
        request = self.context["request"]
        with transaction.atomic():
            team = Team.objects.create(
                organization=request.tenant, created_by=request.user, **validated_data
            )
            TeamMembership.objects.create(team=team, user=request.user, role=Role.OWNER)
        return team


class TeamMembershipSerializer(serializers.ModelSerializer):
    user = UserBriefSerializer(read_only=True)

    class Meta:
        model = TeamMembership
        fields = ("id", "user", "role", "joined_at")
        read_only_fields = fields


class AddTeamMemberSerializer(serializers.Serializer):
    """Add a member of the organization to the team (context: request and team)."""

    email = serializers.EmailField()
    role = serializers.ChoiceField(choices=TeamMembership.Role.choices, default=Role.MEMBER)

    def validate_role(self, value):
        actor_role = get_effective_role(self.context["request"], self.context["team"])
        if actor_role != Role.OWNER and value not in ADMIN_MANAGEABLE_ROLES:
            raise PermissionDenied("Only an owner can add admins or owners.")
        return value

    def validate(self, attrs):
        request = self.context["request"]
        team = self.context["team"]
        email = attrs["email"].strip().lower()
        # The user must already belong to the organization of the team.
        organization_member = (
            OrganizationMembership.objects.select_related("user")
            .filter(organization=request.tenant, user__email__iexact=email, user__is_active=True)
            .first()
        )
        if organization_member is None:
            raise serializers.ValidationError({"email": NOT_AN_ORGANIZATION_MEMBER})
        if TeamMembership.objects.filter(team=team, user=organization_member.user).exists():
            raise serializers.ValidationError({"email": "This user is already in the team."})
        attrs["user"] = organization_member.user
        return attrs

    def create(self, validated_data):
        try:
            with transaction.atomic():
                return TeamMembership.objects.create(
                    team=self.context["team"],
                    user=validated_data["user"],
                    role=validated_data["role"],
                )
        except IntegrityError:
            raise serializers.ValidationError({"email": "This user is already in the team."})


class UpdateTeamMemberRoleSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=TeamMembership.Role.choices)

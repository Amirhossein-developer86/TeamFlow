from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.organizations.models import Membership, Organization

User = get_user_model()


class UserBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ("id", "email", "first_name", "last_name")
        read_only_fields = fields


class OrganizationSerializer(serializers.ModelSerializer):
    my_role = serializers.SerializerMethodField()
    members_count = serializers.SerializerMethodField()

    class Meta:
        model = Organization
        fields = (
            "id",
            "name",
            "slug",
            "description",
            "is_active",
            "my_role",
            "members_count",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "slug", "is_active", "created_at", "updated_at")

    def get_my_role(self, obj):
        # The list/detail views annotate this; fall back to a query otherwise
        # (e.g. right after creating an organization).
        role = getattr(obj, "my_role", None)
        if role is None:
            request = self.context.get("request")
            role = (
                Membership.objects.filter(organization=obj, user=request.user)
                .values_list("role", flat=True)
                .first()
            )
        return role

    def get_members_count(self, obj):
        count = getattr(obj, "members_count", None)
        if count is None:
            count = obj.memberships.count()
        return count

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("This field may not be blank.")
        return value

    def create(self, validated_data):
        user = self.context["request"].user
        with transaction.atomic():
            organization = Organization.objects.create(created_by=user, **validated_data)
            Membership.objects.create(
                organization=organization, user=user, role=Membership.Role.OWNER
            )
        return organization


class MembershipSerializer(serializers.ModelSerializer):
    user = UserBriefSerializer(read_only=True)

    class Meta:
        model = Membership
        fields = ("id", "user", "role", "joined_at")
        read_only_fields = fields


class AddMemberSerializer(serializers.Serializer):
    """Add an existing user to the current organization (the tenant of the request)."""

    email = serializers.EmailField()
    role = serializers.ChoiceField(choices=Membership.Role.choices, default=Membership.Role.MEMBER)

    def validate_role(self, value):
        actor = self.context["request"].membership
        # Admins can only add plain members; owners can add any role.
        if actor.role != Membership.Role.OWNER and value != Membership.Role.MEMBER:
            raise PermissionDenied("Only an owner can add admins or owners.")
        return value

    def validate(self, attrs):
        organization = self.context["request"].tenant
        email = attrs["email"].strip().lower()
        user = User.objects.filter(email__iexact=email, is_active=True).first()
        if user is None:
            raise serializers.ValidationError({"email": "No active user with this email."})
        if Membership.objects.filter(organization=organization, user=user).exists():
            raise serializers.ValidationError(
                {"email": "This user is already a member of the organization."}
            )
        attrs["user"] = user
        return attrs

    def create(self, validated_data):
        organization = self.context["request"].tenant
        try:
            with transaction.atomic():
                return Membership.objects.create(
                    organization=organization,
                    user=validated_data["user"],
                    role=validated_data["role"],
                )
        except IntegrityError:
            raise serializers.ValidationError(
                {"email": "This user is already a member of the organization."}
            )


class UpdateMemberRoleSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=Membership.Role.choices)


class DashboardParamsSerializer(serializers.Serializer):
    """Query string of the dashboard: ?days=30&limit=10 (every value is validated, a wrong one is a 400)."""

    days = serializers.IntegerField(min_value=1, max_value=365, default=30)  # length of the period
    limit = serializers.IntegerField(min_value=1, max_value=50, default=10)  # users in `top_users`

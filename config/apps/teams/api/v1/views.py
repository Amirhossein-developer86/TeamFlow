from django.db import transaction
from django.db.models import Count, OuterRef, Subquery
from django.shortcuts import get_object_or_404
from rest_framework import mixins, status, viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.projects.filters import ListQueryMixin
from apps.teams.models import Team, TeamMembership
from apps.teams.permissions import Role, TeamPolicyPermission

from .serializers import (
    AddTeamMemberSerializer,
    TeamMembershipSerializer,
    TeamSerializer,
    UpdateTeamMemberRoleSerializer,
)

# Every endpoint works inside the tenant named by the X-Organization header
# (resolved by TenantMiddleware, verified by resolve_membership in the permission).


def visible_teams(request):
    """
    The teams of the current tenant the user may know about: all of them for
    owners/admins of the organization, only their own teams for everybody else.
    A hidden team is a 404, never a 403.
    """
    teams = Team.objects.for_organization(request.tenant)
    if not request.membership.has_admin_rights:
        teams = teams.filter(
            pk__in=TeamMembership.objects.filter(user=request.user).values("team_id")
        )
    return teams


def annotated_teams(request):
    my_role = TeamMembership.objects.filter(team=OuterRef("pk"), user=request.user).values("role")[:1]
    return (
        visible_teams(request)
        .annotate(members_count=Count("memberships"), my_role=Subquery(my_role))
        .order_by("name", "id")
    )


class TeamViewSet(ListQueryMixin, viewsets.ModelViewSet):
    """
    list      GET    /teams/       the teams I can see (?q=text&ordering=name)
    create    POST   /teams/       create a team (organization owners and admins)
    retrieve  GET    /teams/<id>/
    update    PATCH  /teams/<id>/
    destroy   DELETE /teams/<id>/
    """

    serializer_class = TeamSerializer
    permission_classes = [IsAuthenticated, TeamPolicyPermission]
    policy_actions = {
        "GET": "team.view",
        "POST": "team.create",
        "PATCH": "team.update",
        "DELETE": "team.delete",
    }
    lookup_url_kwarg = "team_id"
    lookup_value_regex = "[0-9]{1,18}"  # a bigger number cannot be an id: the URL does not match (404)
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    search_fields = ["name", "description"]
    ordering_fields = ("name", "created_at")
    ordering = ("name", "id")

    def get_queryset(self):
        return annotated_teams(self.request)


class TeamScopedMixin:
    """Finds the team of the URL inside the visible teams of the tenant."""

    def get_team(self, check_permissions=True):
        if not hasattr(self, "_team"):
            self._team = get_object_or_404(visible_teams(self.request), pk=self.kwargs["team_id"])
            if check_permissions:
                self.check_object_permissions(self.request, self._team)
        return self._team


class TeamMemberViewSet(TeamScopedMixin, ListQueryMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    """
    The members of one team (`teams/<team_id>/members/...`, see `urls.py`).

    list:     any member of the team.
    create:   add a member of the organization to the team.
    retrieve: any member of the team.
    update:   PATCH change the role (team owner only; the last owner cannot be demoted).
    destroy:  remove a member. Owners can remove anyone, admins can remove members
              and viewers, and everybody can remove themselves (leave) - except the last owner.

    Owners and admins of the organization act as owners of every team.
    The membership is always looked up inside the team of the URL (404 otherwise).
    """

    permission_classes = [IsAuthenticated, TeamPolicyPermission]
    policy_actions = {
        "GET": "member.view",
        "POST": "member.add",
        "PATCH": "member.change_role",
        "DELETE": "member.remove",
    }
    lookup_url_kwarg = "membership_id"
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_serializer_class(self):
        if self.action == "create":
            return AddTeamMemberSerializer
        if self.action == "partial_update":
            return UpdateTeamMemberRoleSerializer
        return TeamMembershipSerializer

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.action in ("list", "create"):
            context["team"] = self.get_team()
        return context

    def get_queryset(self):
        # For one membership the team only has to be visible here; what the user may
        # do with the membership is decided by the policy in get_object() (so that
        # everybody can still remove themselves from the team).
        team = self.get_team(check_permissions=self.action in ("list", "create"))
        return TeamMembership.objects.filter(team=team).select_related("user", "team")

    @staticmethod
    def _ensure_not_last_owner(membership):
        owner_ids = list(
            TeamMembership.objects.select_for_update()
            .filter(team_id=membership.team_id, role=Role.OWNER)
            .values_list("pk", flat=True)
        )
        if len(owner_ids) <= 1:
            raise ValidationError({"detail": "The team must keep at least one owner."})

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        membership = serializer.save()
        return Response(
            TeamMembershipSerializer(membership, context=self.get_serializer_context()).data,
            status=status.HTTP_201_CREATED,
        )

    def retrieve(self, request, *args, **kwargs):
        membership = self.get_object()
        return Response(TeamMembershipSerializer(membership, context=self.get_serializer_context()).data)

    def partial_update(self, request, *args, **kwargs):
        membership = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_role = serializer.validated_data["role"]
        with transaction.atomic():
            if membership.role == Role.OWNER and new_role != Role.OWNER:
                self._ensure_not_last_owner(membership)
            membership.role = new_role
            membership.save(update_fields=["role"])
        return Response(TeamMembershipSerializer(membership, context=self.get_serializer_context()).data)

    def destroy(self, request, *args, **kwargs):
        membership = self.get_object()
        with transaction.atomic():
            if membership.role == Role.OWNER:
                self._ensure_not_last_owner(membership)
            membership.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

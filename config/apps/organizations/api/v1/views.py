from datetime import datetime, time, timedelta
from drf_spectacular.utils import extend_schema

from django.db import transaction
from django.db.models import Count, Max, OuterRef, Q, Subquery
from django.db.models.functions import TruncDate
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.audits.models import AuditLog
from apps.organizations.models import Membership, Organization
from apps.organizations.permissions import (
    IsOrganizationAdmin,
    IsOrganizationAdminOrReadOnly,
    IsOrganizationMember,
    IsOrganizationOwner,
)

from apps.projects.filters import ListQueryMixin
from apps.projects.models import Project
from apps.tasks.models import Task
from apps.teams.models import Team

from .serializers import (
    AddMemberSerializer,
    DashboardParamsSerializer,
    MembershipSerializer,
    OrganizationSerializer,
    UpdateMemberRoleSerializer,
)


def organizations_of(user):
    """Active organizations of the user, annotated with `my_role` and `members_count`."""
    my_role = Membership.objects.filter(organization=OuterRef("pk"), user=user).values("role")[:1]
    return (
        Organization.objects.active()
        .for_user(user)
        .annotate(members_count=Count("memberships"), my_role=Subquery(my_role))
        .order_by("name", "id")
    )


class OrganizationViewSet(ListQueryMixin, viewsets.ModelViewSet):
    """
    list      GET    /organizations/       my organizations (the tenant header is not needed)
    create    POST   /organizations/       create one (the creator becomes its owner)
    current   GET    /organizations/current/  the organization named by the tenant header (X-Organization: <id or slug>)
    retrieve  GET    /organizations/<id>/  any member
    update    PATCH  /organizations/<id>/  owner/admin
    destroy   DELETE /organizations/<id>/  owner only

    A user who is not a member gets 404, exactly like for a non-existing id.
    """

    serializer_class = OrganizationSerializer
    lookup_url_kwarg = "organization_id"
    lookup_value_regex = "[0-9]{1,18}"  # a bigger number cannot be an id: the URL does not match (404)
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    search_fields = ["name", "description"]
    ordering_fields = ("name", "created_at")
    ordering = ("name", "id")

    def get_permissions(self):
        if self.action == "current":
            return [IsAuthenticated(), IsOrganizationMember()]
        if not self.detail:  # the list of my organizations, and creating one
            return [IsAuthenticated()]
        if self.request.method == "DELETE":
            return [IsAuthenticated(), IsOrganizationOwner()]
        return [IsAuthenticated(), IsOrganizationAdminOrReadOnly()]

    def get_queryset(self):
        return organizations_of(self.request.user)

    @action(detail=False, methods=["get"], url_path="current", url_name="current")
    def current(self, request, *args, **kwargs):
        return Response(self.get_serializer(request.tenant).data)


class OrganizationMemberViewSet(
    ListQueryMixin, mixins.ListModelMixin, viewsets.GenericViewSet
):
    """
    The members of one organization (`organizations/<organization_id>/members/...`, see `urls.py`).

    list:     any member.
    create:   add an existing user by email (owner/admin).
    retrieve: any member.
    update:   PATCH change the role (owner only; the last owner cannot be demoted).
    destroy:  remove a member. Owners can remove anyone, admins can remove plain
              members, and every member can remove themselves (leave) - except the last owner.

    The membership is always looked up inside the organization of the URL, so a
    membership id of another organization is a 404.
    """

    lookup_url_kwarg = "membership_id"
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAuthenticated(), IsOrganizationAdmin()]
        if self.request.method == "PATCH":
            return [IsAuthenticated(), IsOrganizationOwner()]
        return [IsAuthenticated(), IsOrganizationMember()]

    def get_serializer_class(self):
        if self.action == "create":
            return AddMemberSerializer
        if self.action == "partial_update":
            return UpdateMemberRoleSerializer
        return MembershipSerializer

    def get_queryset(self):
        return Membership.objects.filter(
            organization_id=self.kwargs["organization_id"]
        ).select_related("user")

    @staticmethod
    def _ensure_not_last_owner(membership):
        owner_ids = list(
            Membership.objects.select_for_update()
            .filter(organization_id=membership.organization_id, role=Membership.Role.OWNER)
            .values_list("pk", flat=True)
        )
        if len(owner_ids) <= 1:
            raise ValidationError(
                {"detail": "The organization must keep at least one owner."}
            )

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        membership = serializer.save()
        return Response(
            MembershipSerializer(membership, context=self.get_serializer_context()).data,
            status=status.HTTP_201_CREATED,
        )

    def retrieve(self, request, *args, **kwargs):
        membership = self.get_object()
        return Response(MembershipSerializer(membership, context=self.get_serializer_context()).data)

    def partial_update(self, request, *args, **kwargs):
        membership = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_role = serializer.validated_data["role"]
        with transaction.atomic():
            if membership.role == Membership.Role.OWNER and new_role != Membership.Role.OWNER:
                self._ensure_not_last_owner(membership)
            membership.role = new_role
            membership.save(update_fields=["role"])
        return Response(MembershipSerializer(membership, context=self.get_serializer_context()).data)

    def destroy(self, request, *args, **kwargs):
        membership = self.get_object()
        actor = request.membership
        is_self = membership.user_id == request.user.id

        if not is_self:
            if not actor.has_admin_rights:
                raise PermissionDenied("Only owners and admins can remove other members.")
            if actor.role == Membership.Role.ADMIN and membership.role != Membership.Role.MEMBER:
                raise PermissionDenied("Admins can only remove plain members.")

        with transaction.atomic():
            if membership.role == Membership.Role.OWNER:
                self._ensure_not_last_owner(membership)
            membership.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Dashboard of the organization (section 11)
#
# Everything is computed with a fixed number of aggregate queries (GROUP BY /
# conditional COUNT), never with a loop over projects or tasks, so the cost does
# not grow with the amount of data. Every queryset starts from
# `for_organization(...)`: the dashboard can only ever see its own tenant.
# ---------------------------------------------------------------------------


def _percent(part, whole):
    return round(part * 100 / whole, 1) if whole else 0.0


def projects_overview(organization):
    """Number of projects: total / active / archived, and per team (teams without projects too)."""
    totals = Project.objects.for_organization(organization).aggregate(
        total=Count("id"),
        active=Count("id", filter=Q(status=Project.Status.ACTIVE)),
        archived=Count("id", filter=Q(status=Project.Status.ARCHIVED)),
    )
    by_team = (
        Team.objects.for_organization(organization)
        .annotate(
            projects_count=Count("projects"),
            active_count=Count("projects", filter=Q(projects__status=Project.Status.ACTIVE)),
        )
        .order_by("-projects_count", "name", "id")
        .values("id", "name", "projects_count", "active_count")
    )
    return {
        **totals,
        "by_team": [
            {
                "id": row["id"],
                "name": row["name"],
                "projects": row["projects_count"],
                "active": row["active_count"],
            }
            for row in by_team
        ],
    }


def tasks_overview(organization, today, since):
    """
    State of the tasks (subtasks included). A task is *completed* when it sits in a
    "done" column (`completed_at` is set); the others are *open*. `overdue` and
    `unassigned` only count open tasks.
    """
    tasks = Task.objects.for_organization(organization)
    open_tasks = Q(completed_at__isnull=True)
    totals = tasks.aggregate(
        total=Count("id"),
        completed=Count("id", filter=Q(completed_at__isnull=False)),
        overdue=Count("id", filter=open_tasks & Q(end_date__lt=today)),
        unassigned=Count("id", filter=open_tasks & Q(assignee__isnull=True)),
        created_in_period=Count("id", filter=Q(created_at__gte=since)),
        completed_in_period=Count("id", filter=Q(completed_at__gte=since)),
    )

    # The column is the status of a task. Columns are per project, so the same name
    # of different projects ("To Do") is added up.
    by_status = (
        tasks.values("column__name", "column__is_done")
        .annotate(count=Count("id"))
        .order_by("column__is_done", "column__name")
    )
    open_by_priority = dict(
        tasks.filter(open_tasks).order_by().values_list("priority").annotate(count=Count("id"))
    )

    return {
        **totals,
        "open": totals["total"] - totals["completed"],
        "completion_rate": _percent(totals["completed"], totals["total"]),
        "by_status": [
            {
                "status": row["column__name"],
                "is_done": row["column__is_done"],
                "count": row["count"],
            }
            for row in by_status
        ],
        # all four priorities are always present (0 when there is no task)
        "open_by_priority": [
            {"priority": value, "label": label, "count": open_by_priority.get(value, 0)}
            for value, label in reversed(Task.Priority.choices)
        ],
    }


def activity_overview(organization, start_date, today, since, limit):
    """
    What the users did in the period, from the audit log (`apps/audits`): totals, the
    most active users and the number of actions per day (days without action = 0,
    ready for a chart).
    """
    logs = AuditLog.objects.for_organization(organization).filter(created_at__gte=since)
    totals = logs.aggregate(
        actions=Count("id"),
        active_users=Count("actor_id", distinct=True),
        system_actions=Count("id", filter=Q(actor__isnull=True)),  # Celery, shell, ...
    )

    Action = AuditLog.Action
    top_users = (
        logs.filter(actor__isnull=False)
        .values("actor_id", "actor__email", "actor__first_name", "actor__last_name")
        .annotate(
            actions=Count("id"),
            created=Count("id", filter=Q(action=Action.CREATED)),
            updated=Count("id", filter=Q(action=Action.UPDATED)),
            deleted=Count("id", filter=Q(action=Action.DELETED)),
            last_activity=Max("created_at"),
        )
        .order_by("-actions", "actor_id")[:limit]
    )

    per_day = dict(
        logs.annotate(day=TruncDate("created_at"))
        .values_list("day")
        .annotate(actions=Count("id"))
        .order_by("day")
    )
    days = (today - start_date).days + 1
    daily = []
    for offset in range(days):
        day = start_date + timedelta(days=offset)
        daily.append({"date": day.isoformat(), "actions": per_day.get(day, 0)})

    return {
        **totals,
        "top_users": [
            {
                "id": row["actor_id"],
                "email": row["actor__email"],
                "name": f"{row['actor__first_name']} {row['actor__last_name']}".strip()
                or row["actor__email"],
                "actions": row["actions"],
                "created": row["created"],
                "updated": row["updated"],
                "deleted": row["deleted"],
                "last_activity": row["last_activity"],
            }
            for row in top_users
        ],
        "daily": daily,
    }

@extend_schema(
    parameters=[DashboardParamsSerializer],
)

class DashboardView(APIView):
    """
    GET /organizations/<organization_id>/dashboard/?days=30&limit=10    (organization owner only)

    The management dashboard of one organization:

    * `projects`: how many (total / active / archived / per team),
    * `tasks`: their state (open, completed, overdue, unassigned, per column name, per
      priority, created / completed during the period),
    * `activity`: what the users did during the last `days` days (1..365, default 30,
      today included): the total, the `limit` (1..50, default 10) most active users and
      the actions per day.

    Admins and members get 403, somebody outside the organization gets 404 (exactly like
    for the other organization endpoints), and the data is always the data of this
    organization only.
    """

    permission_classes = [IsAuthenticated, IsOrganizationOwner]
    throttle_classes = [*api_settings.DEFAULT_THROTTLE_CLASSES, ScopedRateThrottle]
    throttle_scope = "dashboard"
    http_method_names = ["get", "head", "options"]

    def get(self, request, *args, **kwargs):
        params = DashboardParamsSerializer(data=request.query_params)
        params.is_valid(raise_exception=True)
        days, limit = params.validated_data["days"], params.validated_data["limit"]

        organization = request.tenant
        today = timezone.localdate()
        start_date = today - timedelta(days=days - 1)
        since = timezone.make_aware(datetime.combine(start_date, time.min))

        return Response(
            {
                "organization": {
                    "id": organization.pk,
                    "name": organization.name,
                    "members": Membership.objects.filter(organization=organization).count(),
                    "teams": Team.objects.for_organization(organization).count(),
                },
                "period": {"days": days, "from": start_date, "to": today},
                "projects": projects_overview(organization),
                "tasks": tasks_overview(organization, today, since),
                "activity": activity_overview(organization, start_date, today, since, limit),
            }
        )

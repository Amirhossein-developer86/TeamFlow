import django_filters
from django.shortcuts import get_object_or_404
from rest_framework import mixins, viewsets
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.permissions import IsAuthenticated

from apps.audits.models import AuditLog
from apps.organizations.permissions import IsOrganizationAdmin
from apps.projects.filters import IdFilter, ListQueryMixin, date_filter
from apps.projects.permissions import ProjectPolicyPermission
from apps.tasks.filters import visible_tasks

from .serializers import AuditLogSerializer

# Every endpoint works inside the tenant named by the X-Organization header.


def audit_logs(request):
    return AuditLog.objects.for_organization(request.tenant).select_related(
        "actor", "content_type"
    )


class AuditLogPagination(LimitOffsetPagination):
    default_limit = 50
    max_limit = 200


class AuditLogFilter(django_filters.FilterSet):
    """?action=created|updated|deleted &actor=<user id> &model=task|comment|... &task=<task id>
    &date_from=YYYY-MM-DD &date_to=YYYY-MM-DD"""

    action = django_filters.ChoiceFilter(choices=AuditLog.Action.choices)
    actor = IdFilter(field_name="actor_id")
    task = IdFilter(field_name="related_task_id")
    model = django_filters.CharFilter(
        field_name="content_type__model", lookup_expr="iexact"
    )
    date_from = date_filter("created_at", "date__gte")
    date_to = date_filter("created_at", "date__lte")

    class Meta:
        model = AuditLog
        fields = []


class TaskActivityViewSet(
    ListQueryMixin, mixins.ListModelMixin, viewsets.GenericViewSet
):
    """The history of one task: its own changes, its comments and its attachments, newest first."""

    serializer_class = AuditLogSerializer
    permission_classes = [IsAuthenticated, ProjectPolicyPermission]
    policy_actions = {"GET": "task.view"}

    def get_queryset(self):
        task = get_object_or_404(
            visible_tasks(self.request).select_related("project__team"),
            pk=self.kwargs["task_id"],
        )
        self.check_object_permissions(self.request, task)
        return audit_logs(self.request).filter(related_task_id=task.pk)


class AuditLogViewSet(ListQueryMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    """
    The audit log of the organization (owners and admins only), newest first.
    Filters: see `AuditLogFilter`. Paginated with ?limit=&offset= (50 per page by default).
    """

    serializer_class = AuditLogSerializer
    permission_classes = [IsAuthenticated, IsOrganizationAdmin]
    pagination_class = AuditLogPagination

    filterset_class = AuditLogFilter
    ordering_fields = ("created_at",)
    ordering = ("-created_at", "-id")

    def get_queryset(self):
        return audit_logs(self.request)

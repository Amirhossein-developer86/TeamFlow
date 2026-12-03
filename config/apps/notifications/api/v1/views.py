import django_filters
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.notifications.models import Notification
from apps.organizations.permissions import IsOrganizationMember
from apps.projects.filters import IdFilter, ListQueryMixin, TrueFalseFilter

from .serializers import NotificationSerializer

# Every endpoint works inside the tenant named by the X-Organization header, and
# only on the notifications of the user who makes the request (any role of the
# organization may use them: nobody reads the notifications of somebody else).


def my_notifications(request):
    return Notification.objects.for_member(request.user.pk, request.tenant.pk)


class NotificationPagination(LimitOffsetPagination):
    default_limit = 20
    max_limit = 100


class NotificationFilter(django_filters.FilterSet):
    """?is_read=true|false &type=task_assigned|comment_mention &task=<task id>"""

    is_read = TrueFalseFilter(method="filter_is_read")
    type = django_filters.ChoiceFilter(choices=Notification.Type.choices)
    task = IdFilter(field_name="task_id")

    class Meta:
        model = Notification
        fields = []

    def filter_is_read(self, queryset, name, value):
        return queryset.filter(is_read=(value == "true"))


class NotificationViewSet(
    ListQueryMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """
    list         GET    /notifications/              my notifications, newest first (20 per page)
    retrieve     GET    /notifications/<id>/
    update       PATCH  /notifications/<id>/         {"is_read": true|false}
    destroy      DELETE /notifications/<id>/         dismiss it
    unread_count GET    /notifications/unread-count/ the badge of the bell
    read_all     POST   /notifications/read-all/     mark all of them as read

    Filters: see `NotificationFilter`; ?ordering=created_at; ?limit=&offset=.
    """

    serializer_class = NotificationSerializer
    permission_classes = [IsAuthenticated, IsOrganizationMember]
    pagination_class = NotificationPagination
    lookup_url_kwarg = "notification_id"
    lookup_value_regex = (
        "[0-9]{1,18}"  # a bigger number cannot be an id: the URL does not match (404)
    )
    http_method_names = [
        "get",
        "post",
        "patch",
        "delete",
        "head",
        "options",
    ]  # POST: read-all only

    filterset_class = NotificationFilter
    ordering_fields = ("created_at",)
    ordering = ("-created_at", "-id")

    def get_queryset(self):
        return my_notifications(self.request).select_related("actor")

    @action(
        detail=False, methods=["get"], url_path="unread-count", url_name="unread-count"
    )
    def unread_count(self, request, *args, **kwargs):
        return Response({"unread_count": my_notifications(request).unread().count()})

    @action(detail=False, methods=["post"], url_path="read-all", url_name="read-all")
    def read_all(self, request, *args, **kwargs):
        updated = my_notifications(request).mark_read()
        return Response({"updated": updated, "unread_count": 0})

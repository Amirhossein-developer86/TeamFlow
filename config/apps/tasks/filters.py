import django_filters
from django.db.models import Count, Prefetch
from rest_framework.exceptions import ValidationError

from apps.projects.filters import IdFilter, TrueFalseFilter, date_filter
from apps.tasks.models import Attachment, Label, Task
from apps.teams.api.v1.views import visible_teams

TASK_ORDERING = (
    "position",
    "priority",
    "title",
    "start_date",
    "end_date",
    "created_at",
    "updated_at",
)


def id_or(value, keyword, name):
    """`?assignee=none` / `?parent=none`: the keyword or an id (anything else is a 400)."""
    if value == keyword:
        return None
    if not value.isdigit() or len(value) > 18:
        raise ValidationError({name: ["Use an id or '%s'." % keyword]})
    return int(value)


class TaskFilter(django_filters.FilterSet):
    """
    ?project=<id>&column=<id>&assignee=<id|me|none>&priority=1..4&label=<id>
    &parent=<id|none>&start_date_after/before=YYYY-MM-DD
    &end_date_after/before=YYYY-MM-DD&completed=true|false

    Search (`?q=text`) and `?ordering=-priority,end_date` come from the ViewSet.
    """

    project = IdFilter(field_name="project_id")
    column = IdFilter(field_name="column_id")
    label = IdFilter(field_name="labels")
    assignee = django_filters.CharFilter(method="filter_assignee")
    priority = django_filters.ChoiceFilter(choices=Task.Priority.choices)
    parent = django_filters.CharFilter(method="filter_parent")
    completed = TrueFalseFilter(method="filter_completed")
    start_date_after = date_filter("start_date", "gte")
    start_date_before = date_filter("start_date", "lte")
    end_date_after = date_filter("end_date", "gte")
    end_date_before = date_filter("end_date", "lte")

    class Meta:
        model = Task
        fields = []

    def filter_assignee(self, queryset, name, value):
        if value == "me":
            return queryset.filter(assignee=self.request.user)
        user_id = id_or(value, "none", name)
        if user_id is None:
            return queryset.filter(assignee__isnull=True)
        return queryset.filter(assignee_id=user_id)

    def filter_parent(self, queryset, name, value):
        parent_id = id_or(value, "none", name)
        if parent_id is None:
            return queryset.filter(parent__isnull=True)
        return queryset.filter(parent_id=parent_id)

    def filter_completed(self, queryset, name, value):
        return queryset.filter(completed_at__isnull=(value == "false"))


class LabelFilter(django_filters.FilterSet):
    """?project=<id>"""

    project = IdFilter(field_name="project_id")

    class Meta:
        model = Label
        fields = []


class AttachmentFilter(django_filters.FilterSet):
    """?kind=file|image&status=pending|ready|failed (`?q=` searches the name of the file)"""

    kind = django_filters.ChoiceFilter(choices=Attachment.Kind.choices)
    status = django_filters.ChoiceFilter(choices=Attachment.Status.choices)

    class Meta:
        model = Attachment
        fields = []


# ---------------------------------------------------------------------------
# What the user may see (always inside the current tenant) and the
# optimized querysets used by the list / detail endpoints.
# ---------------------------------------------------------------------------


def visible_tasks(request):
    """Tasks of the projects the user may see, inside the current tenant."""
    return Task.objects.for_organization(request.tenant).filter(
        project__team__in=visible_teams(request)
    )


def visible_attachments(request):
    """Attachments of the tasks the user may see, inside the current tenant."""
    return (
        Attachment.objects.for_organization(request.tenant)
        .filter(task__project__team__in=visible_teams(request))
        .select_related("uploaded_by", "task__project__team")
    )


def visible_labels(request):
    return Label.objects.for_organization(request.tenant).filter(
        project__team__in=visible_teams(request)
    )


def task_cards():
    """Light tasks for lists and boards: one query for the tasks, one for all their labels."""
    return (
        Task.objects.select_related("assignee")
        .prefetch_related("labels")
        .annotate(subtasks_count=Count("subtasks", distinct=True))
    )


def task_details(request):
    """One task with everything the detail endpoint shows (no extra query per subtask)."""
    return (
        visible_tasks(request)
        .select_related("assignee", "project__team")
        .prefetch_related(
            "labels",
            Prefetch("subtasks", queryset=task_cards().order_by("position", "id")),
        )
        .annotate(subtasks_count=Count("subtasks", distinct=True))
    )

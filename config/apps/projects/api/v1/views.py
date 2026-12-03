from django.db import transaction
from django.db.models import Count, Prefetch
from django.shortcuts import get_object_or_404
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from drf_spectacular.utils import extend_schema
from apps.comments.models import Comment
from apps.projects.filters import ListQueryMixin, ProjectFilter, visible_projects
from apps.projects.models import Column
from apps.projects.permissions import ProjectPolicyPermission
from apps.projects.search import (
    headline,
    project_vector,
    rank,
    search_query,
    task_vector,
    comment_vector,
)
from apps.projects.services import move_column, renumber
from apps.tasks.filters import task_cards, visible_tasks

from .serializers import (
    SEARCH_TYPES,
    BoardColumnSerializer,
    ColumnSerializer,
    CommentSearchSerializer,
    MoveColumnSerializer,
    ProjectBriefSerializer,
    ProjectSearchSerializer,
    ProjectSerializer,
    SearchParamsSerializer,
    TaskSearchSerializer,
)

# Every endpoint works inside the tenant named by the X-Organization header
# (resolved by TenantMiddleware, verified by resolve_membership in the permission).
# What the user may do is decided by the policy table in `apps.projects.permissions`.


def annotated_projects(request):
    return visible_projects(request).annotate(
        columns_count=Count("columns", distinct=True),
        tasks_count=Count("tasks", distinct=True),
    )


class ProjectViewSet(ListQueryMixin, viewsets.ModelViewSet):
    """
    list      GET    /projects/       the projects I can see: ?team=<id>&status=active|archived&q=&ordering=
                                      (`q`: full-text search, best match first unless `ordering` is given)
    create    POST   /projects/       create a project in one of my teams
    retrieve  GET    /projects/<id>/
    update    PATCH  /projects/<id>/
    destroy   DELETE /projects/<id>/
    board     GET    /projects/<id>/board/   the whole Kanban board in one request
    """

    serializer_class = ProjectSerializer
    permission_classes = [IsAuthenticated, ProjectPolicyPermission]
    policy_actions = {
        "GET": "project.view",
        "POST": "project.create",
        "PATCH": "project.update",
        "DELETE": "project.delete",
    }
    lookup_url_kwarg = "project_id"
    lookup_value_regex = (
        "[0-9]{1,18}"  # a bigger number cannot be an id: the URL does not match (404)
    )
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    filterset_class = ProjectFilter
    fts_vector = staticmethod(
        project_vector
    )  # ?q= : full-text search of name and description
    ordering_fields = ("name", "created_at", "start_date", "end_date")
    ordering = ("name", "id")

    def get_queryset(self):
        return annotated_projects(self.request)

    @action(
        detail=True,
        methods=["get"],
        url_path="board",
        url_name="board",
        serializer_class=BoardColumnSerializer,
    )
    def board(self, request, *args, **kwargs):
        """
        The whole Kanban board in one request: the columns in order, each with its
        top-level tasks in order. Four queries however many tasks there are
        (project, columns, tasks with assignee, labels).
        """
        project = get_object_or_404(visible_projects(request), pk=kwargs["project_id"])
        self.check_object_permissions(request, project)
        columns = (
            Column.objects.filter(project=project)
            .annotate(tasks_count=Count("tasks"))
            .order_by("position", "id")
            .prefetch_related(
                Prefetch(
                    "tasks",
                    queryset=task_cards()
                    .filter(parent__isnull=True)
                    .order_by("position", "id"),
                    to_attr="board_tasks",
                )
            )
        )
        return Response(
            {
                "project": ProjectBriefSerializer(project).data,
                "columns": BoardColumnSerializer(
                    columns, many=True, context={"request": request}
                ).data,
            }
        )


class ProjectScopedMixin:
    """Finds the project of the URL inside the visible projects of the tenant (404 otherwise)."""

    def get_project(self):
        if not hasattr(self, "_project"):
            self._project = get_object_or_404(
                visible_projects(self.request), pk=self.kwargs["project_id"]
            )
            self.check_object_permissions(self.request, self._project)
        return self._project

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["project"] = self.get_project()
        return context


class ColumnViewSet(ProjectScopedMixin, ListQueryMixin, viewsets.ModelViewSet):
    """
    The columns of one project (`projects/<project_id>/columns/...`, see `urls.py`):
    list, create, retrieve, update (rename), destroy, and `move`:
    POST {"position": 0} puts the column at that index of the board (drag & drop of columns).
    """

    serializer_class = ColumnSerializer
    permission_classes = [IsAuthenticated, ProjectPolicyPermission]
    policy_actions = {
        "GET": "column.view",
        "POST": "column.manage",
        "PATCH": "column.manage",
        "DELETE": "column.manage",
    }
    lookup_url_kwarg = "column_id"
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        columns = Column.objects.filter(project=self.get_project()).annotate(
            tasks_count=Count("tasks")
        )
        if self.action == "list":
            return columns.order_by(
                "position", "id"
            )  # annotate(Count) drops Meta.ordering, so say it explicitly
        return columns.select_related("project__team")

    def perform_destroy(self, instance):
        if instance.tasks.exists():
            raise ValidationError(
                {"detail": "Move or delete the tasks of this column first."}
            )
        with transaction.atomic():
            instance.delete()
            renumber(list(Column.objects.filter(project_id=instance.project_id)))

    def move(self, request, *args, **kwargs):
        column = self.get_object()
        serializer = MoveColumnSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        move_column(column, serializer.validated_data["position"])
        columns = (
            Column.objects.filter(project=column.project)
            .annotate(tasks_count=Count("tasks"))
            .order_by("position", "id")
        )
        return Response(
            ColumnSerializer(
                columns, many=True, context=self.get_serializer_context()
            ).data,
            status=status.HTTP_200_OK,
        )


# ---------------------------------------------------------------------------
# Global search: projects + tasks + comments in one request
# ---------------------------------------------------------------------------


def search_page(queryset, vector_factory, query, limit, offset):
    """
    `(number of matches, ids of one page in rank order)`. The ids come from a light
    query (no joins, no headlines): ts_headline is expensive, so it only runs for
    the rows of the page, in `fetch_hits`.
    """
    matches = queryset.alias(fts=vector_factory()).filter(fts=query)
    count = matches.count()
    ranked = (
        matches.annotate(search_rank=rank(vector_factory(), query))
        .order_by("-search_rank", "-pk")
        .values_list("pk", flat=True)
    )
    return count, list(ranked[offset : offset + limit])


def fetch_hits(queryset, ids, **annotations):
    """The rows of `ids`, in the order of `ids`, with rank and headlines."""
    rows = {row.pk: row for row in queryset.filter(pk__in=ids).annotate(**annotations)}
    return [rows[pk] for pk in ids if pk in rows]


def search_projects(request, query, limit, offset):
    visible = visible_projects(request)
    count, ids = search_page(visible, project_vector, query, limit, offset)
    hits = fetch_hits(
        visible,
        ids,
        search_rank=rank(project_vector(), query),
        name_headline=headline("name", query, whole=True),
        description_headline=headline("description", query),
    )
    return count, ProjectSearchSerializer(hits, many=True).data


def search_tasks(request, query, limit, offset):
    visible = visible_tasks(request)
    count, ids = search_page(visible, task_vector, query, limit, offset)
    hits = fetch_hits(
        visible.select_related("project", "column", "assignee"),
        ids,
        search_rank=rank(task_vector(), query),
        title_headline=headline("title", query, whole=True),
        description_headline=headline("description", query),
    )
    return count, TaskSearchSerializer(hits, many=True).data


def search_comments(request, query, limit, offset):
    # A comment is visible when its task is (the team rules of `visible_tasks`).
    visible = Comment.objects.filter(task__in=visible_tasks(request))
    count, ids = search_page(visible, comment_vector, query, limit, offset)
    hits = fetch_hits(
        visible.select_related("author", "task__project"),
        ids,
        search_rank=rank(comment_vector(), query),
        body_headline=headline("body", query),
    )
    return count, CommentSearchSerializer(hits, many=True).data


SEARCHERS = {
    "projects": search_projects,
    "tasks": search_tasks,
    "comments": search_comments,
}


@extend_schema(
    parameters=[SearchParamsSerializer],
)


class SearchView(APIView):
    """
    GET /search/?q=login bug[&type=tasks,comments][&limit=10][&offset=0]

    Full-text search (PostgreSQL) of the projects, tasks and comments the user may see
    inside the tenant of the `X-Organization` header:

        {"query": "login bug",
         "projects": {"count": 0, "results": []},
         "tasks":    {"count": 2, "results": [{"id": ..., "title": ..., "title_headline": ..., "rank": ...}]},
         "comments": {"count": 1, "results": [...]}}

    * Every word must match the beginning of a word (`log bu` finds "Fix login bug").
    * Best match first; a hit in the title / name weighs more than one in the description.
    * `limit` / `offset` apply to each type; `count` is the total of that type.
    * What the user may see is decided exactly like in the list endpoints (`visible_projects`,
      `visible_tasks`): owners/admins of the organization see everything of the tenant,
      everybody else only the teams they belong to. Another tenant is never searched.
    """

    permission_classes = [IsAuthenticated, ProjectPolicyPermission]
    policy_actions = {
        "GET": "project.view"
    }  # the same right as listing projects, tasks, comments
    throttle_classes = [*api_settings.DEFAULT_THROTTLE_CLASSES, ScopedRateThrottle]
    throttle_scope = "search"
    http_method_names = ["get", "head", "options"]

    def get(self, request, *args, **kwargs):
        params = SearchParamsSerializer(data=request.query_params)
        params.is_valid(raise_exception=True)
        data = params.validated_data

        query = search_query(data["q"])  # None: the text has no word (only punctuation)
        wanted = data.get("type") or SEARCH_TYPES
        body = {"query": data["q"]}
        for name in SEARCH_TYPES:
            if name not in wanted:
                continue
            if query is None:
                body[name] = {"count": 0, "results": []}
                continue
            count, results = SEARCHERS[name](
                request, query, data["limit"], data["offset"]
            )
            body[name] = {"count": count, "results": results}
        return Response(body)

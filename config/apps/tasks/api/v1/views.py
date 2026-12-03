from urllib.parse import quote

from django.conf import settings
from django.http import FileResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from apps.projects.filters import ListQueryMixin
from apps.projects.permissions import ProjectPolicyPermission
from apps.projects.search import task_vector
from apps.tasks.filters import (
    TASK_ORDERING,
    AttachmentFilter,
    LabelFilter,
    TaskFilter,
    task_cards,
    task_details,
    visible_attachments,
    visible_labels,
    visible_tasks,
)
from apps.tasks.models import Attachment
from apps.tasks.services import move_task

from .serializers import (
    AttachmentSerializer,
    LabelSerializer,
    MoveTaskSerializer,
    TaskDetailSerializer,
    TaskSerializer,
)

# Every endpoint works inside the tenant named by the X-Organization header.
# What the user may do is decided by the policy table in `apps.projects.permissions`
# (`policy_actions`: by HTTP method, or by the name of a ViewSet action).


class TaskViewSet(ListQueryMixin, viewsets.ModelViewSet):
    """
    list      GET    /tasks/       the tasks I can see (filters: see `TaskFilter`)
    create    POST   /tasks/       create a task (`project` in the body; the team role must allow it)
    retrieve  GET    /tasks/<id>/  any member of the team
    update    PATCH  /tasks/<id>/  owner/admin/member
    destroy   DELETE /tasks/<id>/  owner/admin, and the member who created the task
    move      POST   /tasks/<id>/move/      {"column": <id>, "position": <index>}: what drag & drop sends
    subtasks  GET/POST /tasks/<id>/subtasks/  the subtasks of a task (one level only)

    Search `?q=` (full-text, best match first unless `ordering` is given), ordering
    `?ordering=-priority,end_date` and pagination `?limit=&offset=` come from `ListQueryMixin`.
    """

    permission_classes = [IsAuthenticated, ProjectPolicyPermission]
    policy_actions = {
        "GET": "task.view",
        "POST": "task.create",
        "PATCH": "task.update",
        "DELETE": "task.delete",
        "move": "task.move",
    }
    lookup_url_kwarg = "task_id"
    lookup_value_regex = "[0-9]{1,18}"  # a bigger number cannot be an id: the URL does not match (404)
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    filterset_class = TaskFilter
    fts_vector = staticmethod(task_vector)  # ?q= : full-text search of title and description
    ordering_fields = TASK_ORDERING
    ordering = ("-created_at", "-id")

    def get_serializer_class(self):
        if self.action in ("list", "subtasks"):
            return TaskSerializer
        return TaskDetailSerializer

    def get_queryset(self):
        if self.action == "list":
            return task_cards().filter(pk__in=visible_tasks(self.request).values("pk"))
        return task_details(self.request)

    # -- subtasks -----------------------------------------------------------

    def get_parent(self):
        if not hasattr(self, "_parent"):
            self._parent = get_object_or_404(
                visible_tasks(self.request).select_related("project__team"),
                pk=self.kwargs["task_id"],
            )
            self.check_object_permissions(self.request, self._parent)
        return self._parent

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.action in ("subtasks", "create_subtask"):
            context["parent"] = self.get_parent()
        return context

    @action(detail=True, methods=["get"], url_path="subtasks", url_name="subtasks")
    def subtasks(self, request, *args, **kwargs):
        """The subtasks of a task (one level only: a subtask cannot have subtasks)."""
        queryset = task_cards().filter(parent=self.get_parent()).order_by("position", "id")
        page = self.paginate_queryset(queryset)
        if page is not None:
            return self.get_paginated_response(self.get_serializer(page, many=True).data)
        return Response(self.get_serializer(queryset, many=True).data)

    @subtasks.mapping.post
    def create_subtask(self, request, *args, **kwargs):
        return self.create(request, *args, **kwargs)

    # -- drag & drop --------------------------------------------------------

    @action(detail=True, methods=["post"], url_path="move", url_name="move")
    def move(self, request, *args, **kwargs):
        """Moves the task to that place, renumbers both columns and sets/clears `completed_at`."""
        task = self.get_object()
        serializer = MoveTaskSerializer(data=request.data, context={"request": request, "task": task})
        serializer.is_valid(raise_exception=True)
        move_task(
            task,
            serializer.validated_data["column"],
            serializer.validated_data.get("position"),
        )
        task = task_details(request).get(pk=task.pk)
        return Response(TaskDetailSerializer(task, context={"request": request}).data)


class LabelViewSet(ListQueryMixin, viewsets.ModelViewSet):
    """Labels of the projects I can see: ?project=<id>&q=text&ordering=name (create: `project` in the body)."""

    serializer_class = LabelSerializer
    permission_classes = [IsAuthenticated, ProjectPolicyPermission]
    policy_actions = {
        "GET": "label.view",
        "POST": "label.manage",
        "PATCH": "label.manage",
        "DELETE": "label.manage",
    }
    lookup_url_kwarg = "label_id"
    lookup_value_regex = "[0-9]{1,18}"
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    filterset_class = LabelFilter
    search_fields = ["name"]
    ordering_fields = ("name", "created_at")
    ordering = ("name", "id")

    def get_queryset(self):
        queryset = visible_labels(self.request)
        if self.action == "list":
            return queryset
        return queryset.select_related("project__team")


class AttachmentViewSet(ListQueryMixin, viewsets.ModelViewSet):
    """
    The files and images of a task (`tasks/<task_id>/attachments/`, see `urls.py`):
      list    GET   the attachments of a task, oldest first (?kind=image&status=ready&q=name)
      create  POST  upload one file (`multipart/form-data`, field `file`; viewers cannot)
    and one attachment (`attachments/<attachment_id>/`):
      retrieve GET     the details of a file
      download GET     `.../download/` the bytes (`?thumbnail=1`: the small preview of an image)
      destroy  DELETE  owners/admins of the team and the person who uploaded the file

    The file is checked before it is stored (`apps/tasks/validators.py`); its checksum and
    thumbnail are made in the background (`apps/tasks/tasks.py`).
    """

    serializer_class = AttachmentSerializer
    permission_classes = [IsAuthenticated, ProjectPolicyPermission]
    policy_actions = {
        "GET": "attachment.view",
        "POST": "attachment.create",
        "DELETE": "attachment.delete",
    }
    parser_classes = [MultiPartParser, FormParser]
    lookup_url_kwarg = "attachment_id"
    http_method_names = ["get", "post", "delete", "head", "options"]

    filterset_class = AttachmentFilter
    search_fields = ["original_name"]
    ordering_fields = ("created_at", "size", "original_name")
    ordering = ("created_at", "id")

    def get_throttles(self):
        throttles = super().get_throttles()
        if self.action == "create":  # uploads have a stricter rate of their own
            self.throttle_scope = "upload"
            throttles.append(ScopedRateThrottle())
        return throttles

    def get_task(self):
        if not hasattr(self, "_task"):
            self._task = get_object_or_404(
                visible_tasks(self.request).select_related("project__team"),
                pk=self.kwargs["task_id"],
            )
            self.check_object_permissions(self.request, self._task)
        return self._task

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.action == "create":
            context["task"] = self.get_task()
        return context

    def get_queryset(self):
        queryset = visible_attachments(self.request)
        if self.action == "list":
            return queryset.filter(task=self.get_task())
        return queryset

    @action(detail=True, methods=["get"], url_path="download", url_name="download")
    def download(self, request, *args, **kwargs):
        """
        The bytes of the file, after the permission check. S3: a redirect to a signed URL that
        expires in a few minutes; local storage: the file itself. A file is always sent as a
        download (`attachment`), never shown by the browser, so it can never run as a page.
        """
        attachment = self.get_object()
        if attachment.status == Attachment.Status.FAILED:
            raise NotFound("This file could not be processed.")

        preview = request.query_params.get("thumbnail") in ("1", "true") and bool(attachment.thumbnail)
        stored = attachment.thumbnail if preview else attachment.file
        content_type = "image/webp" if preview else attachment.content_type
        filename = f"thumbnail-{attachment.pk}.webp" if preview else attachment.original_name

        if settings.USE_S3:
            disposition = "inline" if preview else "attachment"
            url = stored.storage.url(
                stored.name,
                parameters={
                    "ResponseContentType": content_type,
                    "ResponseContentDisposition": f"{disposition}; filename*=UTF-8''{quote(filename)}",
                },
                expire=settings.AWS_QUERYSTRING_EXPIRE,
            )
            return HttpResponseRedirect(url)

        try:
            handle = stored.storage.open(stored.name, "rb")
        except FileNotFoundError:
            raise NotFound("The file is missing from the storage.")
        response = FileResponse(
            handle, content_type=content_type, as_attachment=not preview, filename=filename
        )
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, no-store"
        return response

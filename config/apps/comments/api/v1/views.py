from django.shortcuts import get_object_or_404
from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated

from apps.comments.models import Comment
from apps.projects.filters import ListQueryMixin
from apps.projects.permissions import ProjectPolicyPermission
from apps.projects.search import comment_vector
from apps.tasks.filters import visible_tasks

from .serializers import CommentSerializer

# Every endpoint works inside the tenant named by the X-Organization header.
# What the user may do is decided by the policy table in `apps.projects.permissions`
# (comment.view / comment.create / comment.update / comment.delete).


def comment_cards():
    return Comment.objects.select_related("author").prefetch_related("mentions")


class CommentViewSet(ListQueryMixin, viewsets.ModelViewSet):
    """
    The comments of a task (`tasks/<task_id>/comments/`, see `urls.py`):
      list    GET    the comments of a task, oldest first (`?q=text`: only the ones that match, best first)
      create  POST   add a comment (viewers cannot)
    and one comment (`comments/<comment_id>/`):
      retrieve GET    anybody who sees the task
      update   PATCH  only the author
      destroy  DELETE the author, and owners/admins of the team
    """

    serializer_class = CommentSerializer
    permission_classes = [IsAuthenticated, ProjectPolicyPermission]
    policy_actions = {
        "GET": "comment.view",
        "POST": "comment.create",
        "PATCH": "comment.update",
        "DELETE": "comment.delete",
    }
    lookup_url_kwarg = "comment_id"
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    # `?q=` on the comments of a task: full-text search, the best match first.
    fts_vector = staticmethod(comment_vector)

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
        if self.action == "list":
            return comment_cards().filter(task=self.get_task())
        return comment_cards().filter(task__in=visible_tasks(self.request)).select_related(
            "task__project__team"
        )

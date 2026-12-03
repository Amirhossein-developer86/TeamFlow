from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.db import models

from apps.organizations.models import TenantModel
from apps.projects.search import comment_vector

# Create your models here.


class Comment(TenantModel):
    """
    A comment on a task. `mentions` are the people named in the text with
    `@their.email@company.com` (see `resolve_mentions` in the serializers);
    only people who may see the task can be mentioned.
    """

    task = models.ForeignKey("tasks.Task", on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="comments",
    )
    body = models.TextField()
    mentions = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name="mentioned_in_comments"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            # the comments of a task, oldest first
            models.Index(fields=["task", "created_at"], name="comment_task_created_idx"),
            # full-text search of the text, see apps/projects/search.py
            GinIndex(comment_vector(), name="comment_fts_gin_idx"),
        ]

    def __str__(self):
        return self.body[:60]

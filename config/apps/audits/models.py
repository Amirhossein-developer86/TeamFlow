from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models

from apps.organizations.models import TenantManager

# Create your models here.


class AuditLog(models.Model):
    """
    One entry of the history: *who* did *what* to *which object*.

    * `content_object` points to any model (GenericForeignKey), so one table
      holds the history of tasks, comments, projects, ...
    * `object_repr` is a text copy of the object, so the entry still makes
      sense after the object was deleted.
    * `changes` is `{"field": [old, new]}` for updates.
    * `related_task_id` ties the entry to a task (the task itself or one of its
      comments), which gives the history of a task with a single query.

    Entries are written by the signals in `signals.py` and are never edited.
    The organization is a plain reference without a database constraint, so
    the history outlives the deletion of the organization.
    """

    class Action(models.TextChoices):
        CREATED = "created", "Created"
        UPDATED = "updated", "Updated"
        DELETED = "deleted", "Deleted"

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    action = models.CharField(max_length=10, choices=Action.choices)
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE, related_name="+")
    object_id = models.PositiveBigIntegerField()
    content_object = GenericForeignKey("content_type", "object_id")
    object_repr = models.CharField(max_length=255, blank=True)
    changes = models.JSONField(default=dict, blank=True)
    related_task_id = models.PositiveBigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            # "what happened to this object"
            models.Index(fields=["content_type", "object_id"], name="audit_object_idx"),
            # the history of one task
            models.Index(
                fields=["organization", "related_task_id", "created_at"], name="audit_task_idx"
            ),
            # the audit log of an organization, newest first
            models.Index(fields=["organization", "created_at"], name="audit_org_created_idx"),
        ]

    def __str__(self):
        return f"{self.actor or 'system'} {self.action} {self.content_type.model} {self.object_repr}"

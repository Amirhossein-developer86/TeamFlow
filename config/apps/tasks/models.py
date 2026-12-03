import logging
import os
import uuid

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.core.validators import RegexValidator
from django.db import models, transaction
from django.db.models import F, Q
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

from apps.organizations.models import TenantModel
from apps.projects.search import task_vector


class Label(TenantModel):
    """A coloured tag of one project ("bug", "backend", ...)."""

    project = models.ForeignKey("projects.Project", on_delete=models.CASCADE, related_name="labels")
    name = models.CharField(max_length=50)
    color = models.CharField(
        max_length=7,
        default="#808080",
        validators=[RegexValidator(r"^#[0-9a-fA-F]{6}$", "Enter a color like #1a2b3c.")],
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["project", "name"], name="unique_label_name_per_project"),
        ]

    def __str__(self):
        return self.name


class Task(TenantModel):
    """
    A task of a project. The `column` is its status (Kanban). A task can have
    subtasks (`parent`), but only one level deep: a subtask has no subtasks.

    `position` is the order inside the group (column, parent): cards of a
    column for top-level tasks, or the subtasks of one parent inside a column.
    """

    class Priority(models.IntegerChoices):
        LOW = 1, "Low"
        MEDIUM = 2, "Medium"
        HIGH = 3, "High"
        URGENT = 4, "Urgent"

    project = models.ForeignKey("projects.Project", on_delete=models.CASCADE, related_name="tasks")
    # RESTRICT: a column that still has tasks cannot be deleted by itself, but it
    # disappears together with its project (the tasks are deleted in the same operation).
    column = models.ForeignKey("projects.Column", on_delete=models.RESTRICT, related_name="tasks")
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="subtasks"
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    priority = models.PositiveSmallIntegerField(choices=Priority.choices, default=Priority.MEDIUM)
    position = models.PositiveIntegerField(default=0)
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_tasks",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_tasks",
    )
    labels = models.ManyToManyField(Label, blank=True, related_name="tasks")
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(start_date__isnull=True)
                | Q(end_date__isnull=True)
                | Q(end_date__gte=F("start_date")),
                name="task_end_date_not_before_start",
            ),
        ]
        indexes = [
            # the board: tasks of a column in order (and the subtasks of a parent)
            models.Index(fields=["column", "parent", "position"], name="task_col_parent_pos_idx"),
            # "my tasks" inside a tenant
            models.Index(fields=["organization", "assignee"], name="task_org_assignee_idx"),
            # filters / sorting inside a project
            models.Index(fields=["project", "priority"], name="task_project_priority_idx"),
            models.Index(fields=["project", "end_date"], name="task_project_end_date_idx"),
            # full-text search (title weighs more than description), see apps/projects/search.py
            GinIndex(task_vector(), name="task_fts_gin_idx"),
        ]

    def __str__(self):
        return self.title

    def sync_completed_at(self):
        """`completed_at` follows the column: set when it enters a done column, cleared otherwise."""
        if self.column.is_done:
            if self.completed_at is None:
                self.completed_at = timezone.now()
        else:
            self.completed_at = None


# ---------------------------------------------------------------------------
# Attachments (section 9)
# ---------------------------------------------------------------------------

logger = logging.getLogger(__name__)


def attachment_upload_to(instance, filename):
    """
    `attachments/org_<id>/task_<id>/<random>.<ext>`: the folder tells the tenant, and the
    name is random, so it can never be guessed and two uploads never overwrite each other.
    The name the user chose is kept in `Attachment.original_name`, not in the path.
    """
    extension = os.path.splitext(filename)[1].lower()
    return f"attachments/org_{instance.organization_id}/task_{instance.task_id}/{uuid.uuid4().hex}{extension}"


def thumbnail_upload_to(instance, filename):
    return f"attachments/org_{instance.organization_id}/task_{instance.task_id}/thumbs/{uuid.uuid4().hex}.webp"


class Attachment(TenantModel):
    """
    A file or an image attached to a task.

    The upload request validates the file and stores it (`status=pending`); a Celery
    task (`apps.tasks.tasks.process_attachment`) then computes the checksum and, for
    images, the size and a thumbnail, and sets the `status` to `ready` (or `failed`).
    The bytes live in the default storage (local folder or S3 compatible, see settings).
    """

    class Kind(models.TextChoices):
        FILE = "file", "File"
        IMAGE = "image", "Image"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        READY = "ready", "Ready"
        FAILED = "failed", "Failed"

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="attachments")
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="uploaded_attachments",
    )
    file = models.FileField(upload_to=attachment_upload_to, max_length=255)
    thumbnail = models.FileField(upload_to=thumbnail_upload_to, max_length=255, blank=True)
    original_name = models.CharField(max_length=255)
    # Found by looking at the bytes of the file, never copied from the request.
    content_type = models.CharField(max_length=100)
    size = models.PositiveBigIntegerField()
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.FILE)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    checksum = models.CharField(max_length=64, blank=True)  # SHA-256, hex
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            # the attachments of a task
            models.Index(fields=["task", "created_at"], name="attachment_task_created_idx"),
            # the files that still wait for their background processing
            models.Index(fields=["status", "created_at"], name="attachment_status_created_idx"),
        ]

    def __str__(self):
        return self.original_name


@receiver(post_delete, sender=Attachment, dispatch_uid="attachment-delete-files")
def delete_attachment_files(sender, instance, **kwargs):
    """
    The row is gone (also when the task or the project was deleted): remove the bytes from
    the storage too, but only if the transaction that deleted the row is committed.
    """
    files = [field for field in (instance.file, instance.thumbnail) if field and field.name]

    def remove():
        for field in files:
            try:
                field.storage.delete(field.name)
            except Exception:  # a storage that is down must not break the request
                logger.exception("Could not delete the stored file %s", field.name)

    transaction.on_commit(remove)

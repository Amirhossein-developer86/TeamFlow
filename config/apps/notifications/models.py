from django.db import models

# Create your models here.


from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.organizations.models import Membership, TenantModel, TenantQuerySet

# Create your models here.


class NotificationQuerySet(TenantQuerySet):
    def for_member(self, user_id, organization_id):
        """
        The notifications `user_id` may read inside one organization (tenant).

        They are personal (only the recipient), and a notification about a task
        is hidden when the user cannot see that task any more (for example after
        being removed from its team): owners/admins of the organization see
        every task, everybody else only the tasks of the teams they belong to.
        """
        membership = Membership.objects.filter(
            user_id=user_id, organization_id=organization_id
        ).first()
        if membership is None:
            return self.none()
        queryset = self.filter(organization_id=organization_id, recipient_id=user_id)
        if membership.has_admin_rights:
            return queryset
        return queryset.filter(task__project__team__memberships__user_id=user_id)

    def unread(self):
        return self.filter(is_read=False)

    def mark_read(self):
        """Mark every unread notification of the queryset as read; returns how many."""
        return self.filter(is_read=False).update(is_read=True, read_at=timezone.now())


NotificationManager = models.Manager.from_queryset(NotificationQuerySet)


class Notification(TenantModel):
    """
    Something that happened in an organization that one user should know about.

    * `recipient` is the only person who sees it, `actor` is who caused it
      (empty = the system, or the account was deleted),
    * `message` is a text copy written when the event happened, so the list
      needs no extra queries,
    * `task` (and `comment` for mentions) say where to go when it is opened;
      both are deleted together with the notification when they disappear.

    Rows are created by the signals connected in `apps.py` and pushed to the
    browser by the Celery task `deliver_notifications` (see `tasks.py`).
    """

    class Type(models.TextChoices):
        TASK_ASSIGNED = "task_assigned", "Task assigned"
        COMMENT_MENTION = "comment_mention", "Mentioned in a comment"

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    type = models.CharField(max_length=20, choices=Type.choices)
    task = models.ForeignKey(
        "tasks.Task", on_delete=models.CASCADE, related_name="notifications"
    )
    comment = models.ForeignKey(
        "comments.Comment",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notifications",
    )
    message = models.CharField(max_length=255)
    is_read = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = NotificationManager()

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            # the list of a user inside a tenant, newest first
            models.Index(
                fields=["recipient", "organization", "created_at"],
                name="notif_user_org_created_idx",
            ),
            # the unread badge
            models.Index(
                fields=["recipient", "organization", "is_read"],
                name="notif_user_org_read_idx",
            ),
        ]

    def __str__(self):
        return self.message

    @staticmethod
    def group_name(organization_id, user_id):
        """The WebSocket group of one user inside one tenant (see `consumers.py`)."""
        return f"notifications.org{organization_id}.user{user_id}"

    @property
    def group(self):
        return self.group_name(self.organization_id, self.recipient_id)

    def mark_read(self):
        if not self.is_read:
            self.is_read = True
            self.read_at = timezone.now()
            self.save(update_fields=["is_read", "read_at"])

    def mark_unread(self):
        if self.is_read:
            self.is_read = False
            self.read_at = None
            self.save(update_fields=["is_read", "read_at"])

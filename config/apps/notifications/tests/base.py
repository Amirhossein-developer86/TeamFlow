from django.urls import reverse

from apps.audits.signals import set_actor
from apps.comments.models import Comment
from apps.notifications.models import Notification
from apps.organizations.tests.base import Role as OrgRole
from apps.tasks.tests.base import TaskAPITestCase, TeamRole  # noqa: F401  (re-exported)

Type = Notification.Type


class NotificationAPITestCase(TaskAPITestCase):
    """The tasks company plus a task "Fix login" and helpers for notifications."""

    def setUp(self):
        super().setUp()
        set_actor(None)  # every test starts as "system"
        self.addCleanup(set_actor, None)
        self.task = self.make_task("Fix login")

    def make_notification(self, recipient=None, task=None, **extra):
        task = task or self.task
        extra.setdefault("type", Type.TASK_ASSIGNED)
        extra.setdefault("message", "Somebody assigned you a task")
        return Notification.objects.create(
            organization=task.organization,
            recipient=recipient or self.t_member,
            task=task,
            **extra,
        )

    def make_comment(self, body="Looks good", task=None, author=None):
        task = task or self.task
        return Comment.objects.create(
            organization=task.organization, task=task, author=author or self.t_member, body=body
        )

    def post_comment(self, user, body, task=None):
        """Comment through the API (this is what mentions notify)."""
        self.act_as(user)
        response = self.call("post", self.comments_url((task or self.task).pk), self.org, {"body": body})
        self.assertEqual(response.status_code, 201, response.data)
        return response

    def make_other_company(self):
        """A second organization with its own team, project, task and notification."""
        self.org_b = self.make_org("Beta")
        self.b_owner = self.make_user("owner@beta.com")
        self.add_member(self.org_b, self.b_owner, OrgRole.OWNER)
        self.team_b = self.make_team(self.org_b, "Backend", owner=self.b_owner)
        self.project_b = self.make_project(self.team_b, "Beta site")
        self.task_b = self.make_task("Beta task", project=self.project_b)
        self.notification_b = self.make_notification(
            recipient=self.b_owner, task=self.task_b, message="Beta secret"
        )

    def get(self, user, url, organization=None):
        self.act_as(user)
        return self.call("get", url, organization or self.org)

    def mine(self, user, organization=None):
        """The notifications of `user` as stored, oldest first."""
        queryset = Notification.objects.filter(recipient=user)
        if organization is not None:
            queryset = queryset.filter(organization=organization)
        return queryset.order_by("id")

    # URL helpers
    @staticmethod
    def comments_url(task_id):
        return reverse("comments:comment-list", args=[task_id])

    @staticmethod
    def comment_url(comment_id):
        return reverse("comments:comment-detail", args=[comment_id])

    @staticmethod
    def notifications_url():
        return reverse("notifications:notification-list")

    @staticmethod
    def notification_url(notification_id):
        return reverse("notifications:notification-detail", args=[notification_id])

    @staticmethod
    def unread_count_url():
        return reverse("notifications:notification-unread-count")

    @staticmethod
    def read_all_url():
        return reverse("notifications:notification-read-all")

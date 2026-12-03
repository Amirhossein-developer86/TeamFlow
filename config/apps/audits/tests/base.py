from django.urls import reverse

from apps.audits.models import AuditLog
from apps.audits.signals import set_actor
from apps.comments.models import Comment
from apps.organizations.tests.base import Role as OrgRole
from apps.tasks.tests.base import TaskAPITestCase, TeamRole  # noqa: F401  (re-exported)


class AuditAPITestCase(TaskAPITestCase):
    """The tasks company plus helpers to read the audit log."""

    def setUp(self):
        super().setUp()
        set_actor(None)  # every test starts as "system"
        self.addCleanup(set_actor, None)

    def logs(self, **filters):
        return AuditLog.objects.filter(**filters).order_by("id")

    def task_logs(self, task):
        """(action, model, changes) of the history of a task, oldest first."""
        return [
            (log.action, log.content_type.model, log.changes)
            for log in self.logs(related_task_id=task.pk).select_related("content_type")
        ]

    def make_comment(self, task, body="Looks good", author=None):
        return Comment.objects.create(
            organization=task.organization, task=task, author=author or self.t_member, body=body
        )

    def make_other_company(self):
        self.org_b = self.make_org("Beta")
        self.b_owner = self.make_user("owner@beta.com")
        self.add_member(self.org_b, self.b_owner, OrgRole.OWNER)
        self.team_b = self.make_team(self.org_b, "Backend", owner=self.b_owner)
        self.project_b = self.make_project(self.team_b, "Beta site")
        self.task_b = self.make_task("Beta task", project=self.project_b)

    # URL helpers
    @staticmethod
    def activity_url(task_id):
        return reverse("audits:task-activity", args=[task_id])

    @staticmethod
    def audit_logs_url():
        return reverse("audits:audit-log-list")

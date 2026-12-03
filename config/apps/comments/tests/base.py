from django.urls import reverse

from apps.comments.models import Comment
from apps.organizations.tests.base import Role as OrgRole
from apps.tasks.tests.base import TaskAPITestCase, TeamRole  # noqa: F401  (re-exported)


class CommentAPITestCase(TaskAPITestCase):
    """The tasks company plus a task "Fix login" and helpers for comments."""

    def setUp(self):
        super().setUp()
        self.task = self.make_task("Fix login")

    def make_comment(self, body="Looks good", task=None, author=None):
        task = task or self.task
        return Comment.objects.create(
            organization=task.organization,
            task=task,
            author=author or self.t_member,
            body=body,
        )

    def make_other_company(self):
        """A second organization with its own team, project, task and comment."""
        self.org_b = self.make_org("Beta")
        self.b_owner = self.make_user("owner@beta.com")
        self.add_member(self.org_b, self.b_owner, OrgRole.OWNER)
        self.team_b = self.make_team(self.org_b, "Backend", owner=self.b_owner)
        self.project_b = self.make_project(self.team_b, "Beta site")
        self.task_b = self.make_task("Beta task", project=self.project_b)
        self.comment_b = self.make_comment("Beta secret", task=self.task_b, author=self.b_owner)

    def post_comment(self, user, body, task=None):
        task = task or self.task
        self.act_as(user)
        return self.call("post", self.comments_url(task.pk), self.org, {"body": body})

    # URL helpers
    @staticmethod
    def comments_url(task_id):
        return reverse("comments:comment-list", args=[task_id])

    @staticmethod
    def comment_url(comment_id):
        return reverse("comments:comment-detail", args=[comment_id])

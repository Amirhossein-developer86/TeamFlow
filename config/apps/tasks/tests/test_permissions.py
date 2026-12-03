from .base import TaskAPITestCase


class TaskPermissionMatrixTests(TaskAPITestCase):
    """Who may do what with tasks (the policy table, seen from the API)."""

    def setUp(self):
        super().setUp()
        self.task = self.make_task("T", created_by=self.t_admin)
        self.label = self.make_label("bug")

    def status(self, user, method, url, data=None):
        self.act_as(user)
        return self.call(method, url, self.org, data).status_code

    def test_read_matrix(self):
        urls = (
            self.tasks_url(), self.task_url(self.task.pk), self.subtasks_url(self.task.pk),
            self.labels_url(), self.label_url(self.label.pk), self.board_url(self.project.pk),
        )
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.org_owner, self.org_admin):
            for url in urls:
                self.assertEqual(self.status(user, "get", url), 200, (user.email, url))

    def test_write_matrix(self):
        expectations = {
            # user: (may create, may edit, may move)
            self.t_owner: True, self.t_admin: True, self.t_member: True,
            self.org_owner: True, self.org_admin: True, self.t_viewer: False,
        }
        for user, allowed in expectations.items():
            code = lambda ok: 201 if ok else 403  # noqa: E731
            self.assertEqual(
                self.status(user, "post", self.tasks_url(), {"project": self.project.pk, "title": "n"}),
                code(allowed), user.email,
            )
            self.assertEqual(
                self.status(user, "patch", self.task_url(self.task.pk), {"priority": 3}),
                200 if allowed else 403, user.email,
            )
            self.assertEqual(
                self.status(user, "post", self.move_url(self.task.pk), {"column": self.doing.pk}),
                200 if allowed else 403, user.email,
            )
            self.assertEqual(
                self.status(user, "post", self.labels_url(), {"project": self.project.pk, "name": f"l{user.pk}"}),
                code(allowed), user.email,
            )

    def test_only_managers_manage_columns_and_projects(self):
        for user, allowed in ((self.t_owner, True), (self.t_admin, True), (self.org_admin, True), (self.t_member, False), (self.t_viewer, False)):
            self.assertEqual(
                self.status(user, "post", self.columns_url(self.project.pk), {"name": f"c{user.pk}"}),
                201 if allowed else 403, user.email,
            )
            self.assertEqual(
                self.status(user, "patch", self.project_url(self.project.pk), {"description": "x"}),
                200 if allowed else 403, user.email,
            )

    def test_every_non_member_of_the_team_gets_404_on_objects_and_403_without_tenant(self):
        for user in (self.plain,):
            for url in (self.task_url(self.task.pk), self.label_url(self.label.pk), self.board_url(self.project.pk), self.project_url(self.project.pk)):
                self.assertEqual(self.status(user, "get", url), 404, url)
        self.assertEqual(self.status(self.outsider, "get", self.tasks_url()), 403)
        self.assertEqual(self.status(self.outsider, "get", self.board_url(self.project.pk)), 403)

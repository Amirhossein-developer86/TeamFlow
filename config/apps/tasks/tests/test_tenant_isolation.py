from apps.organizations.tests.base import Role as OrgRole
from apps.tasks.models import Label, Task

from .base import TaskAPITestCase


class TaskTenantIsolationTests(TaskAPITestCase):
    """Company B must never see or touch the tasks and labels of company A."""

    def setUp(self):
        super().setUp()
        self.task = self.make_task("Secret plan", created_by=self.t_member)
        self.label = self.make_label("secret")

        self.org_b = self.make_org("Beta")
        self.b_owner = self.make_user("owner@beta.com")
        self.add_member(self.org_b, self.b_owner, OrgRole.OWNER)
        self.team_b = self.make_team(self.org_b, "Backend", owner=self.b_owner)
        self.project_b = self.make_project(self.team_b, "Beta site")
        self.task_b = self.make_task("Beta task", project=self.project_b)
        self.label_b = self.make_label("beta-label", project=self.project_b)

    def test_list_only_returns_the_tasks_of_the_tenant_in_the_header(self):
        self.act_as(self.b_owner)
        response = self.call("get", self.tasks_url(), self.org_b)
        self.assertEqual([t["title"] for t in response.data], ["Beta task"])
        self.assertEqual([l["name"] for l in self.call("get", self.labels_url(), self.org_b).data], ["beta-label"])

    def test_the_header_of_a_foreign_tenant_is_refused(self):
        self.act_as(self.b_owner)
        self.assertEqual(self.call("get", self.tasks_url(), self.org).status_code, 403)
        self.assertEqual(self.call("post", self.tasks_url(), self.org, {"project": self.project.pk, "title": "x"}).status_code, 403)

    def test_a_task_of_another_tenant_is_404_even_with_my_own_header(self):
        self.act_as(self.b_owner)
        for method, data in (("get", None), ("patch", {"title": "X"}), ("delete", None)):
            self.assertEqual(self.call(method, self.task_url(self.task.pk), self.org_b, data).status_code, 404, method)
        self.assertEqual(self.call("post", self.move_url(self.task.pk), self.org_b, {"column": self.done.pk}).status_code, 404)
        self.assertEqual(self.call("get", self.subtasks_url(self.task.pk), self.org_b).status_code, 404)
        self.assertEqual(self.call("post", self.subtasks_url(self.task.pk), self.org_b, {"title": "x"}).status_code, 404)
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Secret plan")

    def test_a_label_of_another_tenant_is_404(self):
        self.act_as(self.b_owner)
        for method, data in (("get", None), ("patch", {"name": "X"}), ("delete", None)):
            self.assertEqual(self.call(method, self.label_url(self.label.pk), self.org_b, data).status_code, 404, method)
        self.assertTrue(Label.objects.filter(pk=self.label.pk).exists())

    def test_cannot_create_a_task_in_a_project_of_another_tenant(self):
        self.act_as(self.b_owner)
        response = self.call("post", self.tasks_url(), self.org_b, {"project": self.project.pk, "title": "Sneaky"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Task.objects.filter(title="Sneaky").exists())

    def test_cannot_create_a_label_in_a_project_of_another_tenant(self):
        self.act_as(self.b_owner)
        response = self.call("post", self.labels_url(), self.org_b, {"project": self.project.pk, "name": "Sneaky"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Label.objects.filter(name="Sneaky").exists())

    def test_cannot_use_a_column_label_or_user_of_another_tenant(self):
        self.act_as(self.b_owner)
        base = {"project": self.project_b.pk, "title": "Mix"}
        foreign_column = self.call("post", self.tasks_url(), self.org_b, {**base, "column": self.todo.pk})
        self.assertEqual(foreign_column.status_code, 400)
        self.assertIn("column", foreign_column.data)
        foreign_label = self.call("post", self.tasks_url(), self.org_b, {**base, "labels": [self.label.pk]})
        self.assertEqual(foreign_label.status_code, 400)
        self.assertIn("labels", foreign_label.data)
        foreign_user = self.call("post", self.tasks_url(), self.org_b, {**base, "assignee": self.t_member.pk})
        self.assertEqual(foreign_user.status_code, 400)
        self.assertIn("assignee", foreign_user.data)
        self.assertFalse(Task.objects.filter(title="Mix").exists())

    def test_cannot_move_a_task_into_a_column_of_another_tenant(self):
        self.act_as(self.b_owner)
        response = self.call("post", self.move_url(self.task_b.pk), self.org_b, {"column": self.todo.pk})
        self.assertEqual(response.status_code, 400)
        self.task_b.refresh_from_db()
        self.assertEqual(self.task_b.project, self.project_b)

    def test_filters_cannot_reach_into_another_tenant(self):
        self.act_as(self.b_owner)
        for query in (f"?project={self.project.pk}", f"?column={self.todo.pk}", f"?label={self.label.pk}", f"?assignee={self.t_member.pk}"):
            response = self.call("get", self.tasks_url() + query, self.org_b)
            self.assertEqual(response.status_code, 200, query)
            self.assertEqual(response.data, [], query)

    def test_a_user_in_two_tenants_only_sees_the_tenant_of_the_header(self):
        both = self.make_user("both@example.com")
        self.add_member(self.org, both, OrgRole.ADMIN)
        self.add_member(self.org_b, both, OrgRole.ADMIN)
        self.act_as(both)
        self.assertEqual([t["title"] for t in self.call("get", self.tasks_url(), self.org).data], ["Secret plan"])
        self.assertEqual([t["title"] for t in self.call("get", self.tasks_url(), self.org_b).data], ["Beta task"])
        self.assertEqual(self.call("get", self.task_url(self.task.pk), self.org_b).status_code, 404)
        self.assertEqual(self.call("get", self.task_url(self.task_b.pk), self.org).status_code, 404)

    def test_removing_a_user_from_the_team_hides_the_tasks_again(self):
        self.act_as(self.t_member)
        self.assertEqual(self.call("get", self.task_url(self.task.pk), self.org).status_code, 200)
        self.m_member.delete()
        self.assertEqual(self.call("get", self.task_url(self.task.pk), self.org).status_code, 404)
        self.assertEqual(self.call("get", self.tasks_url(), self.org).data, [])

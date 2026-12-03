from apps.tasks.models import Task

from .base import TaskAPITestCase


class SubtaskTests(TaskAPITestCase):
    def setUp(self):
        super().setUp()
        self.parent = self.make_task("Parent")
        self.url = self.subtasks_url(self.parent.pk)

    def test_requires_authentication(self):
        self.act_as(None)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 401)

    def test_writer_creates_a_subtask(self):
        self.act_as(self.t_member)
        response = self.call("post", self.url, self.org, {"title": "Step 1", "priority": 1})
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["parent"], self.parent.pk)
        self.assertEqual(response.data["project"], self.project.pk)
        self.assertEqual(response.data["column"], self.todo.pk)
        sub = Task.objects.get(pk=response.data["id"])
        self.assertEqual(sub.parent, self.parent)
        self.assertEqual(sub.organization, self.org)
        self.assertEqual(sub.created_by, self.t_member)

    def test_subtask_can_be_created_in_another_column_of_the_project(self):
        self.act_as(self.t_member)
        response = self.call("post", self.url, self.org, {"title": "Step", "column": self.done.pk})
        self.assertEqual(response.data["column"], self.done.pk)
        self.assertIsNotNone(response.data["completed_at"])

    def test_project_in_the_body_is_ignored(self):
        other = self.make_project(name="Mobile")
        self.act_as(self.t_member)
        response = self.call("post", self.url, self.org, {"title": "Step", "project": other.pk})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["project"], self.project.pk)

    def test_subtasks_are_ordered_and_numbered_inside_the_parent(self):
        self.act_as(self.t_member)
        for title in ("one", "two", "three"):
            self.call("post", self.url, self.org, {"title": title})
        response = self.call("get", self.url, self.org)
        self.assertEqual([s["title"] for s in response.data], ["one", "two", "three"])
        self.assertEqual([s["position"] for s in response.data], [0, 1, 2])

    def test_a_subtask_cannot_have_subtasks(self):
        sub = self.make_task("Child", parent=self.parent)
        self.act_as(self.t_member)
        response = self.call("post", self.subtasks_url(sub.pk), self.org, {"title": "Grandchild"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("parent", response.data)
        self.assertFalse(Task.objects.filter(title="Grandchild").exists())

    def test_viewer_can_list_but_not_create(self):
        self.make_task("Child", parent=self.parent)
        self.act_as(self.t_viewer)
        self.assertEqual(len(self.call("get", self.url, self.org).data), 1)
        self.assertEqual(self.call("post", self.url, self.org, {"title": "Nope"}).status_code, 403)

    def test_user_outside_the_team_gets_404(self):
        self.act_as(self.plain)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 404)
        self.assertEqual(self.call("post", self.url, self.org, {"title": "X"}).status_code, 404)

    def test_only_the_subtasks_of_this_parent_are_listed(self):
        other_parent = self.make_task("Other")
        self.make_task("mine", parent=self.parent)
        self.make_task("not mine", parent=other_parent)
        self.act_as(self.t_member)
        self.assertEqual([s["title"] for s in self.call("get", self.url, self.org).data], ["mine"])

    def test_subtasks_do_not_appear_as_top_level_tasks(self):
        self.make_task("Child", parent=self.parent)
        self.act_as(self.t_member)
        response = self.call("get", self.tasks_url() + "?parent=none", self.org)
        self.assertEqual([t["title"] for t in response.data], ["Parent"])
        self.assertEqual(response.data[0]["subtasks_count"], 1)

    def test_assignee_rules_apply_to_subtasks(self):
        self.act_as(self.t_member)
        self.assertEqual(self.call("post", self.url, self.org, {"title": "S", "assignee": self.t_viewer.pk}).status_code, 400)
        self.assertEqual(self.call("post", self.url, self.org, {"title": "S", "assignee": self.t_admin.pk}).status_code, 201)

    def test_subtask_is_edited_through_the_task_endpoint(self):
        sub = self.make_task("Child", parent=self.parent)
        self.act_as(self.t_member)
        response = self.call("patch", self.task_url(sub.pk), self.org, {"title": "Renamed", "column": self.doing.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["parent"], self.parent.pk)
        self.assertEqual(response.data["column"], self.doing.pk)

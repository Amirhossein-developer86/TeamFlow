from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.tasks.models import Label, Task

from .base import ProjectAPITestCase


class BoardTests(ProjectAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.make_project(name="Website")
        self.todo = self.col(self.project, "To Do")
        self.doing = self.col(self.project, "In Progress")
        self.label = Label.objects.create(organization=self.org, project=self.project, name="bug", color="#ff0000")

    def task(self, title, column=None, position=0, **extra):
        return Task.objects.create(
            organization=self.org, project=self.project, column=column or self.todo,
            title=title, position=position, **extra,
        )

    def get(self, user):
        self.act_as(user)
        return self.call("get", self.board_url(self.project.pk), self.org)

    def test_requires_authentication(self):
        self.assertEqual(self.get(None).status_code, 401)

    def test_every_team_role_sees_the_board(self):
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.org_admin):
            self.assertEqual(self.get(user).status_code, 200, user.email)

    def test_user_outside_the_team_gets_404(self):
        self.assertEqual(self.get(self.plain).status_code, 404)

    def test_board_shape_and_order(self):
        self.task("Second", position=1)
        first = self.task("First", position=0, assignee=self.t_member)
        first.labels.add(self.label)
        self.task("Doing", column=self.doing)
        sub = self.task("A subtask", parent=first)

        data = self.get(self.t_viewer).data
        self.assertEqual(data["project"]["name"], "Website")
        self.assertEqual([c["name"] for c in data["columns"]], ["To Do", "In Progress", "Done"])
        todo = data["columns"][0]
        self.assertEqual([t["title"] for t in todo["tasks"]], ["First", "Second"])  # subtasks are not cards
        card = todo["tasks"][0]
        self.assertEqual(card["assignee_detail"]["email"], self.t_member.email)
        self.assertEqual(card["labels_detail"], [{"id": self.label.pk, "name": "bug", "color": "#ff0000"}])
        self.assertEqual(card["subtasks_count"], 1)
        self.assertEqual(todo["tasks"][1]["subtasks_count"], 0)
        self.assertEqual(todo["tasks_count"], 3)  # counts subtasks too
        self.assertEqual(data["columns"][1]["tasks"][0]["title"], "Doing")
        self.assertEqual(data["columns"][2]["tasks"], [])
        self.assertNotIn(sub.pk, [t["id"] for t in todo["tasks"]])

    def test_number_of_queries_does_not_depend_on_the_number_of_tasks(self):
        self.act_as(self.t_member)
        self.task("One").labels.add(self.label)
        with CaptureQueriesContext(connection) as small:
            self.call("get", self.board_url(self.project.pk), self.org)
        for i in range(15):
            task = self.task(f"T{i}", column=self.doing if i % 2 else self.todo, position=i + 1, assignee=self.t_member)
            task.labels.add(self.label)
            self.task(f"S{i}", parent=task)
        with CaptureQueriesContext(connection) as big:
            self.call("get", self.board_url(self.project.pk), self.org)
        self.assertEqual(len(small), len(big))

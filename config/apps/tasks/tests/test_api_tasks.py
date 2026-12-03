from apps.tasks.models import Task

from .base import TaskAPITestCase


class TaskCreateTests(TaskAPITestCase):
    def post(self, data, user=None):
        self.act_as(user)
        return self.call("post", self.tasks_url(), self.org, data)

    def test_requires_authentication(self):
        self.assertEqual(self.post({"project": self.project.pk, "title": "T"}, None).status_code, 401)

    def test_requires_the_tenant_header(self):
        self.act_as(self.t_member)
        response = self.client.post(self.tasks_url(), {"project": self.project.pk, "title": "T"}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_member_creates_a_task_in_the_first_column(self):
        response = self.post({"project": self.project.pk, "title": "Write docs"}, self.t_member)
        self.assertEqual(response.status_code, 201, response.data)
        data = response.data
        self.assertEqual(data["title"], "Write docs")
        self.assertEqual(data["column"], self.todo.pk)
        self.assertEqual(data["priority"], Task.Priority.MEDIUM)
        self.assertEqual(data["position"], 0)
        self.assertEqual(data["created_by"], self.t_member.pk)
        self.assertIsNone(data["completed_at"])
        self.assertEqual(data["subtasks"], [])
        task = Task.objects.get(pk=data["id"])
        self.assertEqual(task.organization, self.org)
        self.assertIsNone(task.parent)

    def test_every_writer_can_create_viewer_cannot(self):
        for user in (self.t_owner, self.t_admin, self.t_member, self.org_admin):
            self.assertEqual(self.post({"project": self.project.pk, "title": "T"}, user).status_code, 201, user.email)
        self.assertEqual(self.post({"project": self.project.pk, "title": "Nope"}, self.t_viewer).status_code, 403)
        self.assertFalse(Task.objects.filter(title="Nope").exists())

    def test_user_who_cannot_see_the_project_gets_a_400_like_a_missing_project(self):
        for user in (self.plain,):
            response = self.post({"project": self.project.pk, "title": "T"}, user)
            self.assertEqual(response.status_code, 400, user.email)
            self.assertIn("project", response.data)

    def test_outsider_is_denied(self):
        self.assertEqual(self.post({"project": self.project.pk, "title": "T"}, self.outsider).status_code, 403)

    def test_project_and_title_are_required(self):
        self.assertEqual(self.post({"title": "T"}, self.t_member).status_code, 400)
        self.assertEqual(self.post({"project": self.project.pk}, self.t_member).status_code, 400)
        self.assertEqual(self.post({"project": self.project.pk, "title": "  "}, self.t_member).status_code, 400)

    def test_new_tasks_go_to_the_end_of_their_column(self):
        for title in ("a", "b", "c"):
            self.post({"project": self.project.pk, "title": title}, self.t_member)
        self.assertEqual(self.titles(self.todo), ["a", "b", "c"])
        self.assertEqual(list(Task.objects.values_list("position", flat=True)), [0, 1, 2])

    def test_choose_the_column_and_everything_else(self):
        label = self.make_label("bug")
        response = self.post(
            {
                "project": self.project.pk,
                "title": "Fix login",
                "description": "500 on empty password",
                "column": self.doing.pk,
                "priority": 4,
                "assignee": self.t_admin.pk,
                "labels": [label.pk],
                "start_date": "2026-06-01",
                "end_date": "2026-06-10",
            },
            self.t_member,
        )
        self.assertEqual(response.status_code, 201, response.data)
        data = response.data
        self.assertEqual(data["column"], self.doing.pk)
        self.assertEqual(data["priority"], 4)
        self.assertEqual(data["assignee"], self.t_admin.pk)
        self.assertEqual(data["assignee_detail"]["email"], self.t_admin.email)
        self.assertEqual(data["labels"], [label.pk])
        self.assertEqual(data["labels_detail"][0]["name"], "bug")
        self.assertEqual((data["start_date"], data["end_date"]), ("2026-06-01", "2026-06-10"))

    def test_creating_in_a_done_column_completes_the_task(self):
        response = self.post({"project": self.project.pk, "title": "Done already", "column": self.done.pk}, self.t_member)
        self.assertIsNotNone(response.data["completed_at"])

    def test_column_of_another_project_is_rejected(self):
        other = self.make_project(name="Mobile")
        response = self.post(
            {"project": self.project.pk, "title": "T", "column": self.col(other, "To Do").pk}, self.t_member
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("column", response.data)

    def test_project_without_columns(self):
        self.project.columns.all().delete()
        response = self.post({"project": self.project.pk, "title": "T"}, self.t_member)
        self.assertEqual(response.status_code, 400)
        self.assertIn("column", response.data)

    def test_priority_must_be_valid(self):
        for value in (0, 5, "high", None):
            self.assertEqual(
                self.post({"project": self.project.pk, "title": "T", "priority": value}, self.t_member).status_code,
                400,
                value,
            )

    def test_dates_are_validated(self):
        response = self.post(
            {"project": self.project.pk, "title": "T", "start_date": "2026-06-10", "end_date": "2026-06-01"},
            self.t_member,
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("end_date", response.data)
        self.assertEqual(self.post({"project": self.project.pk, "title": "T", "end_date": "nope"}, self.t_member).status_code, 400)

    def test_assignee_must_be_a_working_member_of_the_team(self):
        for user in (self.plain, self.t_viewer, self.org_admin):  # not in the team / viewer / not in the team
            response = self.post({"project": self.project.pk, "title": "T", "assignee": user.pk}, self.t_member)
            self.assertEqual(response.status_code, 400, user.email)
            self.assertIn("assignee", response.data)

    def test_assignee_of_another_organization_is_like_a_missing_user(self):
        response = self.post({"project": self.project.pk, "title": "T", "assignee": self.outsider.pk}, self.t_member)
        self.assertEqual(response.status_code, 400)
        self.assertIn("assignee", response.data)

    def test_label_of_another_project_is_rejected(self):
        other = self.make_project(name="Mobile")
        label = self.make_label("x", project=other)
        response = self.post({"project": self.project.pk, "title": "T", "labels": [label.pk]}, self.t_member)
        self.assertEqual(response.status_code, 400)
        self.assertIn("labels", response.data)

    def test_server_owned_fields_cannot_be_set(self):
        parent = self.make_task("parent")
        response = self.post(
            {
                "project": self.project.pk,
                "title": "T",
                "organization": 99,
                "created_by": self.t_owner.pk,
                "position": 50,
                "completed_at": "2020-01-01T00:00:00Z",
                "parent": parent.pk,
            },
            self.t_member,
        )
        self.assertEqual(response.status_code, 201)
        task = Task.objects.get(pk=response.data["id"])
        self.assertEqual(task.organization, self.org)
        self.assertEqual(task.created_by, self.t_member)
        self.assertEqual(task.position, 1)  # after "parent"
        self.assertIsNone(task.completed_at)
        self.assertIsNone(task.parent)  # subtasks only through /subtasks/


class TaskRetrieveUpdateTests(TaskAPITestCase):
    def setUp(self):
        super().setUp()
        self.task = self.make_task("Original", created_by=self.t_member)
        self.url = self.task_url(self.task.pk)

    def test_requires_authentication(self):
        self.act_as(None)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 401)

    def test_every_team_role_can_read_with_subtasks(self):
        self.make_task("Child", parent=self.task, position=0)
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.org_admin):
            self.act_as(user)
            response = self.call("get", self.url, self.org)
            self.assertEqual(response.status_code, 200, user.email)
            self.assertEqual(response.data["title"], "Original")
            self.assertEqual(response.data["subtasks_count"], 1)
            self.assertEqual([s["title"] for s in response.data["subtasks"]], ["Child"])

    def test_user_outside_the_team_gets_404(self):
        self.act_as(self.plain)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 404)
        self.assertEqual(self.call("patch", self.url, self.org, {"title": "X"}).status_code, 404)

    def test_unknown_and_huge_ids_are_404(self):
        self.act_as(self.t_owner)
        self.assertEqual(self.call("get", self.task_url(999999), self.org).status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/tasks/{'9' * 25}/", HTTP_X_ORGANIZATION=str(self.org.pk)).status_code, 404)

    def test_writers_can_edit(self):
        for user in (self.t_owner, self.t_admin, self.t_member, self.org_owner):
            self.act_as(user)
            response = self.call("patch", self.url, self.org, {"description": f"by {user.pk}", "priority": 3})
            self.assertEqual(response.status_code, 200, user.email)
            self.assertEqual(response.data["description"], f"by {user.pk}")
        self.assertEqual(Task.objects.get(pk=self.task.pk).priority, 3)

    def test_viewer_cannot_edit(self):
        self.act_as(self.t_viewer)
        self.assertEqual(self.call("patch", self.url, self.org, {"title": "Hacked"}).status_code, 403)
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Original")

    def test_title_cannot_be_blanked(self):
        self.act_as(self.t_member)
        self.assertEqual(self.call("patch", self.url, self.org, {"title": " "}).status_code, 400)

    def test_assign_and_unassign(self):
        self.act_as(self.t_member)
        response = self.call("patch", self.url, self.org, {"assignee": self.t_admin.pk})
        self.assertEqual(response.data["assignee_detail"]["email"], self.t_admin.email)
        response = self.call("patch", self.url, self.org, {"assignee": None})
        self.assertIsNone(response.data["assignee"])
        self.assertIsNone(response.data["assignee_detail"])

    def test_assignee_rules_apply_on_update_too(self):
        self.act_as(self.t_member)
        self.assertEqual(self.call("patch", self.url, self.org, {"assignee": self.t_viewer.pk}).status_code, 400)

    def test_replace_labels(self):
        a, b = self.make_label("a"), self.make_label("b")
        self.act_as(self.t_member)
        response = self.call("patch", self.url, self.org, {"labels": [a.pk, b.pk]})
        self.assertEqual(sorted(response.data["labels"]), sorted([a.pk, b.pk]))
        response = self.call("patch", self.url, self.org, {"labels": [b.pk]})
        self.assertEqual(response.data["labels"], [b.pk])
        self.assertEqual([l["name"] for l in response.data["labels_detail"]], ["b"])
        response = self.call("patch", self.url, self.org, {"labels": []})
        self.assertEqual(response.data["labels"], [])

    def test_changing_the_column_with_patch_moves_to_the_end(self):
        self.make_task("Already there", column=self.doing, position=0)
        self.act_as(self.t_member)
        response = self.call("patch", self.url, self.org, {"column": self.doing.pk})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["column"], self.doing.pk)
        self.assertEqual(response.data["position"], 1)
        self.assertEqual(self.titles(self.doing), ["Already there", "Original"])

    def test_moving_to_a_done_column_with_patch_completes_it(self):
        self.act_as(self.t_member)
        response = self.call("patch", self.url, self.org, {"column": self.done.pk})
        self.assertIsNotNone(response.data["completed_at"])
        response = self.call("patch", self.url, self.org, {"column": self.todo.pk})
        self.assertIsNone(response.data["completed_at"])

    def test_column_of_another_project_is_rejected(self):
        other = self.make_project(name="Mobile")
        self.act_as(self.t_member)
        response = self.call("patch", self.url, self.org, {"column": self.col(other, "To Do").pk})
        self.assertEqual(response.status_code, 400)

    def test_task_cannot_change_project(self):
        other = self.make_project(name="Mobile")
        self.act_as(self.t_member)
        self.assertEqual(self.call("patch", self.url, self.org, {"project": other.pk}).status_code, 400)
        self.assertEqual(self.call("patch", self.url, self.org, {"project": self.project.pk}).status_code, 200)

    def test_server_owned_fields_are_ignored_on_update(self):
        self.act_as(self.t_member)
        self.call("patch", self.url, self.org, {"position": 9, "completed_at": "2020-01-01T00:00:00Z", "created_by": self.t_owner.pk, "parent": self.task.pk})
        self.task.refresh_from_db()
        self.assertEqual(self.task.position, 0)
        self.assertIsNone(self.task.completed_at)
        self.assertEqual(self.task.created_by, self.t_member)
        self.assertIsNone(self.task.parent)

    def test_dates_are_validated_against_the_stored_ones(self):
        self.act_as(self.t_member)
        self.assertEqual(self.call("patch", self.url, self.org, {"start_date": "2026-05-01"}).status_code, 200)
        self.assertEqual(self.call("patch", self.url, self.org, {"end_date": "2026-04-01"}).status_code, 400)

    def test_put_is_not_allowed(self):
        self.act_as(self.t_owner)
        self.assertEqual(self.call("put", self.url, self.org, {"title": "X"}).status_code, 405)


class TaskDeleteTests(TaskAPITestCase):
    def test_owner_admin_and_organization_admin_delete_any_task(self):
        for user in (self.t_owner, self.t_admin, self.org_admin):
            task = self.make_task("T", created_by=self.t_member)
            self.act_as(user)
            self.assertEqual(self.call("delete", self.task_url(task.pk), self.org).status_code, 204, user.email)
            self.assertFalse(Task.objects.filter(pk=task.pk).exists())

    def test_a_member_deletes_only_his_own_tasks(self):
        mine = self.make_task("mine", created_by=self.t_member)
        theirs = self.make_task("theirs", created_by=self.t_admin)
        self.act_as(self.t_member)
        self.assertEqual(self.call("delete", self.task_url(theirs.pk), self.org).status_code, 403)
        self.assertTrue(Task.objects.filter(pk=theirs.pk).exists())
        self.assertEqual(self.call("delete", self.task_url(mine.pk), self.org).status_code, 204)

    def test_viewer_cannot_delete_even_his_own_task(self):
        task = self.make_task("T", created_by=self.t_viewer)
        self.act_as(self.t_viewer)
        self.assertEqual(self.call("delete", self.task_url(task.pk), self.org).status_code, 403)

    def test_user_outside_the_team_gets_404(self):
        task = self.make_task("T", created_by=self.plain)
        self.act_as(self.plain)
        self.assertEqual(self.call("delete", self.task_url(task.pk), self.org).status_code, 404)

    def test_deleting_a_task_deletes_its_subtasks(self):
        parent = self.make_task("parent")
        self.make_task("child", parent=parent)
        self.act_as(self.t_owner)
        self.assertEqual(self.call("delete", self.task_url(parent.pk), self.org).status_code, 204)
        self.assertFalse(Task.objects.exists())

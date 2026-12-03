from apps.projects.models import Column
from apps.tasks.models import Task

from .base import ProjectAPITestCase


class ColumnTests(ProjectAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.make_project(name="Website")
        self.url = self.columns_url(self.project.pk)

    def names(self):
        return list(Column.objects.filter(project=self.project).values_list("name", flat=True))

    def test_every_team_role_can_list_in_order(self):
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.org_admin):
            self.act_as(user)
            response = self.call("get", self.url, self.org)
            self.assertEqual(response.status_code, 200, user.email)
            self.assertEqual([c["name"] for c in response.data], ["To Do", "In Progress", "Done"])
            self.assertEqual([c["position"] for c in response.data], [0, 1, 2])

    def test_user_who_cannot_see_the_project_gets_404(self):
        self.act_as(self.plain)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 404)
        self.assertEqual(self.call("post", self.url, self.org, {"name": "X"}).status_code, 404)

    def test_requires_authentication(self):
        self.act_as(None)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 401)

    def test_owner_and_admin_create_a_column_at_the_end(self):
        for user, name in ((self.t_owner, "Review"), (self.t_admin, "QA")):
            self.act_as(user)
            response = self.call("post", self.url, self.org, {"name": name})
            self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self.names(), ["To Do", "In Progress", "Done", "Review", "QA"])

    def test_create_at_a_position(self):
        self.act_as(self.t_owner)
        response = self.call("post", self.url, self.org, {"name": "Backlog", "position": 0})
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["position"], 0)
        self.assertEqual(self.names(), ["Backlog", "To Do", "In Progress", "Done"])

    def test_create_a_done_column(self):
        self.act_as(self.t_owner)
        response = self.call("post", self.url, self.org, {"name": "Shipped", "is_done": True})
        self.assertTrue(response.data["is_done"])

    def test_member_and_viewer_cannot_manage_columns(self):
        for user in (self.t_member, self.t_viewer):
            self.act_as(user)
            self.assertEqual(self.call("post", self.url, self.org, {"name": "Nope"}).status_code, 403, user.email)
        self.assertNotIn("Nope", self.names())

    def test_name_rules(self):
        self.act_as(self.t_owner)
        self.assertEqual(self.call("post", self.url, self.org, {}).status_code, 400)
        self.assertEqual(self.call("post", self.url, self.org, {"name": " "}).status_code, 400)
        self.assertEqual(self.call("post", self.url, self.org, {"name": "to do"}).status_code, 400)

    def test_same_column_name_in_another_project_is_fine(self):
        other = self.make_project(name="Mobile")
        self.act_as(self.t_owner)
        self.assertEqual(self.call("patch", self.column_url(other.pk, self.col(other, "To Do").pk), self.org, {"name": "Todo"}).status_code, 200)
        self.assertEqual(self.call("post", self.columns_url(other.pk), self.org, {"name": "Extra"}).status_code, 201)

    def test_rename_and_mark_done(self):
        column = self.col(self.project, "In Progress")
        self.act_as(self.t_admin)
        url = self.column_url(self.project.pk, column.pk)
        response = self.call("patch", url, self.org, {"name": "Doing", "is_done": True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.data["name"], response.data["is_done"]), ("Doing", True))

    def test_rename_to_an_existing_name_is_rejected(self):
        column = self.col(self.project, "In Progress")
        self.act_as(self.t_admin)
        url = self.column_url(self.project.pk, column.pk)
        self.assertEqual(self.call("patch", url, self.org, {"name": "DONE"}).status_code, 400)
        self.assertEqual(self.call("patch", url, self.org, {"name": "IN PROGRESS"}).status_code, 200)

    def test_patch_position_reorders(self):
        column = self.col(self.project, "Done")
        self.act_as(self.t_owner)
        response = self.call("patch", self.column_url(self.project.pk, column.pk), self.org, {"position": 0})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.names(), ["Done", "To Do", "In Progress"])

    def test_member_cannot_rename(self):
        column = self.col(self.project, "To Do")
        self.act_as(self.t_member)
        self.assertEqual(self.call("patch", self.column_url(self.project.pk, column.pk), self.org, {"name": "X"}).status_code, 403)

    def test_member_can_read_one_column(self):
        column = self.col(self.project, "To Do")
        self.act_as(self.t_viewer)
        response = self.call("get", self.column_url(self.project.pk, column.pk), self.org)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["tasks_count"], 0)

    def test_column_of_another_project_is_404(self):
        other = self.make_project(name="Mobile")
        foreign = self.col(other, "To Do")
        self.act_as(self.t_owner)
        self.assertEqual(self.call("get", self.column_url(self.project.pk, foreign.pk), self.org).status_code, 404)
        self.assertEqual(self.call("patch", self.column_url(self.project.pk, foreign.pk), self.org, {"name": "X"}).status_code, 404)
        self.assertEqual(self.call("delete", self.column_url(self.project.pk, foreign.pk), self.org).status_code, 404)

    def test_put_is_not_allowed(self):
        column = self.col(self.project, "To Do")
        self.act_as(self.t_owner)
        self.assertEqual(self.call("put", self.column_url(self.project.pk, column.pk), self.org, {"name": "X"}).status_code, 405)

    def test_delete_an_empty_column_renumbers_the_rest(self):
        column = self.col(self.project, "In Progress")
        self.act_as(self.t_owner)
        self.assertEqual(self.call("delete", self.column_url(self.project.pk, column.pk), self.org).status_code, 204)
        self.assertEqual(self.names(), ["To Do", "Done"])
        self.assertEqual(
            list(Column.objects.filter(project=self.project).values_list("position", flat=True)), [0, 1]
        )

    def test_a_column_with_tasks_cannot_be_deleted(self):
        column = self.col(self.project, "To Do")
        Task.objects.create(organization=self.org, project=self.project, column=column, title="T")
        self.act_as(self.t_owner)
        response = self.call("delete", self.column_url(self.project.pk, column.pk), self.org)
        self.assertEqual(response.status_code, 400)
        self.assertTrue(Column.objects.filter(pk=column.pk).exists())

    def test_member_cannot_delete_a_column(self):
        column = self.col(self.project, "In Progress")
        self.act_as(self.t_member)
        self.assertEqual(self.call("delete", self.column_url(self.project.pk, column.pk), self.org).status_code, 403)

    def test_tasks_count(self):
        column = self.col(self.project, "To Do")
        for i in range(3):
            Task.objects.create(organization=self.org, project=self.project, column=column, title=f"T{i}")
        self.act_as(self.t_member)
        response = self.call("get", self.url, self.org)
        self.assertEqual([c["tasks_count"] for c in response.data], [3, 0, 0])


class MoveColumnTests(ProjectAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.make_project(name="Website")

    def move(self, user, name, position):
        self.act_as(user)
        column = self.col(self.project, name)
        return self.call("post", self.column_move_url(self.project.pk, column.pk), self.org, {"position": position})

    def test_owner_moves_a_column_and_gets_the_new_order(self):
        response = self.move(self.t_owner, "Done", 0)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([c["name"] for c in response.data], ["Done", "To Do", "In Progress"])
        self.assertEqual([c["position"] for c in response.data], [0, 1, 2])

    def test_position_beyond_the_end_means_the_end(self):
        response = self.move(self.t_admin, "To Do", 50)
        self.assertEqual([c["name"] for c in response.data], ["In Progress", "Done", "To Do"])

    def test_member_and_viewer_cannot_move(self):
        for user in (self.t_member, self.t_viewer):
            self.assertEqual(self.move(user, "Done", 0).status_code, 403, user.email)

    def test_position_is_validated(self):
        for value in (-1, "x", None, 10**9):
            self.assertEqual(self.move(self.t_owner, "Done", value).status_code, 400, value)

    def test_get_is_not_allowed(self):
        self.act_as(self.t_owner)
        column = self.col(self.project, "Done")
        self.assertEqual(self.call("get", self.column_move_url(self.project.pk, column.pk), self.org).status_code, 405)

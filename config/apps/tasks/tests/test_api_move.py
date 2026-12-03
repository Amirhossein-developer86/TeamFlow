from apps.tasks.models import Task

from .base import TaskAPITestCase


class MoveTaskTests(TaskAPITestCase):
    def setUp(self):
        super().setUp()
        self.a = self.make_task("a", position=0)
        self.b = self.make_task("b", position=1)
        self.c = self.make_task("c", position=2)
        self.x = self.make_task("x", column=self.doing, position=0)

    def move(self, user, task, column, position=None):
        self.act_as(user)
        data = {"column": column.pk}
        if position is not None:
            data["position"] = position
        return self.call("post", self.move_url(task.pk), self.org, data)

    def positions(self, column):
        return list(Task.objects.filter(column=column, parent__isnull=True).values_list("position", flat=True))

    def test_requires_authentication(self):
        self.assertEqual(self.move(None, self.a, self.doing).status_code, 401)

    def test_drag_to_another_column_between_two_cards(self):
        self.make_task("y", column=self.doing, position=1)
        response = self.move(self.t_member, self.a, self.doing, 1)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["column"], self.doing.pk)
        self.assertEqual(response.data["position"], 1)
        self.assertEqual(self.titles(self.doing), ["x", "a", "y"])
        self.assertEqual(self.titles(self.todo), ["b", "c"])
        self.assertEqual(self.positions(self.doing), [0, 1, 2])
        self.assertEqual(self.positions(self.todo), [0, 1])  # the gap is closed

    def test_reorder_inside_the_same_column(self):
        self.move(self.t_member, self.c, self.todo, 0)
        self.assertEqual(self.titles(self.todo), ["c", "a", "b"])
        self.move(self.t_member, self.c, self.todo, 2)
        self.assertEqual(self.titles(self.todo), ["a", "b", "c"])
        self.assertEqual(self.positions(self.todo), [0, 1, 2])

    def test_without_position_the_card_goes_to_the_end(self):
        self.move(self.t_member, self.a, self.doing)
        self.assertEqual(self.titles(self.doing), ["x", "a"])

    def test_position_too_big_means_the_end(self):
        self.move(self.t_member, self.a, self.doing, 100)
        self.assertEqual(self.titles(self.doing), ["x", "a"])

    def test_into_an_empty_column(self):
        response = self.move(self.t_member, self.a, self.done, 0)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.titles(self.done), ["a"])

    def test_completed_at_follows_done_columns(self):
        response = self.move(self.t_member, self.a, self.done)
        self.assertIsNotNone(response.data["completed_at"])
        response = self.move(self.t_member, self.a, self.doing)
        self.assertIsNone(response.data["completed_at"])

    def test_every_writer_can_move_viewer_cannot(self):
        for user in (self.t_owner, self.t_admin, self.t_member, self.org_admin):
            self.assertEqual(self.move(user, self.a, self.doing).status_code, 200, user.email)
        self.assertEqual(self.move(self.t_viewer, self.a, self.todo).status_code, 403)
        self.a.refresh_from_db()
        self.assertEqual(self.a.column, self.doing)

    def test_user_outside_the_team_gets_404(self):
        self.assertEqual(self.move(self.plain, self.a, self.doing).status_code, 404)

    def test_column_of_another_project_is_rejected(self):
        other = self.make_project(name="Mobile")
        response = self.move(self.t_member, self.a, self.col(other, "Done"))
        self.assertEqual(response.status_code, 400)
        self.assertIn("column", response.data)
        self.a.refresh_from_db()
        self.assertEqual(self.a.column, self.todo)

    def test_column_is_required_and_must_exist(self):
        self.act_as(self.t_member)
        self.assertEqual(self.call("post", self.move_url(self.a.pk), self.org, {}).status_code, 400)
        self.assertEqual(self.call("post", self.move_url(self.a.pk), self.org, {"column": 999999}).status_code, 400)

    def test_position_is_validated(self):
        self.act_as(self.t_member)
        for value in (-1, "first", 10**9):
            response = self.call("post", self.move_url(self.a.pk), self.org, {"column": self.doing.pk, "position": value})
            self.assertEqual(response.status_code, 400, value)

    def test_a_subtask_is_reordered_among_its_own_siblings(self):
        s1 = self.make_task("s1", parent=self.a, position=0)
        s2 = self.make_task("s2", parent=self.a, position=1)
        self.act_as(self.t_member)
        response = self.call("post", self.move_url(s2.pk), self.org, {"column": self.todo.pk, "position": 0})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(Task.objects.filter(parent=self.a).values_list("title", flat=True)), ["s2", "s1"])
        self.assertEqual(self.titles(self.todo), ["a", "b", "c"])  # the board is untouched

    def test_a_subtask_can_change_column(self):
        sub = self.make_task("s", parent=self.a, position=0)
        self.act_as(self.t_member)
        response = self.call("post", self.move_url(sub.pk), self.org, {"column": self.done.pk})
        self.assertEqual(response.status_code, 200)
        sub.refresh_from_db()
        self.assertEqual(sub.column, self.done)
        self.assertIsNotNone(sub.completed_at)

    def test_the_response_is_the_task_with_its_subtasks(self):
        self.make_task("s", parent=self.a)
        response = self.move(self.t_member, self.a, self.doing)
        self.assertEqual([s["title"] for s in response.data["subtasks"]], ["s"])

    def test_get_and_put_are_not_allowed(self):
        self.act_as(self.t_member)
        self.assertEqual(self.call("get", self.move_url(self.a.pk), self.org).status_code, 405)
        self.assertEqual(self.call("put", self.move_url(self.a.pk), self.org, {"column": self.doing.pk}).status_code, 405)

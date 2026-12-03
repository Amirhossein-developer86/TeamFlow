from apps.audits.signals import get_actor
from apps.tasks.models import Task

from .base import AuditAPITestCase


class ActorThroughTheApiTests(AuditAPITestCase):
    """The actor of an entry is the user who made the API request."""

    def entries(self, task_id):
        return [(e.action, e.content_type.model, e.actor_id) for e in self.logs(related_task_id=task_id).select_related("content_type")]

    def test_creating_a_task_records_who_created_it(self):
        self.act_as(self.t_member)
        response = self.call("post", self.tasks_url(), self.org, {"project": self.project.pk, "title": "From the API"})
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self.entries(response.data["id"]), [("created", "task", self.t_member.pk)])

    def test_every_change_records_its_own_user(self):
        task = self.make_task("Shared", created_by=self.t_member)

        self.act_as(self.t_admin)
        self.assertEqual(self.call("patch", self.task_url(task.pk), self.org, {"title": "Renamed"}).status_code, 200)
        self.act_as(self.t_owner)
        self.assertEqual(self.call("post", self.move_url(task.pk), self.org, {"column": self.done.pk}).status_code, 200)
        self.act_as(self.org_admin)
        self.assertEqual(self.call("delete", self.task_url(task.pk), self.org).status_code, 204)

        self.assertEqual(
            self.entries(task.pk),
            [
                ("created", "task", None),
                ("updated", "task", self.t_admin.pk),
                ("updated", "task", self.t_owner.pk),
                ("deleted", "task", self.org_admin.pk),
            ],
        )

    def test_moving_a_task_records_the_new_column(self):
        task = self.make_task("Card", column=self.todo)
        self.act_as(self.t_member)
        self.call("post", self.move_url(task.pk), self.org, {"column": self.doing.pk})
        move = self.logs(related_task_id=task.pk, action="updated").get()
        self.assertEqual(move.changes["column"], [self.todo.pk, self.doing.pk])

    def test_label_changes_made_through_the_api_are_recorded(self):
        task = self.make_task("Card")
        label = self.make_label("bug")
        self.act_as(self.t_member)
        response = self.call("patch", self.task_url(task.pk), self.org, {"labels": [label.pk]})
        self.assertEqual(response.status_code, 200, response.data)
        entry = self.logs(related_task_id=task.pk, action="updated").get()
        self.assertEqual(entry.changes, {"labels": {"added": ["bug"]}})
        self.assertEqual(entry.actor, self.t_member)

    def test_comments_record_their_author_as_actor(self):
        task = self.make_task("Card")
        self.act_as(self.t_member)
        response = self.call("post", f"/api/v1/tasks/{task.pk}/comments/", self.org, {"body": "Hello"})
        self.assertEqual(response.status_code, 201)
        self.act_as(self.t_admin)
        self.call("delete", f"/api/v1/comments/{response.data['id']}/", self.org)
        self.assertEqual(
            self.entries(task.pk),
            [("created", "task", None), ("created", "comment", self.t_member.pk), ("deleted", "comment", self.t_admin.pk)],
        )

    def test_a_refused_request_writes_no_entry(self):
        task = self.make_task("Card")
        before = self.logs().count()
        self.act_as(self.t_viewer)
        self.assertEqual(self.call("patch", self.task_url(task.pk), self.org, {"title": "Nope"}).status_code, 403)
        self.assertEqual(self.logs().count(), before)

    def test_the_actor_does_not_leak_to_the_next_change_outside_a_request(self):
        self.act_as(self.t_member)
        self.call("post", self.tasks_url(), self.org, {"project": self.project.pk, "title": "API task"})
        self.assertIsNone(get_actor())
        task = self.make_task("Made in the shell")
        self.assertIsNone(self.logs(related_task_id=task.pk).get().actor)
        self.assertTrue(Task.objects.filter(title="API task").exists())

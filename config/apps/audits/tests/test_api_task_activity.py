from django.db import connection
from django.test.utils import CaptureQueriesContext

from .base import AuditAPITestCase


class TaskActivityTests(AuditAPITestCase):
    def setUp(self):
        super().setUp()
        self.task = self.make_task("Fix login")

    def get(self, user, task=None):
        task = task or self.task
        self.act_as(user)
        return self.call("get", self.activity_url(task.pk), self.org)

    def test_requires_authentication(self):
        self.assertEqual(self.get(None).status_code, 401)

    def test_requires_the_tenant_header(self):
        self.act_as(self.t_member)
        self.assertEqual(self.client.get(self.activity_url(self.task.pk)).status_code, 403)

    def test_the_history_of_a_task_newest_first(self):
        self.task.title = "Fix signup"
        self.task.save()
        self.make_comment(self.task, "Please check")
        self.task.labels.add(self.make_label("bug"))
        response = self.get(self.t_member)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(e["action"], e["model"]) for e in response.data],
            [("updated", "task"), ("created", "comment"), ("updated", "task"), ("created", "task")],
        )
        self.assertEqual(response.data[0]["changes"], {"labels": {"added": ["bug"]}})
        self.assertEqual(response.data[2]["changes"], {"title": ["Fix login", "Fix signup"]})

    def test_the_shape_of_an_entry(self):
        self.act_as(self.t_member)
        created = self.call("post", self.tasks_url(), self.org, {"project": self.project.pk, "title": "Shaped"})
        entry = self.call("get", self.activity_url(created.data["id"]), self.org).data[0]
        self.assertEqual(
            set(entry),
            {"id", "actor", "action", "model", "object_id", "object_repr", "changes", "task", "created_at"},
        )
        self.assertEqual(entry["actor"]["email"], "t-member@acme.com")
        self.assertEqual(entry["model"], "task")
        self.assertEqual(entry["object_id"], created.data["id"])
        self.assertEqual(entry["object_repr"], "Shaped")
        self.assertEqual(entry["task"], created.data["id"])

    def test_the_actor_is_null_for_the_system(self):
        self.assertIsNone(self.get(self.t_member).data[0]["actor"])

    def test_only_the_history_of_this_task(self):
        other = self.make_task("Other task")
        self.make_comment(other, "Not here")
        titles = [e["object_repr"] for e in self.get(self.t_member).data]
        self.assertEqual(titles, ["Fix login"])

    def test_a_deleted_comment_stays_in_the_history(self):
        comment = self.make_comment(self.task, "Oops")
        comment.delete()
        entries = [(e["action"], e["model"], e["object_repr"]) for e in self.get(self.t_member).data]
        self.assertEqual(entries[:2], [("deleted", "comment", "Oops"), ("created", "comment", "Oops")])

    def test_everybody_who_sees_the_task_can_read_the_history(self):
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.org_admin, self.org_owner):
            self.assertEqual(self.get(user).status_code, 200, user.email)

    def test_a_member_without_a_team_gets_404_and_an_outsider_403(self):
        self.assertEqual(self.get(self.plain).status_code, 404)
        self.assertEqual(self.get(self.outsider).status_code, 403)

    def test_unknown_and_huge_task_ids_are_404(self):
        self.act_as(self.t_member)
        self.assertEqual(self.call("get", self.activity_url(999999), self.org).status_code, 404)
        self.assertEqual(self.call("get", f"/api/v1/tasks/{'9' * 25}/activity/", self.org).status_code, 404)

    def test_a_deleted_task_has_no_activity_endpoint(self):
        pk = self.task.pk
        self.task.delete()
        self.act_as(self.t_member)
        self.assertEqual(self.call("get", self.activity_url(pk), self.org).status_code, 404)

    def test_the_history_is_read_only(self):
        self.act_as(self.t_owner)
        for method in ("post", "patch", "put", "delete"):
            response = self.call(method, self.activity_url(self.task.pk), self.org, {})
            self.assertEqual(response.status_code, 405, method)

    def test_the_number_of_queries_does_not_grow_with_the_entries(self):
        def count():
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.get(self.t_member).status_code, 200)
            return len(queries)

        baseline = count()
        for index in range(6):
            self.make_comment(self.task, f"c{index}", author=self.t_admin)
        self.assertEqual(count(), baseline)


class TaskActivityTenantTests(AuditAPITestCase):
    def setUp(self):
        super().setUp()
        self.task = self.make_task("Secret plan")
        self.make_other_company()

    def test_company_b_cannot_read_the_history_of_a_task_of_company_a(self):
        self.act_as(self.b_owner)
        self.assertEqual(self.call("get", self.activity_url(self.task.pk), self.org_b).status_code, 404)
        self.assertEqual(self.call("get", self.activity_url(self.task.pk), self.org).status_code, 403)

    def test_the_history_never_contains_entries_of_another_tenant(self):
        self.act_as(self.b_owner)
        response = self.call("get", self.activity_url(self.task_b.pk), self.org_b)
        self.assertEqual([e["object_repr"] for e in response.data], ["Beta task"])


class TaskActivityPaginationTests(AuditAPITestCase):
    def test_the_activity_can_be_paginated(self):
        task = self.make_task("Fix login")
        for index in range(4):
            task.title = f"Title {index}"
            task.save()
        self.act_as(self.t_member)
        url = f"/api/v1/tasks/{task.pk}/activity/"
        everything = self.call("get", url, self.org).data
        self.assertIsInstance(everything, list)
        page = self.call("get", url + "?limit=2&offset=1", self.org).data
        self.assertEqual(page["count"], len(everything))
        self.assertEqual([e["id"] for e in page["results"]], [e["id"] for e in everything[1:3]])

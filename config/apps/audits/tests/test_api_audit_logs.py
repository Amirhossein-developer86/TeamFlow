import datetime

from django.utils import timezone

from apps.audits.models import AuditLog

from .base import AuditAPITestCase


class AuditLogListTests(AuditAPITestCase):
    def get(self, user, query="", organization=None):
        self.act_as(user)
        return self.call("get", self.audit_logs_url() + query, organization or self.org)

    # access
    def test_requires_authentication(self):
        self.assertEqual(self.get(None).status_code, 401)

    def test_requires_the_tenant_header(self):
        self.act_as(self.org_owner)
        self.assertEqual(self.client.get(self.audit_logs_url()).status_code, 403)

    def test_only_organization_owners_and_admins_can_read_it(self):
        for user in (self.org_owner, self.org_admin):
            self.assertEqual(self.get(user).status_code, 200, user.email)
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.plain, self.outsider):
            self.assertEqual(self.get(user).status_code, 403, user.email)

    def test_it_is_read_only(self):
        self.act_as(self.org_owner)
        for method in ("post", "patch", "put", "delete"):
            self.assertEqual(self.call(method, self.audit_logs_url(), self.org, {}).status_code, 405, method)

    # content and pagination
    def test_newest_first_and_paginated(self):
        task = self.make_task("Latest")
        response = self.get(self.org_owner)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.data), {"count", "next", "previous", "results"})
        self.assertEqual(response.data["count"], AuditLog.objects.for_organization(self.org).count())
        first = response.data["results"][0]
        self.assertEqual((first["action"], first["model"], first["object_id"]), ("created", "task", task.pk))

    def test_limit_and_offset(self):
        for index in range(5):
            self.make_task(f"T{index}")
        total = AuditLog.objects.for_organization(self.org).count()
        page = self.get(self.org_admin, "?limit=2&offset=1").data
        self.assertEqual(len(page["results"]), 2)
        self.assertEqual(page["count"], total)
        self.assertIsNotNone(page["next"])
        self.assertIsNotNone(page["previous"])

    def test_the_default_page_size_is_50_and_the_maximum_200(self):
        AuditLog.objects.bulk_create(
            [
                AuditLog(
                    organization=self.org,
                    action="updated",
                    content_type_id=AuditLog.objects.first().content_type_id,
                    object_id=index,
                )
                for index in range(260)
            ]
        )
        self.assertEqual(len(self.get(self.org_owner).data["results"]), 50)
        self.assertEqual(len(self.get(self.org_owner, "?limit=1000").data["results"]), 200)

    def test_only_the_entries_of_the_tenant_in_the_header(self):
        self.make_other_company()
        self.act_as(self.b_owner)
        response = self.call("get", self.audit_logs_url(), self.org_b)
        self.assertTrue(response.data["results"])
        reprs = {e["object_repr"] for e in response.data["results"]}
        self.assertIn("Beta task", reprs)
        self.assertNotIn("Website", reprs)  # the project of company A
        self.assertEqual(self.get(self.b_owner, organization=self.org).status_code, 403)

    # filters
    def test_filter_by_action(self):
        task = self.make_task("T")
        task.title = "T2"
        task.save()
        results = self.get(self.org_owner, "?action=updated").data["results"]
        self.assertTrue(results)
        self.assertEqual({e["action"] for e in results}, {"updated"})

    def test_filter_by_actor(self):
        self.act_as(self.t_member)
        self.call("post", self.tasks_url(), self.org, {"project": self.project.pk, "title": "By member"})
        results = self.get(self.org_owner, f"?actor={self.t_member.pk}").data["results"]
        self.assertEqual([e["object_repr"] for e in results], ["By member"])
        self.assertEqual(results[0]["actor"]["id"], self.t_member.pk)

    def test_filter_by_model_ignores_case(self):
        task = self.make_task("T")
        self.make_comment(task, "A comment")
        for query in ("?model=comment", "?model=Comment"):
            results = self.get(self.org_owner, query).data["results"]
            self.assertEqual({e["model"] for e in results}, {"comment"}, query)
        self.assertEqual(self.get(self.org_owner, "?model=nothing").data["count"], 0)

    def test_filter_by_task(self):
        task = self.make_task("Mine")
        other = self.make_task("Other")
        self.make_comment(task, "On mine")
        results = self.get(self.org_owner, f"?task={task.pk}").data["results"]
        self.assertEqual({e["task"] for e in results}, {task.pk})
        self.assertEqual(len(results), 2)
        self.assertNotIn(other.pk, {e["task"] for e in results})

    def test_filter_by_date(self):
        old = self.make_task("Old")
        AuditLog.objects.filter(related_task_id=old.pk).update(created_at=timezone.now() - datetime.timedelta(days=10))
        recent = self.make_task("Recent")
        today = timezone.localdate()
        since = (today - datetime.timedelta(days=2)).isoformat()
        until = (today - datetime.timedelta(days=5)).isoformat()

        recent_only = {e["task"] for e in self.get(self.org_owner, f"?date_from={since}").data["results"]}
        self.assertIn(recent.pk, recent_only)
        self.assertNotIn(old.pk, recent_only)

        old_only = {e["task"] for e in self.get(self.org_owner, f"?date_to={until}").data["results"]}
        self.assertEqual(old_only, {old.pk})

    def test_invalid_filters_are_a_400(self):
        for query in ("?action=explode", "?actor=abc", "?actor=-1", "?task=x", "?date_from=yesterday", "?date_to=2026-13-45"):
            self.assertEqual(self.get(self.org_owner, query).status_code, 400, query)

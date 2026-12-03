from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.notifications.models import Notification

from .base import NotificationAPITestCase, Type


class NotificationListTests(NotificationAPITestCase):
    def list(self, user, query="", organization=None):
        return self.get(user, self.notifications_url() + query, organization)

    # access
    def test_requires_authentication(self):
        self.assertEqual(self.list(None).status_code, 401)

    def test_requires_the_tenant_header(self):
        self.act_as(self.t_member)
        self.assertEqual(self.client.get(self.notifications_url()).status_code, 403)

    def test_every_member_of_the_organization_can_read_his_own(self):
        for user in (self.org_owner, self.org_admin, self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.plain):
            self.assertEqual(self.list(user).status_code, 200, user.email)

    def test_somebody_outside_the_organization_is_refused(self):
        self.assertEqual(self.list(self.outsider).status_code, 403)

    def test_it_is_read_only(self):
        self.act_as(self.t_member)
        for method in ("post", "put"):
            self.assertEqual(self.call(method, self.notifications_url(), self.org, {}).status_code, 405, method)

    # content
    def test_only_my_notifications(self):
        mine = self.make_notification(recipient=self.t_member, message="mine")
        self.make_notification(recipient=self.t_admin, message="not mine")
        response = self.list(self.t_member)
        self.assertEqual([n["id"] for n in response.data["results"]], [mine.pk])

    def test_the_shape_of_a_notification(self):
        notification = self.make_notification(actor=self.t_admin, message="Hello")
        item = self.list(self.t_member).data["results"][0]
        self.assertEqual(
            set(item),
            {"id", "organization", "type", "message", "actor", "task", "comment", "is_read", "read_at", "created_at"},
        )
        self.assertEqual(item["id"], notification.pk)
        self.assertEqual(item["organization"], self.org.pk)
        self.assertEqual(item["type"], Type.TASK_ASSIGNED)
        self.assertEqual(item["message"], "Hello")
        self.assertEqual(item["task"], self.task.pk)
        self.assertIsNone(item["comment"])
        self.assertFalse(item["is_read"])
        self.assertIsNone(item["read_at"])
        self.assertEqual(set(item["actor"]), {"id", "email", "first_name", "last_name"})
        self.assertEqual(item["actor"]["email"], "t-admin@acme.com")

    def test_a_notification_of_the_system_has_no_actor(self):
        self.make_notification()
        self.assertIsNone(self.list(self.t_member).data["results"][0]["actor"])

    def test_a_mention_points_to_its_comment(self):
        comment = self.make_comment()
        self.make_notification(type=Type.COMMENT_MENTION, comment=comment)
        self.assertEqual(self.list(self.t_member).data["results"][0]["comment"], comment.pk)

    def test_newest_first_and_oldest_first_on_request(self):
        first = self.make_notification(message="first")
        second = self.make_notification(message="second")
        self.assertEqual([n["id"] for n in self.list(self.t_member).data["results"]], [second.pk, first.pk])
        ordered = self.list(self.t_member, "?ordering=created_at").data["results"]
        self.assertEqual([n["id"] for n in ordered], [first.pk, second.pk])

    def test_an_unknown_ordering_is_a_400(self):
        self.assertEqual(self.list(self.t_member, "?ordering=message").status_code, 400)

    # pagination
    def test_it_is_paginated(self):
        for index in range(5):
            self.make_notification(message=f"n{index}")
        page = self.list(self.t_member, "?limit=2&offset=1").data
        self.assertEqual(set(page), {"count", "next", "previous", "results"})
        self.assertEqual(page["count"], 5)
        self.assertEqual(len(page["results"]), 2)
        self.assertIsNotNone(page["next"])
        self.assertIsNotNone(page["previous"])

    def test_the_default_page_size_is_20_and_the_maximum_100(self):
        Notification.objects.bulk_create(
            [
                Notification(
                    organization=self.org,
                    recipient=self.t_member,
                    task=self.task,
                    type=Type.TASK_ASSIGNED,
                    message=f"n{index}",
                )
                for index in range(120)
            ]
        )
        self.assertEqual(len(self.list(self.t_member).data["results"]), 20)
        self.assertEqual(len(self.list(self.t_member, "?limit=500").data["results"]), 100)

    # filters
    def test_filter_by_read_state(self):
        unread = self.make_notification(message="unread")
        read = self.make_notification(message="read")
        read.mark_read()
        self.assertEqual([n["id"] for n in self.list(self.t_member, "?is_read=false").data["results"]], [unread.pk])
        self.assertEqual([n["id"] for n in self.list(self.t_member, "?is_read=true").data["results"]], [read.pk])
        self.assertEqual(self.list(self.t_member, "?is_read=yes").status_code, 400)

    def test_filter_by_type(self):
        assigned = self.make_notification()
        mention = self.make_notification(type=Type.COMMENT_MENTION, comment=self.make_comment())
        self.assertEqual([n["id"] for n in self.list(self.t_member, "?type=comment_mention").data["results"]], [mention.pk])
        self.assertEqual([n["id"] for n in self.list(self.t_member, "?type=task_assigned").data["results"]], [assigned.pk])
        self.assertEqual(self.list(self.t_member, "?type=other").status_code, 400)

    def test_filter_by_task(self):
        other = self.make_task("Other")
        self.make_notification(task=self.task)
        wanted = self.make_notification(task=other)
        self.assertEqual([n["id"] for n in self.list(self.t_member, f"?task={other.pk}").data["results"]], [wanted.pk])
        self.assertEqual(self.list(self.t_member, "?task=abc").status_code, 400)

    def test_filters_can_be_combined(self):
        self.make_notification().mark_read()
        wanted = self.make_notification()
        self.assertEqual(
            [n["id"] for n in self.list(self.t_member, f"?is_read=false&type=task_assigned&task={self.task.pk}").data["results"]],
            [wanted.pk],
        )

    # tasks I cannot see any more
    def test_a_task_of_a_team_I_left_is_hidden(self):
        self.make_notification()
        self.assertEqual(self.list(self.t_member).data["count"], 1)
        self.m_member.delete()
        self.assertEqual(self.list(self.t_member).data["count"], 0)

    # queries
    def test_the_number_of_queries_does_not_depend_on_the_number_of_notifications(self):
        def queries():
            with CaptureQueriesContext(connection) as captured:
                self.assertEqual(self.list(self.t_member).status_code, 200)
            return len(captured)

        self.make_notification(actor=self.t_admin)
        few = queries()
        for _ in range(10):
            self.make_notification(actor=self.t_owner)
        self.assertEqual(queries(), few)


class NotificationDetailTests(NotificationAPITestCase):
    def setUp(self):
        super().setUp()
        self.notification = self.make_notification(actor=self.t_admin, message="Hello")

    def url(self):
        return self.notification_url(self.notification.pk)

    def test_requires_authentication(self):
        self.assertEqual(self.get(None, self.url()).status_code, 401)

    def test_the_recipient_reads_it(self):
        response = self.get(self.t_member, self.url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.data["id"], response.data["message"]), (self.notification.pk, "Hello"))

    def test_reading_it_does_not_mark_it_as_read(self):
        self.get(self.t_member, self.url())
        self.notification.refresh_from_db()
        self.assertFalse(self.notification.is_read)

    def test_somebody_else_gets_a_404_even_an_admin(self):
        for user in (self.t_admin, self.t_owner, self.org_owner, self.org_admin):
            self.assertEqual(self.get(user, self.url()).status_code, 404, user.email)

    def test_an_unknown_notification_is_a_404(self):
        self.assertEqual(self.get(self.t_member, self.notification_url(999999)).status_code, 404)

    def test_a_huge_id_is_a_404_not_an_error(self):
        self.assertEqual(self.get(self.t_member, "/api/v1/notifications/99999999999999999999/").status_code, 404)

    # PATCH
    def patch(self, user, data):
        self.act_as(user)
        return self.call("patch", self.url(), self.org, data)

    def test_mark_it_as_read(self):
        response = self.patch(self.t_member, {"is_read": True})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["is_read"])
        self.assertIsNotNone(response.data["read_at"])
        self.notification.refresh_from_db()
        self.assertTrue(self.notification.is_read)

    def test_mark_it_as_unread_again(self):
        self.patch(self.t_member, {"is_read": True})
        response = self.patch(self.t_member, {"is_read": False})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["is_read"])
        self.assertIsNone(response.data["read_at"])

    def test_is_read_is_required(self):
        response = self.patch(self.t_member, {})
        self.assertEqual(response.status_code, 400)
        self.assertIn("is_read", response.data)

    def test_is_read_must_be_a_boolean(self):
        self.assertEqual(self.patch(self.t_member, {"is_read": "maybe"}).status_code, 400)

    def test_nothing_else_can_be_changed(self):
        other_task = self.make_task("Other")
        response = self.patch(
            self.t_member,
            {
                "is_read": True,
                "message": "Changed",
                "type": "comment_mention",
                "task": other_task.pk,
                "recipient": self.t_admin.pk,
                "organization": 12345,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.notification.refresh_from_db()
        self.assertEqual(self.notification.message, "Hello")
        self.assertEqual(self.notification.type, Type.TASK_ASSIGNED)
        self.assertEqual(self.notification.task, self.task)
        self.assertEqual(self.notification.recipient, self.t_member)
        self.assertEqual(self.notification.organization, self.org)

    def test_somebody_else_cannot_change_it(self):
        self.assertEqual(self.patch(self.t_admin, {"is_read": True}).status_code, 404)
        self.notification.refresh_from_db()
        self.assertFalse(self.notification.is_read)

    def test_put_and_post_are_not_allowed(self):
        self.act_as(self.t_member)
        for method in ("put", "post"):
            self.assertEqual(self.call(method, self.url(), self.org, {"is_read": True}).status_code, 405, method)

    # DELETE
    def test_the_recipient_can_dismiss_it(self):
        self.act_as(self.t_member)
        self.assertEqual(self.call("delete", self.url(), self.org).status_code, 204)
        self.assertFalse(Notification.objects.filter(pk=self.notification.pk).exists())

    def test_somebody_else_cannot_delete_it(self):
        self.act_as(self.org_owner)
        self.assertEqual(self.call("delete", self.url(), self.org).status_code, 404)
        self.assertTrue(Notification.objects.filter(pk=self.notification.pk).exists())


class UnreadCountTests(NotificationAPITestCase):
    def count(self, user=None):
        response = self.get(user or self.t_member, self.unread_count_url())
        self.assertEqual(response.status_code, 200)
        return response.data["unread_count"]

    def test_requires_authentication(self):
        self.assertEqual(self.get(None, self.unread_count_url()).status_code, 401)

    def test_requires_the_tenant_header(self):
        self.act_as(self.t_member)
        self.assertEqual(self.client.get(self.unread_count_url()).status_code, 403)

    def test_zero_without_notifications(self):
        self.assertEqual(self.count(), 0)

    def test_counts_only_my_unread_notifications(self):
        self.make_notification()
        self.make_notification()
        self.make_notification().mark_read()
        self.make_notification(recipient=self.t_admin)
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.count(self.t_admin), 1)

    def test_it_follows_the_read_state(self):
        notification = self.make_notification()
        self.assertEqual(self.count(), 1)
        notification.mark_read()
        self.assertEqual(self.count(), 0)

    def test_it_only_accepts_get(self):
        self.act_as(self.t_member)
        self.assertEqual(self.call("post", self.unread_count_url(), self.org, {}).status_code, 405)


class MarkAllReadTests(NotificationAPITestCase):
    def read_all(self, user, organization=None):
        self.act_as(user)
        return self.call("post", self.read_all_url(), organization or self.org, {})

    def test_requires_authentication(self):
        self.assertEqual(self.read_all(None).status_code, 401)

    def test_requires_the_tenant_header(self):
        self.act_as(self.t_member)
        self.assertEqual(self.client.post(self.read_all_url(), {}, format="json").status_code, 403)

    def test_marks_all_my_notifications_as_read(self):
        for _ in range(3):
            self.make_notification()
        response = self.read_all(self.t_member)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"updated": 3, "unread_count": 0})
        self.assertEqual(self.mine(self.t_member).filter(is_read=False).count(), 0)
        self.assertEqual(self.mine(self.t_member).filter(read_at__isnull=True).count(), 0)

    def test_only_counts_the_ones_that_were_unread(self):
        self.make_notification()
        self.make_notification().mark_read()
        self.assertEqual(self.read_all(self.t_member).data["updated"], 1)
        self.assertEqual(self.read_all(self.t_member).data["updated"], 0)

    def test_the_notifications_of_the_others_are_not_touched(self):
        self.make_notification(recipient=self.t_admin)
        self.make_notification(recipient=self.t_member)
        self.read_all(self.t_member)
        self.assertEqual(self.mine(self.t_admin).filter(is_read=False).count(), 1)

    def test_it_only_accepts_post(self):
        self.act_as(self.t_member)
        for method in ("get", "put", "patch", "delete"):
            self.assertEqual(self.call(method, self.read_all_url(), self.org).status_code, 405, method)

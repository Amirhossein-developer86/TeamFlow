import datetime
from unittest import mock

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.test import override_settings
from django.utils import timezone

from apps.notifications.models import Notification
from apps.notifications.tasks import cleanup_old_notifications, deliver_notifications, schedule_delivery

from .base import NotificationAPITestCase, Type


class ListenerMixin:
    """Listen to the WebSocket group of a user the way a consumer does."""

    def listen(self, user, organization=None):
        layer = get_channel_layer()
        channel = async_to_sync(layer.new_channel)()
        group = Notification.group_name((organization or self.org).pk, user.pk)
        async_to_sync(layer.group_add)(group, channel)
        return channel

    def receive(self, channel):
        return async_to_sync(get_channel_layer().receive)(channel)

    def nothing_waits(self, channel):
        """True when no message is waiting on the channel."""
        layer = get_channel_layer()

        async def check():
            import asyncio

            try:
                await asyncio.wait_for(layer.receive(channel), timeout=0.05)
            except asyncio.TimeoutError:
                return True
            return False

        return async_to_sync(check)()


class DeliverNotificationsTests(ListenerMixin, NotificationAPITestCase):
    def test_pushes_the_notification_to_the_group_of_its_recipient(self):
        channel = self.listen(self.t_member)
        notification = self.make_notification(actor=self.t_admin, message="Hello")

        self.assertEqual(deliver_notifications.delay([notification.pk]).get(), 1)

        event = self.receive(channel)
        self.assertEqual(event["type"], "notification.created")
        self.assertEqual(event["unread_count"], 1)
        data = event["notification"]
        self.assertEqual((data["id"], data["message"], data["task"]), (notification.pk, "Hello", self.task.pk))
        self.assertEqual(data["organization"], self.org.pk)
        self.assertEqual(data["actor"]["email"], "t-admin@acme.com")
        self.assertFalse(data["is_read"])

    def test_the_payload_is_what_the_rest_api_shows(self):
        channel = self.listen(self.t_member)
        notification = self.make_notification(actor=self.t_admin)
        deliver_notifications([notification.pk])

        pushed = self.receive(channel)["notification"]
        listed = self.get(self.t_member, self.notifications_url()).data["results"][0]
        self.assertEqual(pushed, listed)

    def test_the_payload_is_plain_json_data(self):
        channel = self.listen(self.t_member)
        notification = self.make_notification(actor=self.t_admin)
        deliver_notifications([notification.pk])

        def check(value):
            self.assertIn(type(value), (dict, list, str, int, bool, type(None)))
            for item in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
                check(item)

        check(self.receive(channel)["notification"])

    def test_the_unread_count_counts_what_is_unread_now(self):
        channel = self.listen(self.t_member)
        self.make_notification().mark_read()
        self.make_notification()
        last = self.make_notification()
        deliver_notifications([last.pk])
        self.assertEqual(self.receive(channel)["unread_count"], 2)

    def test_other_users_do_not_receive_it(self):
        mine = self.listen(self.t_member)
        others = self.listen(self.t_admin)
        deliver_notifications([self.make_notification(recipient=self.t_member).pk])
        self.receive(mine)
        self.assertTrue(self.nothing_waits(others))

    def test_another_tenant_of_the_same_user_does_not_receive_it(self):
        self.make_other_company()
        channel_b = self.listen(self.t_member, self.org_b)
        deliver_notifications([self.make_notification(recipient=self.t_member).pk])
        self.assertTrue(self.nothing_waits(channel_b))

    def test_several_notifications_are_pushed_one_by_one(self):
        channel = self.listen(self.t_member)
        first = self.make_notification(message="first")
        second = self.make_notification(message="second")
        self.assertEqual(deliver_notifications([first.pk, second.pk]), 2)
        self.assertEqual(
            sorted(self.receive(channel)["notification"]["message"] for _ in range(2)), ["first", "second"]
        )

    def test_a_notification_that_does_not_exist_any_more_is_skipped(self):
        notification = self.make_notification()
        notification.delete()
        self.assertEqual(deliver_notifications([notification.pk]), 0)

    def test_nobody_listening_is_not_a_problem(self):
        self.assertEqual(deliver_notifications([self.make_notification().pk]), 1)

    def test_a_failing_channel_layer_is_logged_and_never_raised(self):
        layer = mock.Mock()
        layer.group_send = mock.AsyncMock(side_effect=ConnectionError("redis is down"))
        notification = self.make_notification()
        with mock.patch("apps.notifications.tasks.get_channel_layer", return_value=layer):
            with self.assertLogs("apps.notifications.tasks", level="WARNING"):
                self.assertEqual(deliver_notifications([notification.pk]), 0)
        self.assertTrue(Notification.objects.filter(pk=notification.pk).exists())

    def test_one_failure_does_not_stop_the_others(self):
        layer = mock.Mock()
        layer.group_send = mock.AsyncMock(side_effect=[ConnectionError("boom"), None])
        first = self.make_notification()
        second = self.make_notification()
        with mock.patch("apps.notifications.tasks.get_channel_layer", return_value=layer):
            with self.assertLogs("apps.notifications.tasks", level="WARNING"):
                self.assertEqual(deliver_notifications([first.pk, second.pk]), 1)

    def test_without_a_channel_layer_nothing_happens(self):
        notification = self.make_notification()
        with mock.patch("apps.notifications.tasks.get_channel_layer", return_value=None):
            self.assertEqual(deliver_notifications([notification.pk]), 0)

    def test_it_runs_after_the_commit_when_something_is_assigned(self):
        channel = self.listen(self.t_member)
        self.act_as(self.t_admin)
        task = self.make_task("Card")
        with self.captureOnCommitCallbacks(execute=True):
            response = self.call("patch", self.task_url(task.pk), self.org, {"assignee": self.t_member.pk})
        self.assertEqual(response.status_code, 200)
        event = self.receive(channel)
        self.assertEqual(event["notification"]["type"], Type.TASK_ASSIGNED)
        self.assertEqual(event["notification"]["task"], task.pk)

    def test_it_runs_after_the_commit_when_somebody_is_mentioned(self):
        channel = self.listen(self.t_admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.post_comment(self.t_member, "@t-admin@acme.com please look")
        event = self.receive(channel)
        self.assertEqual(event["notification"]["type"], Type.COMMENT_MENTION)


class ScheduleDeliveryTests(NotificationAPITestCase):
    @mock.patch("apps.notifications.tasks.deliver_notifications.delay")
    def test_the_task_is_queued_only_after_the_commit(self, delay):
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            schedule_delivery([1, 2])
        delay.assert_not_called()
        callbacks[0]()
        delay.assert_called_once_with([1, 2])

    @mock.patch("apps.notifications.tasks.deliver_notifications.delay")
    def test_nothing_to_deliver_queues_nothing(self, delay):
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            schedule_delivery([])
        self.assertEqual(callbacks, [])
        delay.assert_not_called()

    @mock.patch("apps.notifications.tasks.deliver_notifications.delay", side_effect=OSError("broker down"))
    def test_a_broker_error_is_logged_not_raised(self, delay):
        with self.assertLogs("apps.notifications.tasks", level="ERROR"):
            with self.captureOnCommitCallbacks(execute=True):
                schedule_delivery([1])


class CleanupOldNotificationsTests(NotificationAPITestCase):
    def read_days_ago(self, days):
        notification = self.make_notification()
        notification.mark_read()
        Notification.objects.filter(pk=notification.pk).update(
            read_at=timezone.now() - datetime.timedelta(days=days)
        )
        return notification

    @override_settings(NOTIFICATION_RETENTION_DAYS=30)
    def test_deletes_the_notifications_read_long_ago(self):
        old = self.read_days_ago(31)
        recent = self.read_days_ago(29)
        self.assertEqual(cleanup_old_notifications.delay().get(), 1)
        self.assertFalse(Notification.objects.filter(pk=old.pk).exists())
        self.assertTrue(Notification.objects.filter(pk=recent.pk).exists())

    @override_settings(NOTIFICATION_RETENTION_DAYS=30)
    def test_unread_notifications_are_never_deleted(self):
        unread = self.make_notification()
        Notification.objects.filter(pk=unread.pk).update(
            created_at=timezone.now() - datetime.timedelta(days=400)
        )
        self.assertEqual(cleanup_old_notifications(), 0)
        self.assertTrue(Notification.objects.filter(pk=unread.pk).exists())

    @override_settings(NOTIFICATION_RETENTION_DAYS=30)
    def test_the_number_of_days_can_be_given(self):
        self.read_days_ago(10)
        self.assertEqual(cleanup_old_notifications(days=5), 1)

    def test_the_default_retention_is_configured_in_the_settings(self):
        from django.conf import settings

        self.assertGreater(settings.NOTIFICATION_RETENTION_DAYS, 0)

    def test_it_is_scheduled_with_celery_beat(self):
        from django.conf import settings

        tasks = [entry["task"] for entry in settings.CELERY_BEAT_SCHEDULE.values()]
        self.assertIn("apps.notifications.tasks.cleanup_old_notifications", tasks)
        self.assertEqual(cleanup_old_notifications.name, "apps.notifications.tasks.cleanup_old_notifications")

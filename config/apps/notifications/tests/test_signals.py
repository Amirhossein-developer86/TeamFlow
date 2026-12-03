from unittest import mock

from apps.audits.signals import set_actor
from apps.notifications.models import Notification
from apps.tasks.models import Task

from .base import NotificationAPITestCase, Type


class TaskAssignedTests(NotificationAPITestCase):
    """Assigning a task notifies the new assignee."""

    def create_task(self, user, **body):
        self.act_as(user)
        body = {"project": self.project.pk, "title": "From the API", **body}
        response = self.call("post", self.tasks_url(), self.org, body)
        self.assertEqual(response.status_code, 201, response.data)
        return Task.objects.get(pk=response.data["id"])

    def patch_task(self, user, task, **body):
        self.act_as(user)
        response = self.call("patch", self.task_url(task.pk), self.org, body)
        self.assertEqual(response.status_code, 200, response.data)
        return response

    def test_creating_a_task_with_an_assignee_notifies_him(self):
        task = self.create_task(self.t_admin, assignee=self.t_member.pk)
        notification = self.mine(self.t_member).get()
        self.assertEqual(notification.type, Type.TASK_ASSIGNED)
        self.assertEqual(notification.task, task)
        self.assertEqual(notification.organization, self.org)
        self.assertEqual(notification.actor, self.t_admin)
        self.assertIsNone(notification.comment)
        self.assertFalse(notification.is_read)

    def test_the_message_names_the_actor_and_the_task(self):
        self.create_task(self.t_admin, assignee=self.t_member.pk, title="Fix the build")
        self.assertEqual(
            self.mine(self.t_member).get().message,
            't-admin@acme.com assigned you the task "Fix the build"',
        )

    def test_the_message_uses_the_full_name_when_there_is_one(self):
        self.t_admin.first_name, self.t_admin.last_name = "Sara", "Ahmadi"
        self.t_admin.save()
        self.create_task(self.t_admin, assignee=self.t_member.pk, title="Deploy")
        self.assertEqual(self.mine(self.t_member).get().message, 'Sara Ahmadi assigned you the task "Deploy"')

    def test_a_task_without_an_assignee_notifies_nobody(self):
        self.create_task(self.t_admin)
        self.assertEqual(Notification.objects.count(), 0)

    def test_assigning_an_existing_task_notifies_the_new_assignee(self):
        task = self.make_task("Card")
        self.patch_task(self.t_admin, task, assignee=self.t_member.pk)
        notification = self.mine(self.t_member).get()
        self.assertEqual((notification.task, notification.actor), (task, self.t_admin))

    def test_reassigning_notifies_only_the_new_assignee(self):
        task = self.make_task("Card", assignee=self.t_member)
        Notification.objects.all().delete()
        self.patch_task(self.t_owner, task, assignee=self.t_admin.pk)
        self.assertEqual(self.mine(self.t_admin).count(), 1)
        self.assertEqual(self.mine(self.t_member).count(), 0)

    def test_unassigning_notifies_nobody(self):
        task = self.make_task("Card", assignee=self.t_member)
        Notification.objects.all().delete()
        self.patch_task(self.t_admin, task, assignee=None)
        self.assertEqual(Notification.objects.count(), 0)

    def test_saving_the_same_assignee_again_does_not_notify_again(self):
        task = self.make_task("Card")
        self.patch_task(self.t_admin, task, assignee=self.t_member.pk)
        self.patch_task(self.t_admin, task, assignee=self.t_member.pk, title="Renamed")
        self.assertEqual(self.mine(self.t_member).count(), 1)

    def test_assigning_a_task_to_yourself_is_not_news(self):
        self.create_task(self.t_member, assignee=self.t_member.pk)
        task = self.make_task("Card")
        self.patch_task(self.t_member, task, assignee=self.t_member.pk)
        self.assertEqual(Notification.objects.count(), 0)

    def test_other_changes_of_the_task_do_not_notify(self):
        task = self.make_task("Card", assignee=self.t_member)
        Notification.objects.all().delete()
        self.patch_task(self.t_admin, task, title="Renamed", priority=4)
        self.act_as(self.t_admin)
        self.assertEqual(self.call("post", self.move_url(task.pk), self.org, {"column": self.done.pk}).status_code, 200)
        self.assertEqual(Notification.objects.count(), 0)

    def test_moving_a_task_through_the_patch_does_not_notify(self):
        task = self.make_task("Card", assignee=self.t_member)
        Notification.objects.all().delete()
        self.patch_task(self.t_admin, task, column=self.doing.pk)
        self.assertEqual(Notification.objects.count(), 0)

    def test_a_subtask_assignee_is_notified_too(self):
        parent = self.make_task("Parent")
        self.act_as(self.t_admin)
        response = self.call("post", self.subtasks_url(parent.pk), self.org, {"title": "Sub", "assignee": self.t_member.pk})
        self.assertEqual(response.status_code, 201, response.data)
        notification = self.mine(self.t_member).get()
        self.assertEqual(notification.task_id, response.data["id"])

    def test_a_change_without_a_request_has_no_actor(self):
        task = self.make_task("Card")
        task.assignee = self.t_member
        task.save()
        notification = self.mine(self.t_member).get()
        self.assertIsNone(notification.actor)
        self.assertEqual(notification.message, 'Someone assigned you the task "Card"')

    def test_a_task_created_in_the_shell_with_an_assignee_notifies_him(self):
        self.make_task("Card", assignee=self.t_member)
        self.assertEqual(self.mine(self.t_member).count(), 1)

    def test_a_save_that_leaves_the_assignee_out_does_not_notify(self):
        task = self.make_task("Card")
        task.assignee = self.t_member
        task.title = "Renamed"
        task.save(update_fields=["title"])
        self.assertEqual(Notification.objects.count(), 0)

    def test_a_save_of_only_the_assignee_notifies(self):
        task = self.make_task("Card")
        task.assignee = self.t_member
        task.save(update_fields=["assignee"])
        self.assertEqual(self.mine(self.t_member).count(), 1)

    def test_a_rejected_assignee_creates_nothing(self):
        # a viewer cannot be assigned (the serializer refuses it)
        self.act_as(self.t_admin)
        response = self.call("post", self.tasks_url(), self.org, {"project": self.project.pk, "title": "X", "assignee": self.t_viewer.pk})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Notification.objects.count(), 0)


class CommentMentionTests(NotificationAPITestCase):
    """A mention in a comment notifies the mentioned user."""

    def comment(self, user, body, task=None):
        return self.post_comment(user, body, task)

    def test_a_mention_notifies_the_mentioned_user(self):
        response = self.comment(self.t_member, "@t-admin@acme.com can you review?")
        notification = self.mine(self.t_admin).get()
        self.assertEqual(notification.type, Type.COMMENT_MENTION)
        self.assertEqual(notification.task, self.task)
        self.assertEqual(notification.comment_id, response.data["id"])
        self.assertEqual(notification.actor, self.t_member)
        self.assertEqual(notification.organization, self.org)

    def test_the_message_names_the_author_and_the_task(self):
        self.comment(self.t_member, "@t-admin@acme.com hi")
        self.assertEqual(
            self.mine(self.t_admin).get().message,
            't-member@acme.com mentioned you in a comment on "Fix login"',
        )

    def test_everybody_mentioned_is_notified_once(self):
        self.comment(self.t_member, "@t-admin@acme.com @t-owner@acme.com and again @t-admin@acme.com")
        self.assertEqual(self.mine(self.t_admin).count(), 1)
        self.assertEqual(self.mine(self.t_owner).count(), 1)

    def test_the_author_is_not_notified_about_his_own_mention(self):
        self.comment(self.t_member, "note to self @t-member@acme.com and @t-admin@acme.com")
        self.assertEqual(self.mine(self.t_member).count(), 0)
        self.assertEqual(self.mine(self.t_admin).count(), 1)

    def test_somebody_who_cannot_be_mentioned_is_not_notified(self):
        self.make_other_company()
        Notification.objects.all().delete()
        self.comment(self.t_member, "@plain@acme.com @owner@beta.com @nobody@acme.com @outsider@elsewhere.com")
        self.assertEqual(Notification.objects.count(), 0)

    def test_a_comment_without_a_mention_notifies_nobody(self):
        self.comment(self.t_member, "just a comment, mail x@acme.com")
        self.assertEqual(Notification.objects.count(), 0)

    def test_editing_notifies_only_the_people_added_by_the_edit(self):
        response = self.comment(self.t_member, "@t-admin@acme.com first")
        self.act_as(self.t_member)
        url = self.comment_url(response.data["id"])
        self.assertEqual(self.call("patch", url, self.org, {"body": "@t-admin@acme.com and @t-owner@acme.com"}).status_code, 200)
        self.assertEqual(self.mine(self.t_admin).count(), 1)  # not again
        self.assertEqual(self.mine(self.t_owner).count(), 1)

    def test_a_mention_removed_by_an_edit_keeps_the_notification(self):
        response = self.comment(self.t_member, "@t-admin@acme.com first")
        self.act_as(self.t_member)
        self.call("patch", self.comment_url(response.data["id"]), self.org, {"body": "nobody anymore"})
        self.assertEqual(self.mine(self.t_admin).count(), 1)

    def test_deleting_the_comment_deletes_its_notifications(self):
        response = self.comment(self.t_member, "@t-admin@acme.com first")
        self.act_as(self.t_member)
        self.assertEqual(self.call("delete", self.comment_url(response.data["id"]), self.org).status_code, 204)
        self.assertEqual(Notification.objects.count(), 0)

    def test_adding_the_comment_from_the_other_side_of_the_relation_is_ignored(self):
        comment = self.make_comment()
        self.t_admin.mentioned_in_comments.add(comment)  # reverse: not a mention made by the API
        self.assertEqual(Notification.objects.count(), 0)


class DeliveryIsScheduledTests(NotificationAPITestCase):
    """The delivery to the WebSocket is queued in Celery after the commit."""

    def assign(self):
        self.act_as(self.t_admin)
        task = self.make_task("Card")
        return self.call("patch", self.task_url(task.pk), self.org, {"assignee": self.t_member.pk})

    @mock.patch("apps.notifications.tasks.deliver_notifications.delay")
    def test_an_assignment_queues_the_delivery_after_the_commit(self, delay):
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self.assign()
        delay.assert_not_called()  # nothing before the transaction is committed
        self.assertEqual(len(callbacks), 1)
        callbacks[0]()
        delay.assert_called_once_with([self.mine(self.t_member).get().pk])

    @mock.patch("apps.notifications.tasks.deliver_notifications.delay")
    def test_all_the_mentions_of_a_comment_are_queued_together(self, delay):
        with self.captureOnCommitCallbacks(execute=True):
            self.post_comment(self.t_member, "@t-admin@acme.com @t-owner@acme.com")
        delay.assert_called_once_with([n.pk for n in Notification.objects.order_by("id")])

    @mock.patch("apps.notifications.tasks.deliver_notifications.delay")
    def test_nothing_is_queued_when_nobody_is_notified(self, delay):
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            self.make_task("Card")
        self.assertEqual(callbacks, [])
        delay.assert_not_called()

    @mock.patch("apps.notifications.tasks.deliver_notifications.delay", side_effect=OSError("broker down"))
    def test_a_broker_that_is_down_does_not_break_the_request(self, delay):
        with self.assertLogs("apps.notifications.tasks", level="ERROR"):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.assign()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.mine(self.t_member).count(), 1)  # the notification is saved anyway
        delay.assert_called_once()

    def test_the_actor_is_forgotten_after_the_request(self):
        self.assign()
        set_actor(None)
        task = self.make_task("Other", assignee=self.t_member)
        self.assertIsNone(self.mine(self.t_member).get(task=task).actor)

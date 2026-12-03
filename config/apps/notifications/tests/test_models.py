from django.utils import timezone

from apps.notifications.models import Notification

from .base import NotificationAPITestCase, Type


class NotificationModelTests(NotificationAPITestCase):
    def test_str_is_the_message(self):
        self.assertEqual(str(self.make_notification(message="Hello")), "Hello")

    def test_newest_first(self):
        first = self.make_notification(message="first")
        second = self.make_notification(message="second")
        self.assertEqual(list(Notification.objects.all()), [second, first])

    def test_starts_unread(self):
        notification = self.make_notification()
        self.assertFalse(notification.is_read)
        self.assertIsNone(notification.read_at)

    def test_it_belongs_to_the_organization_of_its_task(self):
        self.assertEqual(self.make_notification().organization, self.org)

    def test_mark_read_and_unread(self):
        notification = self.make_notification()
        notification.mark_read()
        notification.refresh_from_db()
        self.assertTrue(notification.is_read)
        self.assertIsNotNone(notification.read_at)

        notification.mark_unread()
        notification.refresh_from_db()
        self.assertFalse(notification.is_read)
        self.assertIsNone(notification.read_at)

    def test_mark_read_twice_keeps_the_first_time(self):
        notification = self.make_notification()
        notification.mark_read()
        first = notification.read_at
        notification.mark_read()
        self.assertEqual(notification.read_at, first)

    def test_the_websocket_group_is_per_tenant_and_user(self):
        notification = self.make_notification()
        group = Notification.group_name(self.org.pk, self.t_member.pk)
        self.assertEqual(notification.group, group)
        self.assertNotEqual(group, Notification.group_name(self.org.pk, self.t_admin.pk))
        self.assertNotEqual(group, Notification.group_name(self.org.pk + 1, self.t_member.pk))

    def test_a_group_name_is_valid_for_a_channel_layer(self):
        group = Notification.group_name(123, 456)
        self.assertRegex(group, r"^[A-Za-z0-9._-]{1,99}$")

    def test_deleting_the_task_deletes_its_notifications(self):
        self.make_notification()
        self.task.delete()
        self.assertEqual(Notification.objects.count(), 0)

    def test_deleting_the_actor_keeps_the_notification(self):
        notification = self.make_notification(actor=self.t_admin)
        self.t_admin.delete()
        notification.refresh_from_db()
        self.assertIsNone(notification.actor)

    def test_deleting_the_recipient_deletes_the_notification(self):
        self.make_notification()
        self.t_member.delete()
        self.assertEqual(Notification.objects.count(), 0)


class QuerySetTests(NotificationAPITestCase):
    def test_unread(self):
        unread = self.make_notification()
        read = self.make_notification()
        read.mark_read()
        self.assertEqual(list(Notification.objects.unread()), [unread])

    def test_mark_read_counts_only_the_unread_ones(self):
        self.make_notification()
        self.make_notification()
        self.make_notification().mark_read()
        self.assertEqual(Notification.objects.mark_read(), 2)
        self.assertEqual(Notification.objects.unread().count(), 0)
        self.assertEqual(Notification.objects.mark_read(), 0)

    def test_mark_read_sets_the_time(self):
        notification = self.make_notification()
        before = timezone.now()
        Notification.objects.mark_read()
        notification.refresh_from_db()
        self.assertGreaterEqual(notification.read_at, before)


class ForMemberTests(NotificationAPITestCase):
    """`for_member`: only my notifications, inside one tenant, about tasks I can still see."""

    def ids(self, user, organization=None):
        organization = organization or self.org
        return set(Notification.objects.for_member(user.pk, organization.pk).values_list("pk", flat=True))

    def test_only_the_notifications_of_the_recipient(self):
        mine = self.make_notification(recipient=self.t_member)
        self.make_notification(recipient=self.t_admin)
        self.assertEqual(self.ids(self.t_member), {mine.pk})

    def test_a_team_member_sees_the_notifications_about_the_tasks_of_the_team(self):
        notification = self.make_notification(recipient=self.t_viewer)
        self.assertEqual(self.ids(self.t_viewer), {notification.pk})

    def test_organization_owners_and_admins_see_them_without_being_in_the_team(self):
        owner = self.make_notification(recipient=self.org_owner)
        admin = self.make_notification(recipient=self.org_admin)
        self.assertEqual(self.ids(self.org_owner), {owner.pk})
        self.assertEqual(self.ids(self.org_admin), {admin.pk})

    def test_a_member_who_left_the_team_no_longer_sees_it(self):
        notification = self.make_notification(recipient=self.t_member)
        self.assertEqual(self.ids(self.t_member), {notification.pk})
        self.m_member.delete()
        self.assertEqual(self.ids(self.t_member), set())

    def test_a_task_of_another_team_is_hidden_from_members_of_this_one(self):
        other_team = self.make_team(self.org, "Frontend", owner=self.t_owner)
        other_project = self.make_project(other_team, "App")
        hidden = self.make_task("Hidden", project=other_project)
        self.make_notification(recipient=self.t_member, task=hidden)
        visible = self.make_notification(recipient=self.t_member)
        self.assertEqual(self.ids(self.t_member), {visible.pk})

    def test_nothing_for_somebody_outside_the_organization(self):
        self.make_notification(recipient=self.outsider)
        self.assertEqual(self.ids(self.outsider), set())

    def test_another_tenant_never_shows_up(self):
        self.make_other_company()
        self.assertEqual(self.ids(self.b_owner, self.org_b), {self.notification_b.pk})
        self.assertEqual(self.ids(self.b_owner, self.org), set())
        self.assertEqual(self.ids(self.t_member, self.org_b), set())

    def test_a_task_is_not_counted_twice(self):
        # the join on the team memberships must not duplicate rows
        self.add_team_member(self.team, self.plain)
        self.make_notification(recipient=self.plain)
        self.assertEqual(Notification.objects.for_member(self.plain.pk, self.org.pk).count(), 1)

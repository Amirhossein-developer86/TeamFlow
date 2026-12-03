from apps.notifications.models import Notification
from apps.organizations.tests.base import Role as OrgRole

from .base import NotificationAPITestCase


class TenantIsolationTests(NotificationAPITestCase):
    """The notifications of one company never show up in another one."""

    def setUp(self):
        super().setUp()
        self.mine_a = self.make_notification(recipient=self.t_member, message="Acme news")
        self.make_other_company()

    def test_the_list_only_shows_the_tenant_of_the_header(self):
        response = self.get(self.b_owner, self.notifications_url(), self.org_b)
        self.assertEqual([n["id"] for n in response.data["results"]], [self.notification_b.pk])
        response = self.get(self.t_member, self.notifications_url(), self.org)
        self.assertEqual([n["id"] for n in response.data["results"]], [self.mine_a.pk])

    def test_a_user_of_another_company_cannot_use_my_tenant(self):
        self.assertEqual(self.get(self.b_owner, self.notifications_url(), self.org).status_code, 403)
        self.assertEqual(self.get(self.b_owner, self.unread_count_url(), self.org).status_code, 403)
        self.act_as(self.b_owner)
        self.assertEqual(self.call("post", self.read_all_url(), self.org, {}).status_code, 403)

    def test_a_notification_of_another_company_is_a_404_or_403(self):
        # the user belongs to the tenant of the header, but the notification does not
        self.assertEqual(self.get(self.t_member, self.notification_url(self.notification_b.pk)).status_code, 404)
        # and the other way round he is no member of that tenant at all
        self.assertEqual(
            self.get(self.t_member, self.notification_url(self.notification_b.pk), self.org_b).status_code, 403
        )

    def test_it_cannot_be_changed_or_deleted_from_another_company(self):
        self.act_as(self.t_member)
        url = self.notification_url(self.notification_b.pk)
        self.assertEqual(self.call("patch", url, self.org, {"is_read": True}).status_code, 404)
        self.assertEqual(self.call("delete", url, self.org).status_code, 404)
        self.notification_b.refresh_from_db()
        self.assertFalse(self.notification_b.is_read)

    def test_the_unread_count_is_per_tenant(self):
        self.make_notification(recipient=self.b_owner, task=self.task_b)
        self.assertEqual(self.get(self.b_owner, self.unread_count_url(), self.org_b).data["unread_count"], 2)
        self.assertEqual(self.get(self.t_member, self.unread_count_url()).data["unread_count"], 1)

    def test_mark_all_read_touches_only_the_tenant_of_the_header(self):
        # one user who works in both companies
        both = self.make_user("both@example.com")
        self.add_member(self.org, both, OrgRole.ADMIN)
        self.add_member(self.org_b, both, OrgRole.ADMIN)
        in_a = self.make_notification(recipient=both)
        in_b = self.make_notification(recipient=both, task=self.task_b)

        self.act_as(both)
        self.assertEqual(self.call("post", self.read_all_url(), self.org, {}).data["updated"], 1)
        in_a.refresh_from_db()
        in_b.refresh_from_db()
        self.assertTrue(in_a.is_read)
        self.assertFalse(in_b.is_read)

    def test_a_user_in_two_companies_sees_each_list_apart(self):
        both = self.make_user("both@example.com")
        self.add_member(self.org, both, OrgRole.ADMIN)
        self.add_member(self.org_b, both, OrgRole.ADMIN)
        in_a = self.make_notification(recipient=both)
        in_b = self.make_notification(recipient=both, task=self.task_b)
        self.assertEqual([n["id"] for n in self.get(both, self.notifications_url(), self.org).data["results"]], [in_a.pk])
        self.assertEqual([n["id"] for n in self.get(both, self.notifications_url(), self.org_b).data["results"]], [in_b.pk])

    def test_removing_a_company_deletes_its_notifications_only(self):
        self.org_b.delete()
        self.assertEqual(list(Notification.objects.all()), [self.mine_a])

    def test_an_assignment_in_one_company_notifies_only_inside_it(self):
        b_member = self.make_user("member@beta.com")
        self.add_member(self.org_b, b_member, OrgRole.MEMBER)
        self.add_team_member(self.team_b, b_member)

        self.act_as(self.b_owner)
        response = self.call("patch", self.task_url(self.task_b.pk), self.org_b, {"assignee": b_member.pk})
        self.assertEqual(response.status_code, 200, response.data)

        self.assertEqual(self.mine(b_member).get().organization, self.org_b)
        self.assertEqual(Notification.objects.filter(organization=self.org).count(), 1)  # only the one of setUp

    def test_a_user_of_another_company_cannot_be_assigned(self):
        self.act_as(self.t_admin)
        response = self.call("patch", self.task_url(self.task.pk), self.org, {"assignee": self.b_owner.pk})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.mine(self.b_owner).count(), 1)  # only the one of make_other_company

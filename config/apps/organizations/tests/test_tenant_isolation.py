from apps.organizations.models import Membership, Organization

from .base import Role, TenantAPITestCase


class TenantIsolationTests(TenantAPITestCase):
    """
    Company A and company B live side by side. A user of one company must never
    see, change or even detect the data of the other.
    """

    def setUp(self):
        self.alice = self.make_user("alice@a.com")  # owner of A
        self.bob = self.make_user("bob@a.com")  # member of A
        self.carol = self.make_user("carol@b.com")  # owner of B
        self.dave = self.make_user("dave@b.com")  # member of B
        self.org_a = self.make_org("Company A", owner=self.alice)
        self.org_b = self.make_org("Company B", owner=self.carol)
        self.add_member(self.org_a, self.bob, Role.MEMBER)
        self.add_member(self.org_b, self.dave, Role.MEMBER)
        self.member_of_b = Membership.objects.get(organization=self.org_b, user=self.dave)

    def test_list_shows_only_own_company(self):
        self.act_as(self.alice)
        self.assertEqual([item["name"] for item in self.client.get(self.list_url()).data], ["Company A"])
        self.act_as(self.carol)
        self.assertEqual([item["name"] for item in self.client.get(self.list_url()).data], ["Company B"])

    def test_other_company_detail_is_invisible_and_untouchable(self):
        self.act_as(self.alice)
        url = self.detail_url(self.org_b.pk)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.patch(url, {"name": "Hacked"}, format="json").status_code, 404)
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.org_b.refresh_from_db()
        self.assertEqual(self.org_b.name, "Company B")

    def test_other_company_members_are_invisible(self):
        self.act_as(self.alice)
        self.assertEqual(self.client.get(self.members_url(self.org_b.pk)).status_code, 404)
        response = self.client.post(
            self.members_url(self.org_b.pk), {"email": "alice@a.com", "role": Role.OWNER}, format="json"
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Membership.objects.filter(organization=self.org_b, user=self.alice).exists())

    def test_membership_of_another_company_cannot_be_reached_through_my_own_url(self):
        # Alice owns A, so she passes the permission check for A's URL, but the
        # membership id belongs to B: it must be a 404 and must stay untouched.
        self.act_as(self.alice)
        url = self.member_url(self.org_a.pk, self.member_of_b.pk)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.patch(url, {"role": Role.OWNER}, format="json").status_code, 404)
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.member_of_b.refresh_from_db()
        self.assertEqual(self.member_of_b.role, Role.MEMBER)

    def test_foreign_and_non_existing_organizations_are_indistinguishable(self):
        self.act_as(self.alice)
        foreign = self.client.get(self.detail_url(self.org_b.pk))
        missing = self.client.get(self.detail_url(999999))
        self.assertEqual(foreign.status_code, missing.status_code)
        self.assertEqual(foreign.data, missing.data)

    def test_tenant_header_cannot_be_used_to_enter_another_company(self):
        self.act_as(self.alice)
        for value in (str(self.org_b.pk), self.org_b.slug):
            response = self.client.get(self.current_url(), HTTP_X_ORGANIZATION=value)
            self.assertEqual(response.status_code, 403)

    def test_header_tenant_is_the_one_the_user_asked_for(self):
        # a user in two companies switches tenant with the header
        self.add_member(self.org_b, self.alice, Role.MEMBER)
        self.act_as(self.alice)
        in_a = self.client.get(self.current_url(), HTTP_X_ORGANIZATION=str(self.org_a.pk))
        in_b = self.client.get(self.current_url(), HTTP_X_ORGANIZATION=str(self.org_b.pk))
        self.assertEqual((in_a.data["name"], in_a.data["my_role"]), ("Company A", Role.OWNER))
        self.assertEqual((in_b.data["name"], in_b.data["my_role"]), ("Company B", Role.MEMBER))

    def test_role_in_one_company_gives_no_power_in_another(self):
        # Alice is owner of A but only a plain member of B
        self.add_member(self.org_b, self.alice, Role.MEMBER)
        self.act_as(self.alice)
        self.assertEqual(
            self.client.patch(self.detail_url(self.org_b.pk), {"name": "X"}, format="json").status_code, 403
        )
        self.assertEqual(self.client.delete(self.detail_url(self.org_b.pk)).status_code, 403)
        self.assertEqual(
            self.client.post(self.members_url(self.org_b.pk), {"email": "bob@a.com"}, format="json").status_code,
            403,
        )
        self.assertEqual(Organization.objects.get(pk=self.org_b.pk).name, "Company B")

    def test_removing_a_user_from_one_company_keeps_the_other(self):
        self.add_member(self.org_b, self.bob, Role.MEMBER)
        membership_in_a = Membership.objects.get(organization=self.org_a, user=self.bob)
        self.act_as(self.alice)
        self.assertEqual(self.client.delete(self.member_url(self.org_a.pk, membership_in_a.pk)).status_code, 204)
        self.act_as(self.bob)
        self.assertEqual([item["name"] for item in self.client.get(self.list_url()).data], ["Company B"])

    def test_tenant_queryset_helpers(self):
        self.assertEqual(set(Organization.objects.for_user(self.alice)), {self.org_a})
        self.assertEqual(set(Organization.objects.for_user(self.dave)), {self.org_b})

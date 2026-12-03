from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.accounts.models import User
from apps.organizations.models import Membership, Organization

Role = Membership.Role


class OrganizationModelTests(TestCase):
    def test_slug_is_generated_from_name(self):
        organization = Organization.objects.create(name="Acme Corp")
        self.assertEqual(organization.slug, "acme-corp")

    def test_slug_is_unique_with_suffix(self):
        first = Organization.objects.create(name="Acme")
        second = Organization.objects.create(name="Acme")
        third = Organization.objects.create(name="Acme")
        self.assertEqual(first.slug, "acme")
        self.assertEqual(second.slug, "acme-2")
        self.assertEqual(third.slug, "acme-3")

    def test_slug_fallback_when_name_has_no_ascii_letters(self):
        organization = Organization.objects.create(name="شرکت")
        self.assertEqual(organization.slug, "org")

    def test_numeric_slug_is_never_used(self):
        # A purely numeric slug would be ambiguous with the organization id.
        organization = Organization.objects.create(name="2024")
        self.assertFalse(organization.slug.isdigit())

    def test_slug_does_not_change_on_rename(self):
        organization = Organization.objects.create(name="Acme")
        organization.name = "Renamed"
        organization.save()
        self.assertEqual(organization.slug, "acme")

    def test_str(self):
        self.assertEqual(str(Organization(name="Acme")), "Acme")


class MembershipModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="u@example.com", password="x")
        self.other = User.objects.create_user(email="o@example.com", password="x")
        self.org_a = Organization.objects.create(name="A")
        self.org_b = Organization.objects.create(name="B")

    def test_default_role_is_member(self):
        membership = Membership.objects.create(organization=self.org_a, user=self.user)
        self.assertEqual(membership.role, Role.MEMBER)

    def test_user_can_join_only_once_per_organization(self):
        Membership.objects.create(organization=self.org_a, user=self.user)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Membership.objects.create(organization=self.org_a, user=self.user)

    def test_user_can_belong_to_several_organizations(self):
        Membership.objects.create(organization=self.org_a, user=self.user)
        Membership.objects.create(organization=self.org_b, user=self.user)
        self.assertEqual(self.user.memberships.count(), 2)

    def test_role_helpers(self):
        owner = Membership(role=Role.OWNER)
        admin = Membership(role=Role.ADMIN)
        member = Membership(role=Role.MEMBER)
        self.assertTrue(owner.is_owner and owner.has_admin_rights)
        self.assertTrue(admin.has_admin_rights and not admin.is_owner)
        self.assertFalse(member.has_admin_rights or member.is_owner)

    def test_deleting_organization_deletes_memberships(self):
        Membership.objects.create(organization=self.org_a, user=self.user)
        self.org_a.delete()
        self.assertFalse(Membership.objects.filter(user=self.user).exists())
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_deleting_creator_keeps_organization(self):
        organization = Organization.objects.create(name="C", created_by=self.other)
        self.other.delete()
        organization.refresh_from_db()
        self.assertIsNone(organization.created_by)


class OrganizationQuerySetTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="u@example.com", password="x")
        self.mine = Organization.objects.create(name="Mine")
        self.inactive = Organization.objects.create(name="Inactive", is_active=False)
        self.foreign = Organization.objects.create(name="Foreign")
        Membership.objects.create(organization=self.mine, user=self.user)
        Membership.objects.create(organization=self.inactive, user=self.user)

    def test_for_user_returns_only_own_organizations(self):
        result = set(Organization.objects.for_user(self.user))
        self.assertEqual(result, {self.mine, self.inactive})

    def test_active_excludes_inactive(self):
        result = set(Organization.objects.active())
        self.assertEqual(result, {self.mine, self.foreign})

    def test_active_and_for_user_can_be_chained(self):
        result = list(Organization.objects.active().for_user(self.user))
        self.assertEqual(result, [self.mine])

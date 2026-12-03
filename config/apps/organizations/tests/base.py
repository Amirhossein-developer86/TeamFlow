from django.urls import reverse

from apps.accounts.tests.base import BaseAPITestCase
from apps.organizations.models import Membership, Organization

Role = Membership.Role


class TenantAPITestCase(BaseAPITestCase):
    """Helpers shared by the organizations tests."""

    def make_user(self, email):
        return self.create_user(email=email)

    def make_org(self, name="Acme", owner=None):
        """Create an organization; `owner` (if given) becomes its owner."""
        organization = Organization.objects.create(name=name)
        if owner is not None:
            Membership.objects.create(organization=organization, user=owner, role=Role.OWNER)
        return organization

    def add_member(self, organization, user, role=Role.MEMBER):
        return Membership.objects.create(organization=organization, user=user, role=role)

    def act_as(self, user):
        """Authenticate the test client as `user` (None = anonymous)."""
        self.client.force_authenticate(user=user)

    # URL helpers
    @staticmethod
    def list_url():
        return reverse("organizations:organization-list")

    @staticmethod
    def detail_url(organization_id):
        return reverse("organizations:organization-detail", args=[organization_id])

    @staticmethod
    def current_url():
        return reverse("organizations:organization-current")

    @staticmethod
    def members_url(organization_id):
        return reverse("organizations:member-list", args=[organization_id])

    @staticmethod
    def member_url(organization_id, membership_id):
        return reverse("organizations:member-detail", args=[organization_id, membership_id])

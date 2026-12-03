from django.urls import reverse

from apps.organizations.tests.base import Role as OrgRole
from apps.organizations.tests.base import TenantAPITestCase
from apps.teams.models import Team, TeamMembership

TeamRole = TeamMembership.Role


class TeamAPITestCase(TenantAPITestCase):
    """Helpers shared by the teams tests (on top of the organizations helpers)."""

    def make_team(self, organization, name="Backend", owner=None):
        team = Team.objects.create(organization=organization, name=name)
        if owner is not None:
            TeamMembership.objects.create(team=team, user=owner, role=TeamRole.OWNER)
        return team

    def add_team_member(self, team, user, role=TeamRole.MEMBER):
        return TeamMembership.objects.create(team=team, user=user, role=role)

    def call(self, method, url, organization, data=None):
        """API call inside the tenant `organization` (X-Organization header)."""
        extra = {"HTTP_X_ORGANIZATION": str(organization.pk)}
        if method in ("post", "patch", "put"):
            return getattr(self.client, method)(url, data or {}, format="json", **extra)
        return getattr(self.client, method)(url, **extra)

    # URL helpers
    @staticmethod
    def teams_url():
        return reverse("teams:team-list")

    @staticmethod
    def team_url(team_id):
        return reverse("teams:team-detail", args=[team_id])

    @staticmethod
    def team_members_url(team_id):
        return reverse("teams:member-list", args=[team_id])

    @staticmethod
    def team_member_url(team_id, membership_id):
        return reverse("teams:member-detail", args=[team_id, membership_id])


class CompanyTestCase(TeamAPITestCase):
    """
    Organization "Acme" with:

    * org_owner / org_admin  - owner and admin of the *organization*
    * t_owner, t_admin, t_member, t_viewer - organization members with that role in team "Backend"
    * plain  - organization member who is in no team
    * outsider - not in the organization at all
    """

    def setUp(self):
        self.org = self.make_org("Acme")
        self.org_owner = self.make_user("org-owner@acme.com")
        self.org_admin = self.make_user("org-admin@acme.com")
        self.t_owner = self.make_user("t-owner@acme.com")
        self.t_admin = self.make_user("t-admin@acme.com")
        self.t_member = self.make_user("t-member@acme.com")
        self.t_viewer = self.make_user("t-viewer@acme.com")
        self.plain = self.make_user("plain@acme.com")
        self.outsider = self.make_user("outsider@elsewhere.com")

        self.add_member(self.org, self.org_owner, OrgRole.OWNER)
        self.add_member(self.org, self.org_admin, OrgRole.ADMIN)
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.plain):
            self.add_member(self.org, user, OrgRole.MEMBER)

        self.team = self.make_team(self.org, "Backend")
        self.m_owner = self.add_team_member(self.team, self.t_owner, TeamRole.OWNER)
        self.m_admin = self.add_team_member(self.team, self.t_admin, TeamRole.ADMIN)
        self.m_member = self.add_team_member(self.team, self.t_member, TeamRole.MEMBER)
        self.m_viewer = self.add_team_member(self.team, self.t_viewer, TeamRole.VIEWER)

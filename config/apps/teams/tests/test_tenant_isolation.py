from apps.organizations.models import Membership as OrgMembership
from apps.teams.models import Team, TeamMembership

from .base import OrgRole, TeamAPITestCase, TeamRole


class TeamTenantIsolationTests(TeamAPITestCase):
    """
    Company A and company B each have their own teams. Nothing of one company
    must be visible or reachable from the other one.
    """

    def setUp(self):
        self.org_a = self.make_org("Company A")
        self.org_b = self.make_org("Company B")
        self.alice = self.make_user("alice@a.com")  # admin of A
        self.bob = self.make_user("bob@a.com")  # member of A, owner of team A1
        self.carol = self.make_user("carol@b.com")  # admin of B
        self.dave = self.make_user("dave@b.com")  # member of B, owner of team B1
        self.add_member(self.org_a, self.alice, OrgRole.ADMIN)
        self.add_member(self.org_a, self.bob, OrgRole.MEMBER)
        self.add_member(self.org_b, self.carol, OrgRole.ADMIN)
        self.add_member(self.org_b, self.dave, OrgRole.MEMBER)
        self.team_a = self.make_team(self.org_a, "Backend", owner=self.bob)
        self.team_b = self.make_team(self.org_b, "Backend", owner=self.dave)
        self.m_dave = TeamMembership.objects.get(team=self.team_b, user=self.dave)

    def test_lists_contain_only_the_teams_of_the_tenant(self):
        self.make_team(self.org_a, "A-only")
        self.make_team(self.org_b, "B-only")
        self.act_as(self.alice)
        names = {item["name"] for item in self.call("get", self.teams_url(), self.org_a).data}
        self.assertEqual(names, {"Backend", "A-only"})
        self.act_as(self.carol)
        names = {item["name"] for item in self.call("get", self.teams_url(), self.org_b).data}
        self.assertEqual(names, {"Backend", "B-only"})

    def test_tenant_header_of_another_company_is_refused(self):
        self.act_as(self.alice)
        self.assertEqual(self.call("get", self.teams_url(), self.org_b).status_code, 403)
        self.assertEqual(self.call("post", self.teams_url(), self.org_b, {"name": "Evil"}).status_code, 403)
        self.assertFalse(Team.objects.filter(name="Evil").exists())

    def test_team_of_another_company_cannot_be_reached_with_my_own_header(self):
        # Alice is the strongest user of A, but team B1 does not exist for her
        self.act_as(self.alice)
        for url in (
            self.team_url(self.team_b.pk),
            self.team_members_url(self.team_b.pk),
            self.team_member_url(self.team_b.pk, self.m_dave.pk),
        ):
            self.assertEqual(self.call("get", url, self.org_a).status_code, 404, url)
        self.assertEqual(self.call("patch", self.team_url(self.team_b.pk), self.org_a, {"name": "X"}).status_code, 404)
        self.assertEqual(self.call("delete", self.team_url(self.team_b.pk), self.org_a).status_code, 404)
        self.team_b.refresh_from_db()
        self.assertEqual(self.team_b.name, "Backend")

    def test_foreign_and_non_existing_teams_are_indistinguishable(self):
        self.act_as(self.alice)
        foreign = self.call("get", self.team_url(self.team_b.pk), self.org_a)
        missing = self.call("get", self.team_url(999999), self.org_a)
        self.assertEqual(foreign.status_code, missing.status_code)
        self.assertEqual(foreign.data, missing.data)

    def test_membership_of_another_team_cannot_be_reached_through_my_team(self):
        # Alice passes every check for team A1, but the membership id belongs to team B1
        self.act_as(self.alice)
        url = self.team_member_url(self.team_a.pk, self.m_dave.pk)
        self.assertEqual(self.call("get", url, self.org_a).status_code, 404)
        self.assertEqual(self.call("patch", url, self.org_a, {"role": "viewer"}).status_code, 404)
        self.assertEqual(self.call("delete", url, self.org_a).status_code, 404)
        self.m_dave.refresh_from_db()
        self.assertEqual(self.m_dave.role, TeamRole.OWNER)

    def test_membership_of_another_team_in_the_same_company_is_also_unreachable(self):
        second = self.make_team(self.org_a, "Frontend", owner=self.alice)
        other_membership = TeamMembership.objects.get(team=second, user=self.alice)
        self.act_as(self.bob)  # owner of team A1 only
        url = self.team_member_url(self.team_a.pk, other_membership.pk)
        self.assertEqual(self.call("delete", url, self.org_a).status_code, 404)
        self.assertTrue(TeamMembership.objects.filter(pk=other_membership.pk).exists())

    def test_cannot_add_a_user_of_another_company_to_my_team(self):
        self.act_as(self.bob)
        response = self.call("post", self.team_members_url(self.team_a.pk), self.org_a, {"email": "dave@b.com"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(TeamMembership.objects.filter(team=self.team_a, user=self.dave).exists())

    def test_power_in_one_company_gives_nothing_in_the_other(self):
        # Alice: admin of A, plain member of B (in no team there)
        self.add_member(self.org_b, self.alice, OrgRole.MEMBER)
        self.act_as(self.alice)
        self.assertEqual(self.call("get", self.teams_url(), self.org_b).data, [])
        self.assertEqual(self.call("post", self.teams_url(), self.org_b, {"name": "New"}).status_code, 403)
        self.assertEqual(self.call("get", self.team_url(self.team_b.pk), self.org_b).status_code, 404)
        self.assertEqual(self.call("delete", self.team_url(self.team_b.pk), self.org_b).status_code, 404)

    def test_header_switches_the_tenant_for_a_user_in_two_companies(self):
        self.add_member(self.org_b, self.alice, OrgRole.MEMBER)
        self.add_team_member(self.team_b, self.alice, TeamRole.VIEWER)
        self.act_as(self.alice)
        in_a = self.call("get", self.team_url(self.team_a.pk), self.org_a)
        self.assertEqual(in_a.status_code, 200)
        self.assertIsNone(in_a.data["my_role"])  # admin of A, not in the team
        in_b = self.call("get", self.team_url(self.team_b.pk), self.org_b)
        self.assertEqual(in_b.data["my_role"], TeamRole.VIEWER)
        # and team A1 does not exist inside tenant B
        self.assertEqual(self.call("get", self.team_url(self.team_a.pk), self.org_b).status_code, 404)

    def test_same_team_name_in_two_companies_does_not_clash(self):
        self.act_as(self.alice)
        self.assertEqual(self.call("post", self.teams_url(), self.org_a, {"name": "Platform"}).status_code, 201)
        self.act_as(self.carol)
        self.assertEqual(self.call("post", self.teams_url(), self.org_b, {"name": "Platform"}).status_code, 201)

    def test_for_organization_helper(self):
        self.assertEqual(list(Team.objects.for_organization(self.org_a)), [self.team_a])
        self.assertEqual(list(Team.objects.for_organization(self.org_b)), [self.team_b])


class LeavingTheOrganizationTests(TeamAPITestCase):
    """Removing someone from the organization (organizations API) also removes their team roles."""

    def setUp(self):
        self.org = self.make_org("Acme")
        self.owner = self.make_user("owner@acme.com")
        self.worker = self.make_user("worker@acme.com")
        self.add_member(self.org, self.owner, OrgRole.OWNER)
        self.worker_org_membership = self.add_member(self.org, self.worker, OrgRole.MEMBER)
        self.team = self.make_team(self.org, "Backend", owner=self.owner)
        self.add_team_member(self.team, self.worker, TeamRole.ADMIN)

    def test_team_roles_are_removed_and_do_not_come_back(self):
        self.act_as(self.owner)
        url = self.member_url(self.org.pk, self.worker_org_membership.pk)
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertFalse(TeamMembership.objects.filter(team=self.team, user=self.worker).exists())

        # added to the organization again later: no old team role
        self.add_member(self.org, self.worker, OrgRole.MEMBER)
        self.act_as(self.worker)
        self.assertEqual(self.call("get", self.teams_url(), self.org).data, [])

    def test_leaving_the_organization_yourself_removes_team_roles(self):
        self.act_as(self.worker)
        url = self.member_url(self.org.pk, self.worker_org_membership.pk)
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(TeamMembership.objects.filter(team=self.team).count(), 1)

    def test_deleting_the_organization_deletes_its_teams(self):
        self.act_as(self.owner)
        self.assertEqual(self.client.delete(self.detail_url(self.org.pk)).status_code, 204)
        self.assertFalse(Team.objects.filter(pk=self.team.pk).exists())
        self.assertTrue(OrgMembership.objects.filter(user=self.worker).count() == 0)

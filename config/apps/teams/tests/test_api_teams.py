from apps.organizations.models import Membership as OrgMembership
from apps.teams.models import Team, TeamMembership

from .base import CompanyTestCase, TeamRole


class TeamCreateTests(CompanyTestCase):
    def test_requires_authentication(self):
        self.act_as(None)
        response = self.call("post", self.teams_url(), self.org, {"name": "New"})
        self.assertEqual(response.status_code, 401)

    def test_requires_the_tenant_header(self):
        self.act_as(self.org_admin)
        response = self.client.post(self.teams_url(), {"name": "New"}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_user_outside_the_organization_is_denied(self):
        self.act_as(self.outsider)
        response = self.call("post", self.teams_url(), self.org, {"name": "New"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Team.objects.filter(name="New").exists())

    def test_organization_admin_creates_team_and_becomes_its_owner(self):
        self.act_as(self.org_admin)
        response = self.call("post", self.teams_url(), self.org, {"name": "Frontend", "description": "UI"})
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["name"], "Frontend")
        self.assertEqual(response.data["my_role"], TeamRole.OWNER)
        self.assertEqual(response.data["members_count"], 1)
        self.assertEqual(response.data["created_by"], self.org_admin.pk)
        team = Team.objects.get(pk=response.data["id"])
        self.assertEqual(team.organization, self.org)
        membership = TeamMembership.objects.get(team=team, user=self.org_admin)
        self.assertEqual(membership.role, TeamRole.OWNER)

    def test_organization_owner_can_create(self):
        self.act_as(self.org_owner)
        response = self.call("post", self.teams_url(), self.org, {"name": "Frontend"})
        self.assertEqual(response.status_code, 201)

    def test_normal_members_cannot_create_even_if_team_owner(self):
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.plain):
            self.act_as(user)
            response = self.call("post", self.teams_url(), self.org, {"name": "Sneaky"})
            self.assertEqual(response.status_code, 403, user.email)
        self.assertFalse(Team.objects.filter(name="Sneaky").exists())

    def test_name_is_required(self):
        self.act_as(self.org_admin)
        self.assertEqual(self.call("post", self.teams_url(), self.org, {}).status_code, 400)
        self.assertEqual(self.call("post", self.teams_url(), self.org, {"name": "  "}).status_code, 400)

    def test_name_is_unique_in_the_organization_ignoring_case(self):
        self.act_as(self.org_admin)
        response = self.call("post", self.teams_url(), self.org, {"name": " backend "})
        self.assertEqual(response.status_code, 400)
        self.assertIn("name", response.data)

    def test_same_name_is_fine_in_another_organization(self):
        other_org = self.make_org("Other")
        self.add_member(other_org, self.org_admin, role="admin")
        self.make_team(other_org, "Platform")
        self.act_as(self.org_admin)
        response = self.call("post", self.teams_url(), other_org, {"name": "Backend"})
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Team.objects.filter(name="Backend").count(), 2)

    def test_organization_cannot_be_chosen_in_the_body(self):
        other_org = self.make_org("Other")
        self.act_as(self.org_admin)
        response = self.call(
            "post", self.teams_url(), self.org, {"name": "Frontend", "organization": other_org.pk}
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Team.objects.get(pk=response.data["id"]).organization, self.org)


class TeamListTests(CompanyTestCase):
    def setUp(self):
        super().setUp()
        self.frontend = self.make_team(self.org, "Frontend")
        self.add_team_member(self.frontend, self.t_member, TeamRole.VIEWER)

    def names(self, user):
        self.act_as(user)
        response = self.call("get", self.teams_url(), self.org)
        self.assertEqual(response.status_code, 200, response.data)
        return {item["name"]: item for item in response.data}

    def test_requires_authentication(self):
        self.act_as(None)
        self.assertEqual(self.call("get", self.teams_url(), self.org).status_code, 401)

    def test_organization_admins_see_every_team(self):
        for user in (self.org_owner, self.org_admin):
            self.assertEqual(set(self.names(user)), {"Backend", "Frontend"})

    def test_members_see_only_their_teams_with_their_role(self):
        teams = self.names(self.t_member)
        self.assertEqual(set(teams), {"Backend", "Frontend"})
        self.assertEqual(teams["Backend"]["my_role"], TeamRole.MEMBER)
        self.assertEqual(teams["Frontend"]["my_role"], TeamRole.VIEWER)

        teams = self.names(self.t_owner)
        self.assertEqual(set(teams), {"Backend"})
        self.assertEqual(teams["Backend"]["my_role"], TeamRole.OWNER)

    def test_organization_member_without_team_sees_nothing(self):
        self.assertEqual(self.names(self.plain), {})

    def test_my_role_is_null_for_an_organization_admin_outside_the_team(self):
        self.assertIsNone(self.names(self.org_admin)["Backend"]["my_role"])

    def test_members_count(self):
        teams = self.names(self.org_admin)
        self.assertEqual(teams["Backend"]["members_count"], 4)
        self.assertEqual(teams["Frontend"]["members_count"], 1)

    def test_teams_of_other_organizations_are_never_listed(self):
        other_org = self.make_org("Other")
        self.make_team(other_org, "Secret")
        self.assertNotIn("Secret", self.names(self.org_owner))

    def test_user_outside_the_organization_is_denied(self):
        self.act_as(self.outsider)
        self.assertEqual(self.call("get", self.teams_url(), self.org).status_code, 403)


class TeamDetailTests(CompanyTestCase):
    def setUp(self):
        super().setUp()
        self.url = self.team_url(self.team.pk)

    def test_requires_authentication(self):
        self.act_as(None)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 401)

    def test_every_team_member_can_read(self):
        for user, role in (
            (self.t_owner, TeamRole.OWNER),
            (self.t_admin, TeamRole.ADMIN),
            (self.t_member, TeamRole.MEMBER),
            (self.t_viewer, TeamRole.VIEWER),
        ):
            self.act_as(user)
            response = self.call("get", self.url, self.org)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["name"], "Backend")
            self.assertEqual(response.data["my_role"], role)

    def test_organization_admin_can_read_any_team(self):
        self.act_as(self.org_admin)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 200)

    def test_organization_member_outside_the_team_gets_404(self):
        self.act_as(self.plain)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 404)

    def test_user_outside_the_organization_is_denied(self):
        self.act_as(self.outsider)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 403)

    def test_unknown_team_gets_404(self):
        self.act_as(self.org_admin)
        self.assertEqual(self.call("get", self.team_url(999999), self.org).status_code, 404)

    def test_huge_id_gets_404(self):
        self.act_as(self.org_admin)
        response = self.call("get", f"/api/v1/teams/{10**30}/", self.org)
        self.assertEqual(response.status_code, 404)

    def test_team_of_another_organization_gets_404(self):
        other_org = self.make_org("Other")
        other_team = self.make_team(other_org, "Secret")
        self.act_as(self.org_owner)
        self.assertEqual(self.call("get", self.team_url(other_team.pk), self.org).status_code, 404)


class TeamUpdateTests(CompanyTestCase):
    def setUp(self):
        super().setUp()
        self.url = self.team_url(self.team.pk)

    def test_owner_and_admin_of_the_team_can_update(self):
        for user, name in ((self.t_owner, "By owner"), (self.t_admin, "By admin")):
            self.act_as(user)
            response = self.call("patch", self.url, self.org, {"name": name, "description": "d"})
            self.assertEqual(response.status_code, 200, response.data)
            self.team.refresh_from_db()
            self.assertEqual((self.team.name, self.team.description), (name, "d"))

    def test_organization_admin_can_update(self):
        self.act_as(self.org_admin)
        self.assertEqual(self.call("patch", self.url, self.org, {"name": "Renamed"}).status_code, 200)

    def test_member_and_viewer_cannot_update(self):
        for user in (self.t_member, self.t_viewer):
            self.act_as(user)
            self.assertEqual(self.call("patch", self.url, self.org, {"name": "Hacked"}).status_code, 403)
        self.team.refresh_from_db()
        self.assertEqual(self.team.name, "Backend")

    def test_organization_member_outside_the_team_gets_404(self):
        self.act_as(self.plain)
        self.assertEqual(self.call("patch", self.url, self.org, {"name": "Hacked"}).status_code, 404)

    def test_cannot_rename_to_an_existing_name(self):
        self.make_team(self.org, "Frontend")
        self.act_as(self.t_owner)
        response = self.call("patch", self.url, self.org, {"name": "frontend"})
        self.assertEqual(response.status_code, 400)

    def test_keeping_the_own_name_is_fine(self):
        self.act_as(self.t_owner)
        response = self.call("patch", self.url, self.org, {"name": "Backend", "description": "x"})
        self.assertEqual(response.status_code, 200, response.data)

    def test_put_is_not_allowed(self):
        self.act_as(self.t_owner)
        self.assertEqual(self.call("put", self.url, self.org, {"name": "X"}).status_code, 405)


class TeamDeleteTests(CompanyTestCase):
    def setUp(self):
        super().setUp()
        self.url = self.team_url(self.team.pk)

    def test_team_owner_can_delete(self):
        self.act_as(self.t_owner)
        self.assertEqual(self.call("delete", self.url, self.org).status_code, 204)
        self.assertFalse(Team.objects.filter(pk=self.team.pk).exists())
        self.assertFalse(TeamMembership.objects.filter(team_id=self.team.pk).exists())

    def test_organization_admin_can_delete(self):
        self.act_as(self.org_admin)
        self.assertEqual(self.call("delete", self.url, self.org).status_code, 204)

    def test_deleting_a_team_keeps_users_and_organization_memberships(self):
        self.act_as(self.t_owner)
        self.call("delete", self.url, self.org)
        self.assertTrue(OrgMembership.objects.filter(organization=self.org, user=self.t_member).exists())

    def test_team_admin_member_and_viewer_cannot_delete(self):
        for user in (self.t_admin, self.t_member, self.t_viewer):
            self.act_as(user)
            self.assertEqual(self.call("delete", self.url, self.org).status_code, 403)
        self.assertTrue(Team.objects.filter(pk=self.team.pk).exists())

    def test_organization_member_outside_the_team_gets_404(self):
        self.act_as(self.plain)
        self.assertEqual(self.call("delete", self.url, self.org).status_code, 404)
        self.assertTrue(Team.objects.filter(pk=self.team.pk).exists())


class TeamQueryParamsTests(CompanyTestCase):
    """Search, ordering and pagination of the team list and of the members of a team."""

    def setUp(self):
        super().setUp()
        self.make_team(self.org, "Design", owner=self.t_owner)
        self.make_team(self.org, "Ops", owner=self.t_owner)
        self.act_as(self.org_admin)

    def get(self, query="", url=None):
        return self.call("get", (url or self.teams_url()) + query, self.org)

    def names(self, query=""):
        return [team["name"] for team in self.get(query).data]

    def test_ordered_by_name_by_default(self):
        self.assertEqual(self.names(), ["Backend", "Design", "Ops"])

    def test_ordering_and_search(self):
        self.assertEqual(self.names("?ordering=-name"), ["Ops", "Design", "Backend"])
        self.assertEqual(self.names("?q=des"), ["Design"])
        self.assertEqual(self.get("?ordering=secret").status_code, 400)

    def test_pagination(self):
        self.assertIsInstance(self.get().data, list)
        page = self.get("?limit=2").data
        self.assertEqual((page["count"], [t["name"] for t in page["results"]]), (3, ["Backend", "Design"]))

    def test_the_members_are_paginated_too(self):
        url = self.team_members_url(self.team.pk)
        self.assertEqual(len(self.get(url=url).data), 4)
        page = self.get("?limit=3", url=url).data
        self.assertEqual((page["count"], len(page["results"])), (4, 3))

from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.teams.models import TeamMembership

from .base import CompanyTestCase, TeamRole


class MemberListTests(CompanyTestCase):
    def setUp(self):
        super().setUp()
        self.url = self.team_members_url(self.team.pk)

    def test_requires_authentication(self):
        self.act_as(None)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 401)

    def test_every_team_member_and_organization_admin_can_list(self):
        for user in (self.t_owner, self.t_admin, self.t_member, self.t_viewer, self.org_admin):
            self.act_as(user)
            response = self.call("get", self.url, self.org)
            self.assertEqual(response.status_code, 200, user.email)
            self.assertEqual(
                {item["user"]["email"]: item["role"] for item in response.data},
                {
                    "t-owner@acme.com": TeamRole.OWNER,
                    "t-admin@acme.com": TeamRole.ADMIN,
                    "t-member@acme.com": TeamRole.MEMBER,
                    "t-viewer@acme.com": TeamRole.VIEWER,
                },
            )

    def test_user_data_is_limited(self):
        self.act_as(self.t_viewer)
        user_data = self.call("get", self.url, self.org).data[0]["user"]
        self.assertEqual(set(user_data), {"id", "email", "first_name", "last_name"})

    def test_organization_member_outside_the_team_gets_404(self):
        self.act_as(self.plain)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 404)

    def test_user_outside_the_organization_is_denied(self):
        self.act_as(self.outsider)
        self.assertEqual(self.call("get", self.url, self.org).status_code, 403)

    def test_unknown_team_gets_404(self):
        self.act_as(self.org_admin)
        self.assertEqual(self.call("get", self.team_members_url(999999), self.org).status_code, 404)

    def test_number_of_queries_does_not_grow_with_the_number_of_members(self):
        self.act_as(self.t_member)
        with CaptureQueriesContext(connection) as small:
            self.assertEqual(self.call("get", self.url, self.org).status_code, 200)
        for index in range(6):
            user = self.make_user(f"extra{index}@acme.com")
            self.add_member(self.org, user)
            self.add_team_member(self.team, user)
        with CaptureQueriesContext(connection) as large:
            response = self.call("get", self.url, self.org)
        self.assertEqual(len(response.data), 10)
        self.assertEqual(len(small), len(large))


class AddMemberTests(CompanyTestCase):
    def setUp(self):
        super().setUp()
        self.url = self.team_members_url(self.team.pk)
        self.newcomer = self.make_user("new@acme.com")
        self.add_member(self.org, self.newcomer)  # organization member, not in the team yet

    def add(self, user, data):
        self.act_as(user)
        return self.call("post", self.url, self.org, data)

    def newcomer_in_team(self):
        return TeamMembership.objects.filter(team=self.team, user=self.newcomer).first()

    def test_owner_can_add_with_any_role(self):
        for role in (TeamRole.VIEWER, TeamRole.MEMBER, TeamRole.ADMIN, TeamRole.OWNER):
            TeamMembership.objects.filter(team=self.team, user=self.newcomer).delete()
            response = self.add(self.t_owner, {"email": "new@acme.com", "role": role})
            self.assertEqual(response.status_code, 201, response.data)
            self.assertEqual(response.data["role"], role)
            self.assertEqual(self.newcomer_in_team().role, role)

    def test_default_role_is_member(self):
        response = self.add(self.t_owner, {"email": "new@acme.com"})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["role"], TeamRole.MEMBER)
        self.assertEqual(response.data["user"]["email"], "new@acme.com")

    def test_team_admin_can_add_members_and_viewers(self):
        self.assertEqual(self.add(self.t_admin, {"email": "new@acme.com", "role": "viewer"}).status_code, 201)

    def test_team_admin_cannot_add_admins_or_owners(self):
        for role in (TeamRole.ADMIN, TeamRole.OWNER):
            response = self.add(self.t_admin, {"email": "new@acme.com", "role": role})
            self.assertEqual(response.status_code, 403)
        self.assertIsNone(self.newcomer_in_team())

    def test_organization_admin_can_add_with_any_role(self):
        response = self.add(self.org_admin, {"email": "new@acme.com", "role": TeamRole.OWNER})
        self.assertEqual(response.status_code, 201, response.data)

    def test_member_and_viewer_cannot_add(self):
        for user in (self.t_member, self.t_viewer):
            self.assertEqual(self.add(user, {"email": "new@acme.com"}).status_code, 403)
        self.assertIsNone(self.newcomer_in_team())

    def test_organization_member_outside_the_team_gets_404(self):
        self.assertEqual(self.add(self.plain, {"email": "new@acme.com"}).status_code, 404)
        self.assertIsNone(self.newcomer_in_team())

    def test_email_is_case_insensitive(self):
        self.assertEqual(self.add(self.t_owner, {"email": "  NEW@Acme.com "}).status_code, 201)

    def test_user_must_belong_to_the_organization(self):
        # exists, but is not a member of Acme
        response = self.add(self.t_owner, {"email": "outsider@elsewhere.com"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.data)
        self.assertFalse(TeamMembership.objects.filter(user=self.outsider).exists())

    def test_unknown_email_and_foreign_user_give_the_same_error(self):
        foreign = self.add(self.t_owner, {"email": "outsider@elsewhere.com"})
        missing = self.add(self.t_owner, {"email": "nobody@nowhere.com"})
        self.assertEqual(foreign.status_code, missing.status_code)
        self.assertEqual(foreign.data, missing.data)

    def test_inactive_user_cannot_be_added(self):
        self.newcomer.is_active = False
        self.newcomer.save()
        self.assertEqual(self.add(self.t_owner, {"email": "new@acme.com"}).status_code, 400)

    def test_already_in_the_team(self):
        response = self.add(self.t_owner, {"email": "t-member@acme.com"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(TeamMembership.objects.filter(team=self.team).count(), 4)

    def test_invalid_role(self):
        self.assertEqual(self.add(self.t_owner, {"email": "new@acme.com", "role": "king"}).status_code, 400)

    def test_email_is_required(self):
        self.assertEqual(self.add(self.t_owner, {}).status_code, 400)

    def test_same_user_can_be_in_several_teams(self):
        other_team = self.make_team(self.org, "Frontend", owner=self.t_owner)
        self.add(self.t_owner, {"email": "new@acme.com"})
        self.act_as(self.t_owner)
        response = self.call("post", self.team_members_url(other_team.pk), self.org, {"email": "new@acme.com"})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(TeamMembership.objects.filter(user=self.newcomer).count(), 2)


class MemberDetailTests(CompanyTestCase):
    def test_team_member_can_read_a_membership(self):
        self.act_as(self.t_viewer)
        response = self.call("get", self.team_member_url(self.team.pk, self.m_owner.pk), self.org)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["role"], TeamRole.OWNER)
        self.assertEqual(response.data["user"]["email"], "t-owner@acme.com")

    def test_organization_member_outside_the_team_gets_404(self):
        self.act_as(self.plain)
        response = self.call("get", self.team_member_url(self.team.pk, self.m_owner.pk), self.org)
        self.assertEqual(response.status_code, 404)

    def test_unknown_membership_gets_404(self):
        self.act_as(self.t_owner)
        self.assertEqual(self.call("get", self.team_member_url(self.team.pk, 999999), self.org).status_code, 404)


class ChangeRoleTests(CompanyTestCase):
    def patch_role(self, user, membership, role):
        self.act_as(user)
        url = self.team_member_url(self.team.pk, membership.pk)
        return self.call("patch", url, self.org, {"role": role})

    def test_team_owner_can_change_roles(self):
        response = self.patch_role(self.t_owner, self.m_member, TeamRole.ADMIN)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["role"], TeamRole.ADMIN)
        self.m_member.refresh_from_db()
        self.assertEqual(self.m_member.role, TeamRole.ADMIN)

    def test_every_role_can_be_assigned_by_the_owner(self):
        for role in (TeamRole.VIEWER, TeamRole.MEMBER, TeamRole.ADMIN, TeamRole.OWNER):
            self.assertEqual(self.patch_role(self.t_owner, self.m_viewer, role).status_code, 200)

    def test_organization_admin_can_change_roles(self):
        self.assertEqual(self.patch_role(self.org_admin, self.m_member, TeamRole.VIEWER).status_code, 200)

    def test_team_admin_member_and_viewer_cannot_change_roles(self):
        for user in (self.t_admin, self.t_member, self.t_viewer):
            self.assertEqual(self.patch_role(user, self.m_member, TeamRole.OWNER).status_code, 403)
        self.m_member.refresh_from_db()
        self.assertEqual(self.m_member.role, TeamRole.MEMBER)

    def test_member_cannot_promote_themselves(self):
        self.assertEqual(self.patch_role(self.t_member, self.m_member, TeamRole.OWNER).status_code, 403)

    def test_organization_member_outside_the_team_gets_404(self):
        self.assertEqual(self.patch_role(self.plain, self.m_member, TeamRole.ADMIN).status_code, 404)

    def test_invalid_role(self):
        self.assertEqual(self.patch_role(self.t_owner, self.m_member, "king").status_code, 400)
        self.act_as(self.t_owner)
        url = self.team_member_url(self.team.pk, self.m_member.pk)
        self.assertEqual(self.call("patch", url, self.org, {}).status_code, 400)

    def test_last_owner_cannot_be_demoted(self):
        response = self.patch_role(self.t_owner, self.m_owner, TeamRole.ADMIN)
        self.assertEqual(response.status_code, 400)
        self.m_owner.refresh_from_db()
        self.assertEqual(self.m_owner.role, TeamRole.OWNER)

    def test_owner_can_step_down_when_there_is_another_owner(self):
        self.patch_role(self.t_owner, self.m_admin, TeamRole.OWNER)
        response = self.patch_role(self.t_owner, self.m_owner, TeamRole.MEMBER)
        self.assertEqual(response.status_code, 200)

    def test_setting_the_same_role_is_fine(self):
        self.assertEqual(self.patch_role(self.t_owner, self.m_owner, TeamRole.OWNER).status_code, 200)

    def test_put_is_not_allowed(self):
        self.act_as(self.t_owner)
        url = self.team_member_url(self.team.pk, self.m_member.pk)
        self.assertEqual(self.call("put", url, self.org, {"role": "admin"}).status_code, 405)


class RemoveMemberTests(CompanyTestCase):
    def remove(self, user, membership):
        self.act_as(user)
        return self.call("delete", self.team_member_url(self.team.pk, membership.pk), self.org)

    def exists(self, membership):
        return TeamMembership.objects.filter(pk=membership.pk).exists()

    def test_owner_can_remove_anyone_but_the_last_owner(self):
        self.assertEqual(self.remove(self.t_owner, self.m_admin).status_code, 204)
        self.assertEqual(self.remove(self.t_owner, self.m_member).status_code, 204)
        self.assertEqual(self.remove(self.t_owner, self.m_viewer).status_code, 204)
        self.assertEqual(self.remove(self.t_owner, self.m_owner).status_code, 400)
        self.assertEqual(TeamMembership.objects.filter(team=self.team).count(), 1)

    def test_team_admin_can_remove_members_and_viewers(self):
        self.assertEqual(self.remove(self.t_admin, self.m_member).status_code, 204)
        self.assertEqual(self.remove(self.t_admin, self.m_viewer).status_code, 204)

    def test_team_admin_cannot_remove_owner_or_other_admins(self):
        other_admin = self.add_team_member(self.team, self.make_user("a2@acme.com"), TeamRole.ADMIN)
        self.assertEqual(self.remove(self.t_admin, self.m_owner).status_code, 403)
        self.assertEqual(self.remove(self.t_admin, other_admin).status_code, 403)
        self.assertTrue(self.exists(self.m_owner) and self.exists(other_admin))

    def test_organization_admin_can_remove_members(self):
        self.assertEqual(self.remove(self.org_admin, self.m_admin).status_code, 204)

    def test_member_and_viewer_cannot_remove_others(self):
        self.assertEqual(self.remove(self.t_member, self.m_viewer).status_code, 403)
        self.assertEqual(self.remove(self.t_viewer, self.m_member).status_code, 403)
        self.assertEqual(self.remove(self.t_member, self.m_owner).status_code, 403)
        self.assertTrue(self.exists(self.m_viewer) and self.exists(self.m_member))

    def test_everybody_can_leave(self):
        for user, membership in (
            (self.t_member, self.m_member),
            (self.t_viewer, self.m_viewer),
            (self.t_admin, self.m_admin),
        ):
            self.assertEqual(self.remove(user, membership).status_code, 204)
            self.assertFalse(self.exists(membership))

    def test_last_owner_cannot_leave(self):
        self.assertEqual(self.remove(self.t_owner, self.m_owner).status_code, 400)
        self.assertTrue(self.exists(self.m_owner))

    def test_owner_can_leave_when_there_is_another_owner(self):
        self.m_admin.role = TeamRole.OWNER
        self.m_admin.save()
        self.assertEqual(self.remove(self.t_owner, self.m_owner).status_code, 204)

    def test_organization_member_outside_the_team_gets_404(self):
        self.assertEqual(self.remove(self.plain, self.m_member).status_code, 404)
        self.assertTrue(self.exists(self.m_member))

    def test_removed_user_loses_access_to_the_team(self):
        self.remove(self.t_owner, self.m_member)
        self.act_as(self.t_member)
        self.assertEqual(self.call("get", self.team_url(self.team.pk), self.org).status_code, 404)
        self.assertEqual(self.call("get", self.teams_url(), self.org).data, [])

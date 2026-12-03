from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from rest_framework.exceptions import PermissionDenied
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from apps.teams.permissions import (
    ADMIN_MANAGEABLE_ROLES,
    TEAM_POLICY,
    TeamPolicyPermission,
    can,
    get_effective_role,
    get_policy_action,
)

from .base import CompanyTestCase, TeamRole


class PolicyTestCase(CompanyTestCase):
    def make_request(self, user, method="get", organization=None):
        factory = APIRequestFactory()
        django_request = getattr(factory, method)("/")
        django_request.organization = organization or self.org  # what TenantMiddleware sets
        request = Request(django_request)
        request.user = user
        return request

    @staticmethod
    def make_view(**policy_actions):
        return SimpleNamespace(kwargs={}, policy_actions=policy_actions)


class PolicyTableTests(PolicyTestCase):
    """The whole policy as a matrix: who (team role) may do what."""

    EXPECTED = {
        "team.view": {"owner", "admin", "member", "viewer"},
        "team.update": {"owner", "admin"},
        "team.delete": {"owner"},
        "member.view": {"owner", "admin", "member", "viewer"},
        "member.add": {"owner", "admin"},
        "member.change_role": {"owner"},
        "member.remove": {"owner", "admin"},
        "member.leave": {"owner", "admin", "member", "viewer"},
    }

    def test_policy_table_matches_the_agreed_rules(self):
        self.assertEqual({a: {str(r) for r in roles} for a, roles in TEAM_POLICY.items()}, self.EXPECTED)

    def test_can_follows_the_table_for_every_role(self):
        users = {
            "owner": self.t_owner,
            "admin": self.t_admin,
            "member": self.t_member,
            "viewer": self.t_viewer,
        }
        for role, user in users.items():
            request = self.make_request(user)
            # org membership is resolved by the permission class in real requests
            TeamPolicyPermission().has_permission(request, self.make_view(GET="team.view"))
            for action, allowed in self.EXPECTED.items():
                self.assertEqual(
                    can(request, self.team, action), role in allowed, f"{role} / {action}"
                )

    def test_unknown_action_is_denied(self):
        request = self.make_request(self.t_owner)
        self.assertFalse(can(request, self.team, "team.explode"))

    def test_admin_manageable_roles(self):
        self.assertEqual(set(ADMIN_MANAGEABLE_ROLES), {TeamRole.MEMBER, TeamRole.VIEWER})


class EffectiveRoleTests(PolicyTestCase):
    def test_team_role_is_used_for_normal_members(self):
        for user, role in (
            (self.t_owner, TeamRole.OWNER),
            (self.t_admin, TeamRole.ADMIN),
            (self.t_member, TeamRole.MEMBER),
            (self.t_viewer, TeamRole.VIEWER),
        ):
            self.assertEqual(get_effective_role(self.make_request(user), self.team), role)

    def test_organization_admins_act_as_owner_of_every_team(self):
        for user in (self.org_owner, self.org_admin):
            self.assertEqual(get_effective_role(self.make_request(user), self.team), TeamRole.OWNER)

    def test_organization_admin_who_is_a_viewer_still_acts_as_owner(self):
        self.add_team_member(self.team, self.org_admin, TeamRole.VIEWER)
        self.assertEqual(get_effective_role(self.make_request(self.org_admin), self.team), TeamRole.OWNER)

    def test_organization_member_outside_the_team_has_no_role(self):
        self.assertIsNone(get_effective_role(self.make_request(self.plain), self.team))

    def test_user_outside_the_organization_has_no_role(self):
        self.assertIsNone(get_effective_role(self.make_request(self.outsider), self.team))

    def test_role_in_another_organization_does_not_count(self):
        other_org = self.make_org("Other")
        other_team = self.make_team(other_org, "Backend")
        self.add_member(other_org, self.t_owner)
        # t_owner is only a plain member of "Other" and not in its team
        self.assertIsNone(get_effective_role(self.make_request(self.t_owner), other_team))

    def test_result_is_cached_per_request(self):
        request = self.make_request(self.t_member)
        get_effective_role(request, self.team)
        with self.assertNumQueries(0):
            self.assertEqual(get_effective_role(request, self.team), TeamRole.MEMBER)


class PolicyActionTests(PolicyTestCase):
    def test_action_comes_from_the_view(self):
        view = self.make_view(GET="team.view", PATCH="team.update")
        self.assertEqual(get_policy_action(view, self.make_request(self.t_owner, "get")), "team.view")
        self.assertEqual(get_policy_action(view, self.make_request(self.t_owner, "patch")), "team.update")

    def test_head_and_options_follow_get(self):
        view = self.make_view(GET="team.view")
        self.assertEqual(get_policy_action(view, self.make_request(self.t_owner, "head")), "team.view")
        self.assertEqual(get_policy_action(view, self.make_request(self.t_owner, "options")), "team.view")

    def test_unlisted_write_method_has_no_action(self):
        view = self.make_view(GET="team.view")
        self.assertIsNone(get_policy_action(view, self.make_request(self.t_owner, "delete")))


class HasPermissionTests(PolicyTestCase):
    def check(self, user, method, **policy_actions):
        request = self.make_request(user, method)
        return TeamPolicyPermission().has_permission(request, self.make_view(**policy_actions))

    def test_create_needs_an_organization_admin(self):
        self.assertTrue(self.check(self.org_owner, "post", POST="team.create"))
        self.assertTrue(self.check(self.org_admin, "post", POST="team.create"))
        for user in (self.t_owner, self.t_admin, self.plain):
            self.assertFalse(self.check(user, "post", POST="team.create"))

    def test_team_owner_is_not_enough_to_create_a_team(self):
        # being owner of a team gives no organization level power
        self.assertFalse(self.check(self.t_owner, "post", POST="team.create"))

    def test_every_organization_member_may_list(self):
        for user in (self.org_owner, self.t_viewer, self.plain):
            self.assertTrue(self.check(user, "get", GET="team.view"))

    def test_user_outside_the_organization_is_denied(self):
        with self.assertRaises(PermissionDenied):
            self.check(self.outsider, "get", GET="team.view")

    def test_missing_tenant_is_denied(self):
        request = self.make_request(self.t_owner)
        request._request.organization = None
        with self.assertRaises(PermissionDenied):
            TeamPolicyPermission().has_permission(request, self.make_view(GET="team.view"))

    def test_anonymous_user_is_rejected(self):
        self.assertFalse(self.check(AnonymousUser(), "get", GET="team.view"))

    def test_method_without_an_action_is_rejected(self):
        self.assertFalse(self.check(self.org_owner, "delete", GET="team.view"))


class HasObjectPermissionTests(PolicyTestCase):
    def check(self, user, method, obj, **policy_actions):
        request = self.make_request(user, method)
        view = self.make_view(**policy_actions)
        permission = TeamPolicyPermission()
        permission.has_permission(request, view)  # resolves the tenant like a real request
        return permission.has_object_permission(request, view, obj)

    def test_team_update_and_delete(self):
        actions = {"PATCH": "team.update", "DELETE": "team.delete"}
        self.assertTrue(self.check(self.t_owner, "patch", self.team, **actions))
        self.assertTrue(self.check(self.t_admin, "patch", self.team, **actions))
        self.assertFalse(self.check(self.t_member, "patch", self.team, **actions))
        self.assertFalse(self.check(self.t_viewer, "patch", self.team, **actions))
        self.assertTrue(self.check(self.t_owner, "delete", self.team, **actions))
        self.assertFalse(self.check(self.t_admin, "delete", self.team, **actions))

    def test_organization_admin_can_do_everything(self):
        actions = {"PATCH": "team.update", "DELETE": "team.delete"}
        self.assertTrue(self.check(self.org_admin, "patch", self.team, **actions))
        self.assertTrue(self.check(self.org_admin, "delete", self.team, **actions))

    def test_plain_organization_member_has_no_access_to_a_foreign_team(self):
        self.assertFalse(self.check(self.plain, "get", self.team, GET="team.view"))

    def test_team_of_another_tenant_is_always_denied(self):
        other_org = self.make_org("Other")
        other_team = self.make_team(other_org, "Backend")
        # org_owner is the strongest user of Acme but this team is not in Acme
        self.assertFalse(self.check(self.org_owner, "get", other_team, GET="team.view"))
        self.assertFalse(self.check(self.org_owner, "delete", other_team, DELETE="team.delete"))

    def test_membership_object_uses_the_team_of_the_membership(self):
        actions = {"GET": "member.view"}
        self.assertTrue(self.check(self.t_viewer, "get", self.m_owner, **actions))
        self.assertFalse(self.check(self.plain, "get", self.m_owner, **actions))

    def test_only_owner_changes_roles(self):
        actions = {"PATCH": "member.change_role"}
        self.assertTrue(self.check(self.t_owner, "patch", self.m_member, **actions))
        self.assertTrue(self.check(self.org_admin, "patch", self.m_member, **actions))
        self.assertFalse(self.check(self.t_admin, "patch", self.m_member, **actions))
        self.assertFalse(self.check(self.t_member, "patch", self.m_member, **actions))

    def test_owner_can_remove_everybody(self):
        actions = {"DELETE": "member.remove"}
        for target in (self.m_admin, self.m_member, self.m_viewer):
            self.assertTrue(self.check(self.t_owner, "delete", target, **actions))

    def test_admin_can_only_remove_members_and_viewers(self):
        actions = {"DELETE": "member.remove"}
        self.assertTrue(self.check(self.t_admin, "delete", self.m_member, **actions))
        self.assertTrue(self.check(self.t_admin, "delete", self.m_viewer, **actions))
        self.assertFalse(self.check(self.t_admin, "delete", self.m_owner, **actions))
        # an admin removing another admin is not allowed either
        other_admin = self.add_team_member(self.team, self.make_user("a2@acme.com"), TeamRole.ADMIN)
        self.assertFalse(self.check(self.t_admin, "delete", other_admin, **actions))

    def test_member_and_viewer_cannot_remove_others(self):
        actions = {"DELETE": "member.remove"}
        for user in (self.t_member, self.t_viewer):
            self.assertFalse(self.check(user, "delete", self.m_admin, **actions))
            self.assertFalse(self.check(user, "delete", self.m_viewer if user is self.t_member else self.m_member, **actions))

    def test_everybody_can_remove_themselves(self):
        actions = {"DELETE": "member.remove"}
        self.assertTrue(self.check(self.t_member, "delete", self.m_member, **actions))
        self.assertTrue(self.check(self.t_viewer, "delete", self.m_viewer, **actions))
        self.assertTrue(self.check(self.t_admin, "delete", self.m_admin, **actions))
        self.assertTrue(self.check(self.t_owner, "delete", self.m_owner, **actions))

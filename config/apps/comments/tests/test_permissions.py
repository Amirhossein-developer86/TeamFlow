from types import SimpleNamespace

from rest_framework.test import APIRequestFactory

from apps.projects.permissions import ProjectPolicyPermission, can, get_team

from .base import CommentAPITestCase, TeamRole


class CommentPolicyTests(CommentAPITestCase):
    def role_can(self, user, action):
        return can(SimpleNamespace(user=user, membership=None), self.team, action)

    def test_team_of_a_comment_is_the_team_of_its_project(self):
        self.assertEqual(get_team(self.make_comment()), self.team)

    def test_view_create_delete_follow_the_roles(self):
        matrix = {
            "comment.view": (True, True, True, True),
            "comment.create": (True, True, True, False),
            "comment.delete": (True, True, False, False),
            "comment.delete_own": (True, True, True, False),
            "comment.update_own": (True, True, True, False),
            "comment.update": (False, False, False, False),
        }
        users = (self.t_owner, self.t_admin, self.t_member, self.t_viewer)
        for action, expected in matrix.items():
            self.assertEqual(tuple(self.role_can(u, action) for u in users), expected, action)

    def test_users_outside_the_team_can_do_nothing(self):
        for user in (self.plain, self.outsider):
            for action in ("comment.view", "comment.create", "comment.delete", "comment.delete_own"):
                self.assertFalse(self.role_can(user, action), (user.email, action))


class CommentObjectPermissionTests(CommentAPITestCase):
    def check(self, user, method, comment, organization=None):
        request = APIRequestFactory().generic(method.upper(), "/")
        request.user = user
        request.tenant = organization or self.org
        request.membership = None
        view = SimpleNamespace(
            policy_actions={"GET": "comment.view", "PATCH": "comment.update", "DELETE": "comment.delete"}
        )
        return ProjectPolicyPermission().has_object_permission(request, view, comment)

    def test_only_the_author_edits(self):
        comment = self.make_comment(author=self.t_member)
        self.assertTrue(self.check(self.t_member, "patch", comment))
        for other in (self.t_owner, self.t_admin, self.org_owner, self.t_viewer):
            self.assertFalse(self.check(other, "patch", comment), other.email)

    def test_the_author_and_managers_delete(self):
        comment = self.make_comment(author=self.t_member)
        for allowed in (self.t_member, self.t_admin, self.t_owner, self.org_admin):
            self.assertTrue(self.check(allowed, "delete", comment), allowed.email)
        self.assertFalse(self.check(self.t_viewer, "delete", comment))

    def test_a_comment_of_another_tenant_is_never_allowed(self):
        self.make_other_company()
        for method in ("get", "patch", "delete"):
            self.assertFalse(self.check(self.b_owner, method, self.comment_b, organization=self.org), method)

    def test_a_member_who_lost_write_rights_cannot_delete_his_own_comment(self):
        comment = self.make_comment(author=self.t_viewer)
        self.assertFalse(self.check(self.t_viewer, "delete", comment))
        self.m_viewer.role = TeamRole.MEMBER
        self.m_viewer.save()
        self.assertTrue(self.check(self.t_viewer, "delete", comment))

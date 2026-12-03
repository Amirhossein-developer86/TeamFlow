from types import SimpleNamespace

from rest_framework.test import APIRequestFactory

from apps.projects.permissions import (
    PROJECT_POLICY,
    ProjectPolicyPermission,
    can,
    get_team,
)
from apps.tasks.models import Task

from .base import ProjectAPITestCase, TeamRole


class PolicyTableTests(ProjectAPITestCase):
    EXPECTED = {
        "project.view": {"owner", "admin", "member", "viewer"},
        "project.create": {"owner", "admin"},
        "project.update": {"owner", "admin"},
        "project.delete": {"owner"},
        "column.view": {"owner", "admin", "member", "viewer"},
        "column.manage": {"owner", "admin"},
        "task.view": {"owner", "admin", "member", "viewer"},
        "task.create": {"owner", "admin", "member"},
        "task.update": {"owner", "admin", "member"},
        "task.move": {"owner", "admin", "member"},
        "task.delete": {"owner", "admin"},
        "task.delete_own": {"owner", "admin", "member"},
        "label.view": {"owner", "admin", "member", "viewer"},
        "label.manage": {"owner", "admin", "member"},
        "comment.view": {"owner", "admin", "member", "viewer"},
        "comment.create": {"owner", "admin", "member"},
        "comment.update": set(),  # nobody edits somebody else's comment
        "comment.update_own": {"owner", "admin", "member"},
        "comment.delete": {"owner", "admin"},
        "comment.delete_own": {"owner", "admin", "member"},
        "attachment.view": {"owner", "admin", "member", "viewer"},
        "attachment.create": {"owner", "admin", "member"},
        "attachment.delete": {"owner", "admin"},
        "attachment.delete_own": {"owner", "admin", "member"},
    }

    def test_the_whole_table(self):
        self.assertEqual(
            {a: {str(r) for r in roles} for a, roles in PROJECT_POLICY.items()},
            self.EXPECTED,
        )

    def test_can_follows_the_table_for_every_role(self):
        request = APIRequestFactory().get("/")
        users = {
            "owner": self.t_owner,
            "admin": self.t_admin,
            "member": self.t_member,
            "viewer": self.t_viewer,
        }
        for role, user in users.items():
            for action, roles in self.EXPECTED.items():
                request = SimpleNamespace(user=user, membership=None)
                self.assertEqual(
                    can(request, self.team, action), role in roles, (role, action)
                )

    def test_users_outside_the_team_can_do_nothing(self):
        for user in (self.plain, self.outsider):
            request = SimpleNamespace(user=user, membership=None)
            for action in PROJECT_POLICY:
                self.assertFalse(can(request, self.team, action), (user.email, action))

    def test_organization_admins_act_as_team_owners(self):
        for user in (self.org_owner, self.org_admin):
            request = SimpleNamespace(user=user, membership=None)
            for action, roles in PROJECT_POLICY.items():
                # "comment.update" is for nobody: only the author edits a comment
                self.assertEqual(
                    can(request, self.team, action), bool(roles), (user.email, action)
                )

    def test_unknown_action_is_denied(self):
        self.assertFalse(
            can(
                SimpleNamespace(user=self.org_owner, membership=None),
                self.team,
                "project.explode",
            )
        )


class TeamOfObjectTests(ProjectAPITestCase):
    def test_get_team_for_every_kind_of_object(self):
        project = self.make_project()
        column = self.col(project, "To Do")
        task = Task.objects.create(
            organization=self.org, project=project, column=column, title="T"
        )
        for obj in (project, column, task):
            self.assertEqual(get_team(obj), self.team)


class HasPermissionTests(ProjectAPITestCase):
    def check(self, user, method="get", **policy_actions):
        request = APIRequestFactory().generic(
            method.upper(), "/", HTTP_X_ORGANIZATION=str(self.org.pk)
        )
        request.user = user
        request.organization = self.org
        view = SimpleNamespace(kwargs={}, policy_actions=policy_actions)
        return ProjectPolicyPermission().has_permission(request, view)

    def test_organization_members_pass(self):
        for user in (self.plain, self.t_viewer, self.org_admin):
            self.assertTrue(self.check(user, GET="project.view"))

    def test_a_method_without_an_action_is_rejected(self):
        self.assertFalse(self.check(self.org_owner, "delete", GET="project.view"))

    def test_anonymous_is_rejected(self):
        from django.contrib.auth.models import AnonymousUser

        self.assertFalse(self.check(AnonymousUser(), GET="project.view"))

    def test_a_viewset_action_can_name_its_own_policy(self):
        from apps.teams.permissions import get_policy_action

        def policy(method, action, **policy_actions):
            request = APIRequestFactory().generic(method, "/")
            view = SimpleNamespace(action=action, policy_actions=policy_actions)
            return get_policy_action(view, request)

        table = {"POST": "task.create", "GET": "task.view", "move": "task.move"}
        # the named action wins over the HTTP method...
        self.assertEqual(policy("POST", "move", **table), "task.move")
        # ...and every other action (or none: OPTIONS) follows the method
        self.assertEqual(policy("POST", "create", **table), "task.create")
        self.assertEqual(policy("GET", "list", **table), "task.view")
        self.assertEqual(policy("OPTIONS", None, **table), "task.view")
        self.assertIsNone(policy("DELETE", "destroy", **table))

    def test_unsupported_method_of_a_real_view_is_left_to_drf(self):
        request = APIRequestFactory().put("/", HTTP_X_ORGANIZATION=str(self.org.pk))
        request.user = self.plain
        request.organization = self.org
        view = SimpleNamespace(
            kwargs={}, policy_actions={"GET": "project.view"}, http_method_names=["get"]
        )
        self.assertTrue(ProjectPolicyPermission().has_permission(request, view))

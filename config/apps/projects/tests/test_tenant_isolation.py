from apps.organizations.tests.base import Role as OrgRole
from apps.projects.models import Column, Project

from .base import ProjectAPITestCase


class ProjectTenantIsolationTests(ProjectAPITestCase):
    """Company B must never see or touch the data of company A."""

    def setUp(self):
        super().setUp()
        self.project = self.make_project(name="Website")
        self.org_b = self.make_org("Beta")
        self.b_owner = self.make_user("owner@beta.com")
        self.add_member(self.org_b, self.b_owner, OrgRole.OWNER)
        self.team_b = self.make_team(self.org_b, "Backend", owner=self.b_owner)
        self.project_b = self.make_project(self.team_b, "Beta site")

    def test_list_only_returns_the_projects_of_the_tenant_in_the_header(self):
        self.act_as(self.b_owner)
        response = self.call("get", self.projects_url(), self.org_b)
        self.assertEqual([p["name"] for p in response.data], ["Beta site"])

    def test_the_header_of_a_foreign_tenant_is_refused(self):
        self.act_as(self.b_owner)
        self.assertEqual(self.call("get", self.projects_url(), self.org).status_code, 403)

    def test_a_project_of_another_tenant_is_404_even_with_my_own_header(self):
        self.act_as(self.b_owner)
        for method, data in (("get", None), ("patch", {"name": "X"}), ("delete", None)):
            response = self.call(method, self.project_url(self.project.pk), self.org_b, data)
            self.assertEqual(response.status_code, 404, method)
        self.project.refresh_from_db()
        self.assertEqual(self.project.name, "Website")

    def test_board_and_columns_of_another_tenant_are_404(self):
        self.act_as(self.b_owner)
        self.assertEqual(self.call("get", self.board_url(self.project.pk), self.org_b).status_code, 404)
        self.assertEqual(self.call("get", self.columns_url(self.project.pk), self.org_b).status_code, 404)
        self.assertEqual(self.call("post", self.columns_url(self.project.pk), self.org_b, {"name": "X"}).status_code, 404)

    def test_cannot_create_a_project_in_a_team_of_another_tenant(self):
        self.act_as(self.b_owner)
        response = self.call("post", self.projects_url(), self.org_b, {"team": self.team.pk, "name": "Sneaky"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Project.objects.filter(name="Sneaky").exists())

    def test_a_user_in_two_tenants_only_sees_the_tenant_of_the_header(self):
        both = self.make_user("both@example.com")
        self.add_member(self.org, both, OrgRole.ADMIN)
        self.add_member(self.org_b, both, OrgRole.ADMIN)
        self.act_as(both)
        self.assertEqual([p["name"] for p in self.call("get", self.projects_url(), self.org).data], ["Website"])
        self.assertEqual([p["name"] for p in self.call("get", self.projects_url(), self.org_b).data], ["Beta site"])
        # ... and cannot reach a project of one tenant through the other tenant's header
        self.assertEqual(self.call("get", self.project_url(self.project.pk), self.org_b).status_code, 404)

    def test_same_names_in_two_tenants_do_not_clash(self):
        self.make_project(self.team_b, "Website")
        self.assertEqual(Project.objects.filter(name="Website").count(), 2)
        self.assertEqual(Column.objects.filter(name="To Do").count(), 3)  # one per project

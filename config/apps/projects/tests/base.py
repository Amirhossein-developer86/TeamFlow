from django.urls import reverse

from apps.audits.signals import set_actor
from apps.projects.models import Column, Project
from apps.projects.services import create_default_columns
from apps.teams.tests.base import CompanyTestCase, TeamRole  # noqa: F401  (re-exported)


class ProjectAPITestCase(CompanyTestCase):
    """
    The company of the teams tests (Acme, team "Backend" with its owner, admin,
    member and viewer, an organization owner/admin, a plain member and an
    outsider) plus helpers for projects and columns.
    """

    def setUp(self):
        super().setUp()
        # `ProjectPolicyPermission` remembers the user of the request for the audit
        # log. Tests that call it directly never finish a request, so without this
        # the next test would write its audit entries for a user that no longer exists
        # (PostgreSQL then refuses the foreign key at the end of the test).
        set_actor(None)
        self.addCleanup(set_actor, None)

    def make_project(self, team=None, name="Website", **extra):
        team = team or self.team
        project = Project.objects.create(
            organization=team.organization, team=team, name=name, **extra
        )
        create_default_columns(project)
        return project

    @staticmethod
    def col(project, name):
        return Column.objects.get(project=project, name=name)

    # URL helpers
    @staticmethod
    def projects_url():
        return reverse("projects:project-list")

    @staticmethod
    def project_url(project_id):
        return reverse("projects:project-detail", args=[project_id])

    @staticmethod
    def board_url(project_id):
        return reverse("projects:project-board", args=[project_id])

    @staticmethod
    def columns_url(project_id):
        return reverse("projects:column-list", args=[project_id])

    @staticmethod
    def column_url(project_id, column_id):
        return reverse("projects:column-detail", args=[project_id, column_id])

    @staticmethod
    def column_move_url(project_id, column_id):
        return reverse("projects:column-move", args=[project_id, column_id])

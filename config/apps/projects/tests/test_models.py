import datetime

from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.organizations.models import Organization
from apps.projects.models import Column, Project
from apps.projects.services import DEFAULT_COLUMNS, create_default_columns, move_column, renumber
from apps.teams.models import Team


class ProjectModelTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme")
        self.team = Team.objects.create(organization=self.org, name="Backend")

    def make(self, name="Website", **extra):
        return Project.objects.create(organization=self.org, team=self.team, name=name, **extra)

    def test_defaults_and_str(self):
        project = self.make()
        self.assertEqual(project.status, Project.Status.ACTIVE)
        self.assertEqual(str(project), "Website")

    def test_name_is_unique_per_team(self):
        self.make("Website")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make("Website")

    def test_same_name_in_another_team_is_fine(self):
        self.make("Website")
        other = Team.objects.create(organization=self.org, name="Frontend")
        Project.objects.create(organization=self.org, team=other, name="Website")
        self.assertEqual(Project.objects.filter(name="Website").count(), 2)

    def test_end_date_cannot_be_before_start_date(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make(start_date=datetime.date(2026, 5, 2), end_date=datetime.date(2026, 5, 1))

    def test_for_organization_only_returns_that_tenant(self):
        self.make()
        other_org = Organization.objects.create(name="Other")
        other_team = Team.objects.create(organization=other_org, name="Ops")
        Project.objects.create(organization=other_org, team=other_team, name="Secret")
        self.assertEqual(list(Project.objects.for_organization(self.org).values_list("name", flat=True)), ["Website"])

    def test_deleting_the_team_deletes_its_projects(self):
        self.make()
        self.team.delete()
        self.assertFalse(Project.objects.exists())


class ColumnServiceTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme")
        self.team = Team.objects.create(organization=self.org, name="Backend")
        self.project = Project.objects.create(organization=self.org, team=self.team, name="Website")
        create_default_columns(self.project)

    def names(self):
        return [c.name for c in Column.objects.filter(project=self.project)]

    def test_default_columns(self):
        self.assertEqual(self.names(), [name for name, _ in DEFAULT_COLUMNS])
        self.assertEqual(
            list(Column.objects.filter(project=self.project, is_done=True).values_list("name", flat=True)),
            ["Done"],
        )

    def test_column_name_is_unique_per_project(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Column.objects.create(organization=self.org, project=self.project, name="To Do")

    def test_move_column_to_the_front_middle_and_end(self):
        done = Column.objects.get(project=self.project, name="Done")
        move_column(done, 0)
        self.assertEqual(self.names(), ["Done", "To Do", "In Progress"])
        move_column(done, 1)
        self.assertEqual(self.names(), ["To Do", "Done", "In Progress"])
        move_column(done, 99)  # too big = the end
        self.assertEqual(self.names(), ["To Do", "In Progress", "Done"])

    def test_positions_stay_contiguous(self):
        move_column(Column.objects.get(project=self.project, name="Done"), 0)
        self.assertEqual(
            list(Column.objects.filter(project=self.project).values_list("position", flat=True)),
            [0, 1, 2],
        )

    def test_renumber_closes_gaps(self):
        Column.objects.filter(name="Done").update(position=40)
        renumber(list(Column.objects.filter(project=self.project)))
        self.assertEqual(
            list(Column.objects.filter(project=self.project).values_list("position", flat=True)),
            [0, 1, 2],
        )

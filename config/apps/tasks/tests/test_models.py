import datetime

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError, RestrictedError
from django.test import TestCase

from apps.organizations.models import Organization
from apps.projects.models import Column, Project
from apps.projects.services import create_default_columns
from apps.tasks.models import Label, Task
from apps.tasks.services import move_task, next_task_position
from apps.teams.models import Team


class TaskModelBase(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme")
        self.team = Team.objects.create(organization=self.org, name="Backend")
        self.project = Project.objects.create(organization=self.org, team=self.team, name="Website")
        create_default_columns(self.project)
        self.todo = Column.objects.get(project=self.project, name="To Do")
        self.doing = Column.objects.get(project=self.project, name="In Progress")
        self.done = Column.objects.get(project=self.project, name="Done")

    def make(self, title="T", column=None, **extra):
        return Task.objects.create(
            organization=self.org, project=self.project, column=column or self.todo, title=title, **extra
        )


class TaskModelTests(TaskModelBase):
    def test_defaults(self):
        task = self.make()
        self.assertEqual(task.priority, Task.Priority.MEDIUM)
        self.assertIsNone(task.completed_at)
        self.assertIsNone(task.parent)
        self.assertEqual(str(task), "T")

    def test_priorities_sort_naturally(self):
        self.assertEqual([p.value for p in Task.Priority], [1, 2, 3, 4])
        self.assertEqual(Task.Priority.URGENT.label, "Urgent")

    def test_end_date_cannot_be_before_start_date(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make(start_date=datetime.date(2026, 5, 2), end_date=datetime.date(2026, 5, 1))
        self.make(start_date=datetime.date(2026, 5, 1), end_date=datetime.date(2026, 5, 1))
        self.make(end_date=datetime.date(2026, 5, 1))

    def test_default_order_is_position(self):
        self.make("b", position=1)
        self.make("a", position=0)
        self.assertEqual(list(Task.objects.values_list("title", flat=True)), ["a", "b"])

    def test_subtasks_are_deleted_with_their_parent(self):
        parent = self.make("parent")
        self.make("child", parent=parent)
        parent.delete()
        self.assertFalse(Task.objects.exists())

    def test_a_column_with_tasks_cannot_be_deleted_alone(self):
        self.make()
        with self.assertRaises((ProtectedError, RestrictedError)):
            self.todo.delete()

    def test_deleting_the_project_removes_columns_and_tasks_together(self):
        self.make()
        self.project.delete()
        self.assertFalse(Task.objects.exists())
        self.assertFalse(Column.objects.exists())

    def test_labels_are_unique_per_project_and_validated_by_color(self):
        Label.objects.create(organization=self.org, project=self.project, name="bug")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Label.objects.create(organization=self.org, project=self.project, name="bug")
        label = Label(organization=self.org, project=self.project, name="x", color="red")
        with self.assertRaises(Exception):
            label.full_clean()

    def test_completed_at_follows_the_column(self):
        task = self.make()
        task.column = self.done
        task.sync_completed_at()
        first = task.completed_at
        self.assertIsNotNone(first)
        task.sync_completed_at()  # already done: the date is kept
        self.assertEqual(task.completed_at, first)
        task.column = self.doing
        task.sync_completed_at()
        self.assertIsNone(task.completed_at)


class MoveTaskServiceTests(TaskModelBase):
    def test_next_position(self):
        self.assertEqual(next_task_position(self.todo), 0)
        self.make("a", position=0)
        self.make("b", position=4)
        self.assertEqual(next_task_position(self.todo), 5)
        self.assertEqual(next_task_position(self.doing), 0)

    def test_groups_are_independent_for_subtasks(self):
        parent = self.make("p")
        self.make("s", parent=parent, position=3)
        self.assertEqual(next_task_position(self.todo, parent.pk), 4)
        self.assertEqual(next_task_position(self.todo), 1)

    def test_reorder_inside_a_column(self):
        a, b, c = (self.make(t, position=i) for i, t in enumerate("abc"))
        move_task(c, self.todo, 0)
        self.assertEqual(list(Task.objects.values_list("title", flat=True)), ["c", "a", "b"])
        self.assertEqual(list(Task.objects.values_list("position", flat=True)), [0, 1, 2])

    def test_move_to_another_column_renumbers_both(self):
        a, b, c = (self.make(t, position=i) for i, t in enumerate("abc"))
        x = self.make("x", column=self.doing, position=0)
        move_task(a, self.doing, 1)
        self.assertEqual(self.titles_of(self.todo), ["b", "c"])
        self.assertEqual(self.positions_of(self.todo), [0, 1])
        self.assertEqual(self.titles_of(self.doing), ["x", "a"])
        self.assertEqual(self.positions_of(self.doing), [0, 1])

    def test_no_position_means_the_end_and_a_huge_one_too(self):
        a = self.make("a", position=0)
        self.make("x", column=self.doing, position=0)
        move_task(a, self.doing)
        self.assertEqual(self.titles_of(self.doing), ["x", "a"])
        move_task(a, self.todo, 500)
        self.assertEqual(self.titles_of(self.todo), ["a"])

    def test_entering_a_done_column_sets_completed_at_and_leaving_clears_it(self):
        task = self.make()
        move_task(task, self.done)
        task.refresh_from_db()
        self.assertIsNotNone(task.completed_at)
        move_task(task, self.doing)
        task.refresh_from_db()
        self.assertIsNone(task.completed_at)

    def titles_of(self, column):
        return list(Task.objects.filter(column=column).values_list("title", flat=True))

    def positions_of(self, column):
        return list(Task.objects.filter(column=column).values_list("position", flat=True))

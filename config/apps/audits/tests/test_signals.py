import datetime

from django.contrib.auth.models import AnonymousUser
from django.core.signals import request_finished
from django.db import close_old_connections
from django.db.models.signals import post_save

from apps.audits.models import AuditLog
from apps.audits.signals import AUDITED_MODELS, get_actor, set_actor
from apps.projects.models import Column, Project
from apps.tasks.models import Label, Task

from .base import AuditAPITestCase


class TaskSignalTests(AuditAPITestCase):
    def test_creating_a_task_is_logged(self):
        task = self.make_task("Fix login")
        entry = self.logs(related_task_id=task.pk).get()
        self.assertEqual(entry.action, "created")
        self.assertEqual(entry.content_type.model, "task")
        self.assertEqual(entry.object_id, task.pk)
        self.assertEqual(entry.object_repr, "Fix login")
        self.assertEqual(entry.organization, self.org)
        self.assertEqual(entry.changes, {})
        self.assertIsNone(entry.actor)

    def test_updating_stores_old_and_new_values(self):
        task = self.make_task("Fix login")
        task.title = "Fix signup"
        task.priority = Task.Priority.URGENT
        task.save()
        entry = self.logs(related_task_id=task.pk).last()
        self.assertEqual(entry.action, "updated")
        self.assertEqual(
            entry.changes, {"title": ["Fix login", "Fix signup"], "priority": [2, 4]}
        )
        self.assertEqual(entry.object_repr, "Fix signup")

    def test_foreign_keys_are_stored_as_ids(self):
        task = self.make_task("T", column=self.todo)
        task.column = self.doing
        task.assignee = self.t_member
        task.save()
        changes = self.logs(related_task_id=task.pk).last().changes
        self.assertEqual(changes["column"], [self.todo.pk, self.doing.pk])
        self.assertEqual(changes["assignee"], [None, self.t_member.pk])

    def test_dates_are_stored_as_text(self):
        task = self.make_task("T")
        task.start_date = datetime.date(2026, 1, 5)
        task.end_date = datetime.date(2026, 1, 9)
        task.save()
        changes = self.logs(related_task_id=task.pk).last().changes
        self.assertEqual(changes["start_date"], [None, "2026-01-05"])
        self.assertEqual(changes["end_date"], [None, "2026-01-09"])

    def test_saving_without_a_change_is_not_logged(self):
        task = self.make_task("T")
        task.save()
        task.save(update_fields=["title"])
        self.assertEqual(
            self.logs(related_task_id=task.pk).count(), 1
        )  # only "created"

    def test_position_and_timestamps_are_not_history(self):
        task = self.make_task("T")
        task.position = 7
        task.save()
        self.assertEqual(self.logs(related_task_id=task.pk).count(), 1)
        task.position = 8
        task.title = "Renamed"
        task.save()
        entry = self.logs(related_task_id=task.pk).last()
        self.assertEqual(list(entry.changes), ["title"])

    def test_deleting_a_task_is_logged_and_the_history_stays(self):
        task = self.make_task("Doomed")
        pk = task.pk
        task.delete()
        entries = self.task_logs_by_id(pk)
        self.assertEqual([e[0] for e in entries], ["created", "deleted"])
        deleted = self.logs(related_task_id=pk, action="deleted").get()
        self.assertEqual(deleted.object_repr, "Doomed")
        self.assertEqual(deleted.object_id, pk)

    def task_logs_by_id(self, task_id):
        return [
            (log.action, log.content_type.model, log.changes)
            for log in self.logs(related_task_id=task_id)
        ]

    def test_deleting_a_project_logs_its_tasks(self):
        task = self.make_task("Inside")
        pk = task.pk
        self.project.delete()
        self.assertTrue(self.logs(related_task_id=pk, action="deleted").exists())
        self.assertTrue(
            self.logs(content_type__model="project", action="deleted").exists()
        )


class LabelSignalTests(AuditAPITestCase):
    def setUp(self):
        super().setUp()
        self.task = self.make_task("T")
        self.bug = self.make_label("bug")
        self.ui = self.make_label("ui")

    def labels_logs(self):
        return [
            log.changes
            for log in self.logs(related_task_id=self.task.pk, action="updated")
        ]

    def test_adding_labels_is_logged_with_their_names(self):
        self.task.labels.add(self.ui, self.bug)
        self.assertEqual(self.labels_logs(), [{"labels": {"added": ["bug", "ui"]}}])

    def test_removing_labels_is_logged(self):
        self.task.labels.add(self.bug)
        self.task.labels.remove(self.bug)
        self.assertEqual(
            self.labels_logs(),
            [{"labels": {"added": ["bug"]}}, {"labels": {"removed": ["bug"]}}],
        )

    def test_set_logs_only_what_changed(self):
        self.task.labels.add(self.bug)
        self.task.labels.set([self.ui])
        self.assertEqual(
            self.labels_logs(),
            # Django's set() removes first, then adds
            [
                {"labels": {"added": ["bug"]}},
                {"labels": {"removed": ["bug"]}},
                {"labels": {"added": ["ui"]}},
            ],
        )

    def test_adding_a_label_that_is_already_there_logs_nothing(self):
        self.task.labels.add(self.bug)
        self.task.labels.add(self.bug)
        self.assertEqual(len(self.labels_logs()), 1)

    def test_the_reverse_side_is_not_logged(self):
        self.bug.tasks.add(self.task)
        self.assertEqual(self.labels_logs(), [])

    def test_labels_themselves_are_audited(self):
        entries = self.logs(content_type__model="label", object_id=self.bug.pk)
        self.assertEqual([e.action for e in entries], ["created"])
        self.assertIsNone(entries[0].related_task_id)
        self.bug.name = "defect"
        self.bug.save()
        self.assertEqual(entries.last().changes, {"name": ["bug", "defect"]})


class CommentSignalTests(AuditAPITestCase):
    def setUp(self):
        super().setUp()
        self.task = self.make_task("T")

    def test_comments_belong_to_the_history_of_their_task(self):
        comment = self.make_comment(self.task, "First draft")
        comment.body = "Second draft"
        comment.save()
        comment.delete()
        entries = [
            (e.action, e.content_type.model, e.object_repr)
            for e in self.logs(related_task_id=self.task.pk).select_related(
                "content_type"
            )
        ]
        self.assertEqual(
            entries,
            [
                ("created", "task", "T"),
                ("created", "comment", "First draft"),
                ("updated", "comment", "Second draft"),
                ("deleted", "comment", "Second draft"),
            ],
        )

    def test_editing_a_comment_stores_the_text_before_and_after(self):
        comment = self.make_comment(self.task, "Old text")
        comment.body = "New text"
        comment.save()
        update = self.logs(content_type__model="comment", action="updated").get()
        self.assertEqual(update.changes, {"body": ["Old text", "New text"]})

    def test_deleting_the_task_keeps_the_history_of_its_comments(self):
        self.make_comment(self.task, "Bye")
        pk = self.task.pk
        self.task.delete()
        deleted = self.logs(
            related_task_id=pk, content_type__model="comment", action="deleted"
        )
        self.assertEqual(deleted.count(), 1)


class OtherModelsSignalTests(AuditAPITestCase):
    def test_projects_and_columns_are_audited_without_a_task(self):
        project = self.make_project(name="Mobile app")
        created = self.logs(content_type__model="project", object_id=project.pk).get()
        self.assertEqual(created.object_repr, "Mobile app")
        self.assertIsNone(created.related_task_id)
        project.name = "Mobile app 2"
        project.save()
        self.assertEqual(
            self.logs(content_type__model="project", object_id=project.pk)
            .last()
            .changes,
            {"name": ["Mobile app", "Mobile app 2"]},
        )
        column = Column.objects.filter(project=project).first()
        column.name = "Backlog"
        column.save()
        self.assertIn(
            "name",
            self.logs(content_type__model="column", object_id=column.pk).last().changes,
        )

    def test_models_that_are_not_audited_write_nothing(self):
        before = AuditLog.objects.count()
        team = self.make_team(self.org, "Frontend")
        self.add_team_member(team, self.plain)
        self.assertEqual(AuditLog.objects.count(), before)

    def test_the_audited_models_are_registered(self):
        self.assertEqual(
            set(AUDITED_MODELS),
            {
                "projects.Project",
                "projects.Column",
                "tasks.Task",
                "tasks.Label",
                "comments.Comment",
                "tasks.Attachment",
            },
        )

    def test_raw_saves_such_as_fixtures_are_not_logged(self):
        task = self.make_task("T")
        before = AuditLog.objects.count()
        post_save.send(sender=Task, instance=task, created=True, raw=True)
        self.assertEqual(AuditLog.objects.count(), before)


class ActorTests(AuditAPITestCase):
    def test_no_actor_means_system(self):
        task = self.make_task("T")
        self.assertIsNone(self.logs(related_task_id=task.pk).get().actor)

    def test_the_actor_is_recorded(self):
        set_actor(self.t_member)
        task = self.make_task("T")
        task.title = "T2"
        task.save()
        self.assertEqual(
            {e.actor_id for e in self.logs(related_task_id=task.pk)}, {self.t_member.pk}
        )

    def test_an_anonymous_user_is_no_actor(self):
        set_actor(AnonymousUser())
        self.assertIsNone(get_actor())

    def test_the_actor_is_forgotten_when_the_request_is_finished(self):
        set_actor(self.t_member)
        # Django's own `close_old_connections` listens to request_finished and would close
        # the database connection of this test (PostgreSQL: "the connection is closed").
        # The Django test client disconnects it for the same reason.
        request_finished.disconnect(close_old_connections)
        try:
            request_finished.send(sender=self.__class__)
        finally:
            request_finished.connect(close_old_connections)
        self.assertIsNone(get_actor())
        task = self.make_task("T")
        self.assertIsNone(self.logs(related_task_id=task.pk).get().actor)

    def test_changing_the_actor_changes_who_is_recorded(self):
        set_actor(self.t_member)
        task = self.make_task("T")
        set_actor(self.t_admin)
        task.title = "T2"
        task.save()
        self.assertEqual(
            [e.actor_id for e in self.logs(related_task_id=task.pk)],
            [self.t_member.pk, self.t_admin.pk],
        )


class LoggingTests(AuditAPITestCase):
    def test_every_entry_is_also_written_to_the_audit_logger(self):
        set_actor(self.t_member)
        with self.assertLogs("audit", level="INFO") as captured:
            task = self.make_task("Fix login")
            task.title = "Fix signup"
            task.save()
            task.delete()
        text = "\n".join(captured.output)
        self.assertIn("created tasks.Task #", text)
        self.assertIn("updated tasks.Task", text)
        self.assertIn("deleted tasks.Task", text)
        self.assertIn("by t-member@acme.com", text)

    def test_the_logger_says_system_without_an_actor(self):
        with self.assertLogs("audit", level="INFO") as captured:
            self.make_task("T")
        self.assertIn("by system", captured.output[0])

from apps.audits.models import AuditLog
from apps.organizations.models import Organization

from .base import AuditAPITestCase


class AuditLogModelTests(AuditAPITestCase):
    def setUp(self):
        super().setUp()
        self.task = self.make_task("Fix login")
        self.entry = self.logs(object_id=self.task.pk, content_type__model="task").get()

    def test_content_object_points_to_the_audited_object(self):
        self.assertEqual(self.entry.content_object, self.task)

    def test_content_object_is_none_after_the_object_is_deleted(self):
        self.task.delete()
        self.entry.refresh_from_db()
        self.assertIsNone(self.entry.content_object)
        self.assertEqual(self.entry.object_repr, "Fix login")  # the text copy survives

    def test_str(self):
        self.assertEqual(str(self.entry), "system created task Fix login")

    def test_changes_default_to_an_empty_dict(self):
        self.assertEqual(self.entry.changes, {})

    def test_newest_entries_come_first(self):
        self.task.title = "Renamed"
        self.task.save()
        entries = list(AuditLog.objects.filter(related_task_id=self.task.pk))
        self.assertEqual([e.action for e in entries], ["updated", "created"])

    def test_for_organization_only_returns_that_tenant(self):
        self.make_other_company()
        mine = AuditLog.objects.for_organization(self.org)
        self.assertTrue(mine.exists())
        self.assertFalse(mine.filter(organization=self.org_b).exists())
        self.assertTrue(AuditLog.objects.for_organization(self.org_b).filter(object_repr="Beta task").exists())

    def test_the_history_survives_the_deletion_of_the_organization(self):
        org_id = self.org.pk
        Organization.objects.filter(pk=org_id).delete()
        self.assertTrue(AuditLog.objects.filter(organization_id=org_id).exists())

    def test_the_history_survives_the_deletion_of_the_actor(self):
        from apps.audits.signals import set_actor

        user = self.make_user("leaving@acme.com")
        set_actor(user)
        task = self.make_task("By a leaver")
        user.delete()
        entry = self.logs(object_id=task.pk, content_type__model="task").get()
        self.assertIsNone(entry.actor)

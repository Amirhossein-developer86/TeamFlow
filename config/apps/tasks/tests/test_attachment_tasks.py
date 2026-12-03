from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone
from PIL import Image

from apps.tasks.models import Attachment
from apps.tasks.tasks import (
    enqueue_attachment_processing,
    process_attachment,
    requeue_pending_attachments,
)

from .base import AttachmentAPITestCase, image_bytes


class ProcessAttachmentTests(AttachmentAPITestCase):
    def pending(self, name="photo.png", content=None):
        """An attachment whose background processing has not run."""
        with mock.patch("apps.tasks.tasks.process_attachment.delay"):
            return self.make_attachment(name, content=content)

    def test_image_gets_checksum_size_and_thumbnail(self):
        attachment = self.pending(content=image_bytes("PNG", size=(800, 400)))
        self.assertEqual(attachment.status, Attachment.Status.PENDING)

        self.assertEqual(process_attachment.delay(attachment.pk).get(), "ready")

        attachment.refresh_from_db()
        self.assertEqual(attachment.status, Attachment.Status.READY)
        self.assertEqual((attachment.width, attachment.height), (800, 400))
        self.assertEqual(len(attachment.checksum), 64)
        with attachment.thumbnail.open("rb") as handle, Image.open(handle) as thumb:
            self.assertEqual(thumb.format, "WEBP")
            self.assertEqual(max(thumb.size), 256)

    def test_checksum_is_the_sha256_of_the_file(self):
        import hashlib

        content = b"%PDF-1.4 hello"
        attachment = self.pending("a.pdf", content)
        process_attachment(attachment.pk)
        attachment.refresh_from_db()
        self.assertEqual(attachment.checksum, hashlib.sha256(content).hexdigest())
        self.assertEqual(attachment.status, Attachment.Status.READY)
        self.assertFalse(attachment.thumbnail)  # only images have one

    def test_it_runs_once(self):
        attachment = self.pending()
        self.assertEqual(process_attachment(attachment.pk), "ready")
        self.assertEqual(process_attachment(attachment.pk), "skipped")
        self.assertEqual(process_attachment(999999), "skipped")

    def test_unreadable_file_is_marked_failed(self):
        attachment = self.pending()
        attachment.file.storage.delete(attachment.file.name)  # the bytes vanished
        self.assertEqual(process_attachment(attachment.pk), "failed")
        attachment.refresh_from_db()
        self.assertEqual(attachment.status, Attachment.Status.FAILED)

    def test_the_system_leaves_no_audit_entry(self):
        from apps.audits.models import AuditLog

        attachment = self.pending()
        before = AuditLog.objects.count()
        process_attachment(attachment.pk)
        self.assertEqual(AuditLog.objects.count(), before)

    @mock.patch("apps.tasks.tasks.process_attachment.delay", side_effect=OSError("broker down"))
    def test_a_broker_that_is_down_does_not_raise(self, delay):
        enqueue_attachment_processing(1)  # only logged
        delay.assert_called_once_with(1)


class RequeueTests(AttachmentAPITestCase):
    def test_only_old_pending_files_are_queued_again(self):
        with mock.patch("apps.tasks.tasks.process_attachment.delay"):  # nothing is processed
            old = self.make_attachment("old.png")
            self.make_attachment("recent.png")
            done = self.make_attachment("done.png")
        hour_ago = timezone.now() - timedelta(hours=1)
        Attachment.objects.filter(pk=old.pk).update(created_at=hour_ago)
        Attachment.objects.filter(pk=done.pk).update(created_at=hour_ago, status=Attachment.Status.READY)

        with mock.patch("apps.tasks.tasks.process_attachment.delay") as delay:
            self.assertEqual(requeue_pending_attachments(), 1)
        delay.assert_called_once_with(old.pk)

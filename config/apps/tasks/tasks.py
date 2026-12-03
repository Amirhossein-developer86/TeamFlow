"""
Background work for the attachments of a task (section 9: "ready for async upload").

The upload request only validates and stores the file and answers at once; what can
take time happens here, in a Celery worker:

* `process_attachment`: SHA-256 checksum and, for an image, its size and a thumbnail;
  the file becomes `ready` (or `failed`),
* `requeue_pending_attachments`: a periodic task (Celery beat) that queues again the
  files whose processing never ran, for example because the broker was down.

The tasks change the rows with `QuerySet.update()`: no signal, no audit entry for what
the system does by itself.
"""

import hashlib
import io
import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.core.files.base import ContentFile
from django.utils import timezone
from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1024 * 1024


def enqueue_attachment_processing(attachment_id):
    """Queue the processing. A broker that is down never breaks the upload: the beat task retries."""
    try:
        process_attachment.delay(attachment_id)
    except Exception:
        logger.exception("Could not queue the processing of attachment %s", attachment_id)


def _sha256(field_file):
    digest = hashlib.sha256()
    with field_file.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _make_thumbnail(attachment):
    """Returns (width, height) of the image and stores a WebP thumbnail on the object."""
    size = settings.ATTACHMENT_THUMBNAIL_SIZE
    with attachment.file.open("rb") as handle, Image.open(handle) as image:
        image = ImageOps.exif_transpose(image)  # the photo is shown the way it was taken
        width, height = image.size
        thumb = image.copy()
    thumb.thumbnail((size, size))
    thumb = thumb.convert("RGBA" if thumb.mode in ("RGBA", "LA", "P", "PA") else "RGB")
    buffer = io.BytesIO()
    thumb.save(buffer, "WEBP", quality=80)
    attachment.thumbnail.save("thumbnail.webp", ContentFile(buffer.getvalue()), save=False)
    return width, height


@shared_task
def process_attachment(attachment_id):
    """Checksum (+ size and thumbnail of an image) of a pending attachment. Safe to run twice."""
    from apps.tasks.models import Attachment

    attachment = Attachment.objects.filter(pk=attachment_id).first()
    if attachment is None or attachment.status != Attachment.Status.PENDING:
        return "skipped"

    try:
        changes = {"checksum": _sha256(attachment.file)}
        if attachment.kind == Attachment.Kind.IMAGE:
            changes["width"], changes["height"] = _make_thumbnail(attachment)
            changes["thumbnail"] = attachment.thumbnail.name
        changes["status"] = Attachment.Status.READY
    except Exception:
        logger.exception("Processing of attachment %s failed", attachment_id)
        Attachment.objects.filter(pk=attachment_id).update(status=Attachment.Status.FAILED)
        return "failed"

    Attachment.objects.filter(pk=attachment_id, status=Attachment.Status.PENDING).update(**changes)
    return "ready"


@shared_task
def requeue_pending_attachments():
    """Queue again the attachments that have waited too long (at most 200 per run)."""
    from apps.tasks.models import Attachment

    limit = timezone.now() - timedelta(minutes=settings.ATTACHMENT_REQUEUE_AFTER_MINUTES)
    ids = list(
        Attachment.objects.filter(status=Attachment.Status.PENDING, created_at__lt=limit)
        .order_by("created_at")
        .values_list("pk", flat=True)[:200]
    )
    for attachment_id in ids:
        process_attachment.delay(attachment_id)
    return len(ids)

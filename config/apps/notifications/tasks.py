import json
import logging
from datetime import timedelta

from asgiref.sync import async_to_sync
from celery import shared_task
from channels.layers import get_channel_layer
from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)


def schedule_delivery(notification_ids):
    """
    Queue the delivery of freshly created notifications once the surrounding
    transaction is committed (the worker must be able to read the rows). A
    broker that is down never breaks the request: the notifications are saved
    and the user finds them with the REST API.
    """
    ids = list(notification_ids)
    if not ids:
        return

    def enqueue():
        try:
            deliver_notifications.delay(ids)
        except Exception:
            logger.exception("Could not queue the delivery of notifications %s", ids)

    transaction.on_commit(enqueue)


@shared_task
def deliver_notifications(notification_ids):
    """
    Push notifications to the WebSocket of their recipient (real-time).

    Every message goes to the group of one user inside one tenant (see
    `NotificationConsumer`). Delivery is best effort: if nobody is connected
    nothing happens, and if the channel layer (Redis) fails it is only logged,
    because the notification is already stored. Returns how many were sent.
    """
    from .api.v1.serializers import NotificationSerializer
    from .models import Notification

    layer = get_channel_layer()
    if layer is None:
        return 0

    notifications = Notification.objects.filter(pk__in=notification_ids).select_related(
        "actor"
    )
    sent = 0
    for notification in notifications:
        unread_count = (
            Notification.objects.for_member(
                notification.recipient_id, notification.organization_id
            )
            .unread()
            .count()
        )
        data = json.loads(
            json.dumps(NotificationSerializer(notification).data, cls=DjangoJSONEncoder)
        )
        try:
            async_to_sync(layer.group_send)(
                notification.group,
                {
                    "type": "notification.created",  # -> NotificationConsumer.notification_created
                    "notification": data,
                    "unread_count": unread_count,
                },
            )
        except Exception:
            logger.warning(
                "Could not push notification %s", notification.pk, exc_info=True
            )
            continue
        sent += 1
    return sent


@shared_task
def cleanup_old_notifications(days=None):
    """
    Delete the notifications that were read more than `days` ago (default:
    `NOTIFICATION_RETENTION_DAYS`). Unread ones are kept. Runs every night
    with Celery beat (`CELERY_BEAT_SCHEDULE` in the settings).
    """
    from .models import Notification

    days = settings.NOTIFICATION_RETENTION_DAYS if days is None else days
    cutoff = timezone.now() - timedelta(days=days)
    deleted, _ = Notification.objects.filter(is_read=True, read_at__lt=cutoff).delete()
    logger.info("Deleted %s old read notifications", deleted)
    return deleted

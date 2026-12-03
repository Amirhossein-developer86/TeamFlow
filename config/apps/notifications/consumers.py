from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

from apps.organizations.middleware import resolve_organization
from apps.organizations.models import Membership

from .models import Notification

# Close codes (4000-4999 are free for applications).
CLOSE_BAD_REQUEST = 4400  # the organization is missing
CLOSE_UNAUTHENTICATED = 4401  # the token is missing, invalid or expired
CLOSE_FORBIDDEN = 4403  # unknown organization, or the user is not a member of it


class NotificationConsumer(AsyncJsonWebsocketConsumer):
    """
    Real-time notifications of one user inside one organization (tenant):

        ws://host/ws/v1/notifications/?token=<access token>&organization=<id or slug>

    A browser cannot send the `Authorization` and `X-Organization` headers of the
    REST API on a WebSocket, so both travel in the query string. The access
    token is the same JWT as in the REST API (short lived: reconnect with a
    fresh one after refreshing it) and the user must be a member of the
    organization, exactly like for `X-Organization`.

    Server -> client messages (JSON):

    * ``{"type": "connection.ready", "unread_count": 3}`` right after connecting,
    * ``{"type": "notification.created", "notification": {...}, "unread_count": 4}``
      (the notification has the shape of the REST API),
    * ``{"type": "pong"}`` answering ``{"type": "ping"}`` (keep-alive).

    Marking notifications as read is done with the REST API.
    """

    async def connect(self):
        self.group_name = None

        query = parse_qs(self.scope.get("query_string", b"").decode())
        token = (query.get("token") or [""])[0]
        identifier = (query.get("organization") or [""])[0].strip()

        user = await self.authenticate(token)
        if user is None:
            await self.close(code=CLOSE_UNAUTHENTICATED)
            return
        if not identifier:
            await self.close(code=CLOSE_BAD_REQUEST)
            return
        organization = await self.get_organization(user, identifier)
        if organization is None:
            await self.close(code=CLOSE_FORBIDDEN)
            return

        self.user = user
        self.organization = organization
        self.group_name = Notification.group_name(organization.pk, user.pk)
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()
        await self.send_json(
            {"type": "connection.ready", "unread_count": await self.get_unread_count()}
        )

    async def disconnect(self, code):
        if self.group_name:
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def receive_json(self, content, **kwargs):
        if isinstance(content, dict) and content.get("type") == "ping":
            await self.send_json({"type": "pong"})
        else:
            await self.send_json({"type": "error", "detail": "Unknown message."})

    # Called by the channel layer for `{"type": "notification.created"}` (sent by
    # the Celery task `deliver_notifications`).
    async def notification_created(self, event):
        await self.send_json(
            {
                "type": "notification.created",
                "notification": event["notification"],
                "unread_count": event["unread_count"],
            }
        )

    # -- database access ----------------------------------------------------

    @database_sync_to_async
    def authenticate(self, raw_token):
        if not raw_token:
            return None
        authentication = JWTAuthentication()
        try:
            return authentication.get_user(authentication.get_validated_token(raw_token))
        except (InvalidToken, TokenError, AuthenticationFailed):
            return None

    @database_sync_to_async
    def get_organization(self, user, identifier):
        organization = resolve_organization(identifier)
        if organization is None:
            return None
        if not Membership.objects.filter(user=user, organization=organization).exists():
            return None
        return organization

    @database_sync_to_async
    def get_unread_count(self):
        return Notification.objects.for_member(self.user.pk, self.organization.pk).unread().count()
